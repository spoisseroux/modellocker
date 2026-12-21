"""One OpenAI-compatible endpoint for harnesses (OpenHands, Continue, Open WebUI, aider...): /v1 on ModelLocker.

ModelLocker doesn't run models. It lists the ones you've archived, then forwards each request to the model server
on a machine (llama-swap, Ollama, LM Studio, vLLM: anything that speaks the OpenAI API), which loads the model from
the archive:

  harness --/v1--> ModelLocker --picks machine, names the model--> model server on that machine --loads from--> archive

Which machine: `model@machine`, the X-ModelLocker-Machine header, else the default machine if it has a model
server, else the first machine with one that fits the model. Model names are aliases (best-coding) or repo ids.

- Ollama servers are asked to pull the model from this archive first (a no-op once they have it), then get the
  request under the name they pulled it as.
- Every other server gets the name unchanged. llama-swap reads a config ModelLocker writes for it
  (/api/llama-swap.yaml?machine=...), in which every archived GGUF is listed under these same names.
"""
from __future__ import annotations

import asyncio
import json
import shlex
from typing import Callable
from urllib.parse import quote, urlparse

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

from . import fit as fitmod
from . import netguard
from . import machines as machinesmod
from . import serve

FORWARD = ("chat/completions", "completions", "embeddings")


def _err(status: int, text: str, kind: str = "invalid_request_error") -> JSONResponse:
    return JSONResponse({"error": {"message": text, "type": kind}}, status_code=status)


def catalog(conn) -> list[dict]:
    """Archived models a harness can ask for: aliases first, then each language or embedding model by repo id."""
    out, seen = [], set()
    for a in conn.execute("SELECT a.name, a.profile, r.id AS rev_id, m.repo_id, m.category, m.publisher FROM aliases a "
                          "JOIN revisions r ON r.id=a.revision_id JOIN models m ON m.id=r.model_id "
                          "WHERE r.status='present' AND NOT r.quarantined AND (m.category LIKE 'llm%' OR m.category IN ('embeddings','rerankers')) "
                          "ORDER BY a.name, a.profile"):
        name = a["name"] if a["profile"] == "default" else f"{a['name']}@{a['profile']}"
        out.append({"id": name, "repo": a["repo_id"], "rev_id": a["rev_id"], "category": a["category"],
                    "owned_by": a["publisher"] or "modellocker", "alias": True})
    for m in conn.execute("SELECT m.*, (SELECT r.id FROM revisions r WHERE r.model_id=m.id AND r.status='present' AND NOT r.quarantined "
                          "ORDER BY r.downloaded_at DESC, r.id DESC LIMIT 1) AS rev_id FROM models m "
                          "WHERE (m.category LIKE 'llm%' OR m.category IN ('embeddings','rerankers')) "
                          "AND m.status!='discovered' ORDER BY m.repo_id"):
        if m["rev_id"] and m["repo_id"] not in seen:
            seen.add(m["repo_id"])
            out.append({"id": m["repo_id"], "repo": m["repo_id"], "rev_id": m["rev_id"], "category": m["category"],
                        "owned_by": m["publisher"] or m["repo_id"].split("/")[0], "alias": False})
    return out


def find(conn, name: str) -> dict | None:
    name = (name or "").strip()
    for e in catalog(conn):
        if e["id"].lower() == name.lower():
            return e
    return None


def size_gb(conn, rev_id: int) -> float:
    files = serve.revision_files(conn, rev_id)
    cat = conn.execute("SELECT m.category FROM revisions r JOIN models m ON m.id=r.model_id WHERE r.id=?",
                       (rev_id,)).fetchone()[0]
    main = serve.primary_file(cat, files)
    proj = serve.projector_file(files)
    return sum(s for p, s in files if p in (main, proj)) / 1e9 if main else sum(s for _, s in files) / 1e9


def pick_machine(conn, name: str, header: str, entry: dict):
    """-> (machine row or None, model name without @machine, why-not text)"""
    want = header.strip().lower()
    if "@" in name and not entry["alias"]:
        name, _, want = name.partition("@")
    rows = [r for r in machinesmod.all_machines(conn) if r["runner_url"]]
    if want:
        row = next((r for r in machinesmod.all_machines(conn) if r["name"] == want), None)
        if row is None:
            return None, name, f"no machine called {want}"
        if not row["runner_url"]:
            return None, name, f"{want} has no model server set (Machines > edit > Model server)"
        return row, name, ""
    if not rows:
        return None, name, "no machine has a model server yet: on Machines, give one its llama-swap, Ollama or LM Studio URL"
    default = next((r for r in rows if r["is_default"]), None)
    if default:
        return default, name, ""
    gb = size_gb(conn, entry["rev_id"])
    for r in rows:
        if fitmod.place(entry["category"], gb, machinesmod.runner(r))["level"] in ("gpu", "offload"):
            return r, name, ""
    return rows[0], name, ""


def router(conn, settings, base_url: Callable[[Request], str], authorize: Callable[[Request], bool],
           client_factory: Callable[[], httpx.AsyncClient] | None = None) -> APIRouter:
    r = APIRouter()
    async def guard(request: httpx.Request) -> None:
        # the same rule as every other fetch: never a link-local or cloud metadata address, on any redirect hop
        await asyncio.to_thread(netguard.check_request, request)

    client_factory = client_factory or (lambda: httpx.AsyncClient(timeout=httpx.Timeout(30, read=None),
                                                                  event_hooks={"request": [guard]}))

    @r.get("/v1/models")
    def list_models(request: Request):
        if not authorize(request):
            return _err(401, "send an API key: Authorization: Bearer ak_...", "authentication_error")
        return {"object": "list", "data": [{"id": e["id"], "object": "model", "created": 0, "owned_by": e["owned_by"]}
                                           for e in catalog(conn)]}

    async def ollama_name(client: httpx.AsyncClient, server: str, base: str, entry: dict) -> str | None:
        """If the server is an Ollama, have it pull the model from this archive and return the name it knows."""
        try:
            v = await client.get(f"{server}/api/version", timeout=5)
            if v.status_code != 200 or "version" not in v.json():
                return None
        except (httpx.HTTPError, ValueError, netguard.BlockedAddress):
            return None
        host = urlparse(base).netloc
        alias, _, profile = entry["id"].partition("@")
        ref = (f"{host}/library/{alias}" + (f":{profile}" if profile else "")) if entry["alias"] else f"{host}/{entry['repo']}"
        tags = await client.get(f"{server}/api/tags", timeout=10)
        have = {m.get("name") for m in tags.json().get("models", [])} if tags.status_code == 200 else set()
        if ref in have or f"{ref}:latest" in have:
            return ref
        p = await client.post(f"{server}/api/pull", json={"model": ref, "insecure": base.startswith("http://"),
                                                          "stream": False}, timeout=httpx.Timeout(30, read=None))
        if p.status_code != 200:
            raise RuntimeError(f"the Ollama on that machine couldn't pull {ref}: {p.text[:200]}")
        return ref

    async def forward(kind: str, request: Request):
        if not authorize(request):
            return _err(401, "send an API key: Authorization: Bearer ak_...", "authentication_error")
        try:
            body = await request.json()
        except ValueError:
            return _err(400, "the body must be JSON")
        if not isinstance(body, dict) or not body.get("model"):
            return _err(400, "say which model: GET /v1/models lists them")
        asked = str(body["model"])
        entry = find(conn, asked) or (find(conn, asked.partition("@")[0]) if "@" in asked else None)
        if entry is None:
            return _err(404, f"{asked} isn't in the archive (GET /v1/models lists what is)", "model_not_found")
        row, _, why = pick_machine(conn, asked, request.headers.get("x-modellocker-machine", ""), entry)
        if row is None:
            return _err(503, why, "no_model_server")
        server = row["runner_url"]
        client = client_factory()
        try:
            try:
                name = await ollama_name(client, server, base_url(request), entry) or entry["id"]
            except (httpx.HTTPError, RuntimeError, netguard.BlockedAddress) as exc:
                await client.aclose()
                return _err(502, str(exc), "upstream_error")
            body["model"] = name
            headers = {"content-type": "application/json"}
            up = client.build_request("POST", f"{server}/v1/{kind}", headers=headers, content=json.dumps(body))
            resp = await client.send(up, stream=True)
        except (httpx.HTTPError, netguard.BlockedAddress) as exc:
            await client.aclose()
            return _err(502, f"couldn't reach the model server on {row['name']} ({server}): {exc}", "upstream_error")

        async def relay():
            try:
                async for chunk in resp.aiter_bytes():
                    yield chunk
            finally:
                await resp.aclose()
                await client.aclose()
        keep = {k: v for k, v in resp.headers.items() if k.lower() in ("content-type", "cache-control")}
        keep["x-modellocker-machine"] = row["name"]
        return StreamingResponse(relay(), status_code=resp.status_code, headers=keep)

    for kind in FORWARD:
        async def handler(request: Request, kind: str = kind):
            return await forward(kind, request)
        r.add_api_route(f"/v1/{kind}", handler, methods=["POST"])

    @r.get("/api/llama-swap.yaml")
    def llama_swap(request: Request, machine: str = "", ctx: int = 16384):
        """A llama-swap config listing every archived GGUF under the names /v1 uses."""
        row = machinesmod.by_name(conn, machine) if machine else machinesmod.default(conn)
        if row is None:
            return PlainTextResponse(f"no machine called {machine}\n", status_code=404)
        return PlainTextResponse(swap_config(conn, settings, base_url(request), row, ctx), media_type="text/yaml")

    return r


def swap_config(conn, settings, base: str, row, ctx: int = 16384) -> str:
    runner = machinesmod.runner(row)
    local = bool(row["local"]) and settings.host_library.startswith("/")
    lines = [f"# llama-swap config for {row['name']}, written by ModelLocker. Download it again when the library changes:",
             f"#   curl -o config.yaml '{base}/api/llama-swap.yaml?machine={row['name']}'",
             "# Then point harnesses at ModelLocker's /v1 (or at llama-swap directly): model names match.",
             "healthCheckTimeout: 900   # the first load of a model downloads it from the archive", "", "models:"]
    n = 0
    for e in catalog(conn):
        files = serve.revision_files(conn, e["rev_id"])
        main = serve.primary_file(e["category"], files)
        if not main or not main.lower().endswith(".gguf") or serve.is_sharded(main):
            continue
        rev = conn.execute("SELECT * FROM revisions WHERE id=?", (e["rev_id"],)).fetchone()
        proj = serve.projector_file(files) if e["category"].startswith("llm") else None
        gb = sum(s for p, s in files if p in (main, proj)) / 1e9
        level = fitmod.place(e["category"], gb, runner)["level"]
        if level == "no":
            continue
        local_ok = False
        if local:
            try:
                rel = settings.rev_dir(rev).relative_to(settings.root).as_posix()
                here = f"{settings.host_library}/{rel}"
                src = f"-m {shlex.quote(here + '/' + main)}" + (f" --mmproj {shlex.quote(here + '/' + proj)}" if proj else "")
            except ValueError:
                pass
            else:
                local_ok = True
        if not local_ok:
            url = lambda p: f"{base}/files/{rev['id']}/{quote(p)}"  # noqa: E731
            src = f"-mu {url(main)}" + (f" --mmproj-url {url(proj)}" if proj else "")
        emb = " --embedding" if e["category"] in ("embeddings",) else ""
        ngl = " -ngl 999" if level == "gpu" else ""
        note = "" if level == "gpu" else "   # part in RAM: tune -ngl / --n-cpu-moe for this machine"
        key = json.dumps(e["id"])
        lines += [f"  {key}:{note}", f"    cmd: llama-server --port ${{PORT}} {src} -c {ctx}{ngl}{emb}"]
        n += 1
    if not n:
        lines[-1] = "models: {}   # no archived GGUF fits this machine yet"
    return "\n".join(lines) + "\n"

