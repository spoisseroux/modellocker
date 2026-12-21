"""An Ollama-compatible registry over the archive, so Ollama pulls instead of being pushed to:

    ollama pull --insecure nas:8770/library/best-coding          # an alias (tag = profile, latest = default)
    ollama pull --insecure nas:8770/unsloth/gemma-4-E4B-it-GGUF:Q5_K_M   # a repo, tag = quant

Ollama only stores what a manifest lists, so the manifest has to carry what `ollama create` would
have decided: the chat renderer/parser or template, and parameters such as stop tokens. Those come
from a *recipe* per GGUF architecture. Recipes are learned: whenever the archive pushes a model to an
Ollama, it reads back what that Ollama chose (/api/show) and keeps it for every model of that
architecture. A few verified recipes ship built in. Without a recipe the model still pulls and runs
with Ollama's defaults, and /api/use says so.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from urllib.parse import quote

from fastapi.responses import FileResponse, JSONResponse, Response

from . import db, gguf, serve

MANIFEST_TYPE = "application/vnd.docker.distribution.manifest.v2+json"
LATEST = {"", "latest", "main", "default"}
DEFAULT_TEMPLATE = "{{ .Prompt }}"
# Verified against Ollama 0.40.21's own `create` (2026-12-10).
BUILTIN = {"gemma4": {"renderer": "gemma4", "parser": "gemma4", "template": "", "params": {"stop": ["<turn|>"]}}}


def _err(code: str, msg: str, status: int = 404) -> JSONResponse:
    return JSONResponse({"errors": [{"code": code, "message": msg}]}, status_code=status)


def recipe(conn, arch: str) -> dict | None:
    row = conn.execute("SELECT * FROM ollama_recipes WHERE architecture=?", (arch,)).fetchone()
    if row:
        return {"renderer": row["renderer"], "parser": row["parser"], "template": row["template"],
                "params": json.loads(row["params"] or "{}"), "source": row["source"]}
    if arch in BUILTIN:
        return {**BUILTIN[arch], "source": "built-in"}
    return None


def gguf_info(conn, path: Path, sha: str) -> dict:
    """GGUF header summary, cached by content hash (reading a vocabulary takes a moment)."""
    cached = db.kv_get(conn, f"gguf:{sha}")
    if cached:
        return json.loads(cached)
    info = gguf.summary(path)
    info.pop("chat_template", None)
    db.kv_set(conn, f"gguf:{sha}", json.dumps(info))
    return info


def _parse_modelfile(text: str) -> dict:
    out: dict[str, Any] = {"params": {}}
    for line in text.splitlines():
        word, _, rest = line.strip().partition(" ")
        rest = rest.strip()
        if word in ("RENDERER", "PARSER"):
            out[word.lower()] = rest
        elif word == "PARAMETER":
            key, _, val = rest.partition(" ")
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] == '"':
                val = val[1:-1]
            if key == "stop":
                out["params"].setdefault("stop", []).append(val)
            else:
                try:
                    out["params"][key] = int(val)
                except ValueError:
                    try:
                        out["params"][key] = float(val)
                    except ValueError:
                        out["params"][key] = val
    return out


def learn(conn, client: Any, base_url: str, model_name: str, main_path: Path, sha: str) -> str:
    """After a push: ask that Ollama what it decided for the model and keep it as the architecture's recipe."""
    arch = gguf_info(conn, main_path, sha).get("architecture")
    if not arch:
        return ""
    r = client.request("POST", f"{base_url}/api/show", json={"model": model_name}, timeout=60)
    if r.status_code != 200:
        return ""
    d = r.json() or {}
    mf = _parse_modelfile(d.get("modelfile", ""))
    template = d.get("template") or ""
    if template == DEFAULT_TEMPLATE or d.get("template_source") == "renderer_parser":
        template = ""
    conn.execute("INSERT INTO ollama_recipes(architecture, renderer, parser, template, params, source, updated_at) "
                 "VALUES (?,?,?,?,?,?,?) ON CONFLICT(architecture) DO UPDATE SET renderer=excluded.renderer, "
                 "parser=excluded.parser, template=excluded.template, params=excluded.params, source=excluded.source, "
                 "updated_at=excluded.updated_at",
                 (arch, mf.get("renderer", ""), mf.get("parser", ""), template, json.dumps(mf["params"]),
                  f"learned from {model_name} on {base_url}", db.now()))
    return arch


def _blob(conn, data: bytes, media: str) -> dict:
    digest = "sha256:" + hashlib.sha256(data).hexdigest()
    conn.execute("INSERT OR IGNORE INTO registry_blobs(digest, data) VALUES (?,?)", (digest, data))
    return {"mediaType": media, "digest": digest, "size": len(data)}


def manifest_for(conn, base: Path, rev: Any, main: str, proj: str | None) -> tuple[dict, dict]:
    """-> (manifest, notes). base is the revision's folder; main/proj are relpaths in that revision."""
    f = conn.execute("SELECT * FROM files WHERE revision_id=? AND relpath=?", (rev["id"], main)).fetchone()
    info = gguf_info(conn, base / main, f["sha256"])
    arch = info.get("architecture", "")
    rec = recipe(conn, arch) if arch else None
    config = {"model_format": "gguf", "model_family": arch, "model_families": [arch] if arch else [],
              "model_type": info.get("parameter_size", ""), "file_type": info.get("file_type", "")}
    if rec and rec["renderer"]:
        config["renderer"] = rec["renderer"]
    if rec and rec["parser"]:
        config["parser"] = rec["parser"]
    layers = [{"mediaType": "application/vnd.ollama.image.model", "digest": "sha256:" + f["sha256"], "size": f["size"],
               "from": Path(main).name}]
    if proj:
        p = conn.execute("SELECT * FROM files WHERE revision_id=? AND relpath=?", (rev["id"], proj)).fetchone()
        layers.append({"mediaType": "application/vnd.ollama.image.projector", "digest": "sha256:" + p["sha256"],
                       "size": p["size"], "from": Path(proj).name})
    if rec and rec["template"]:
        layers.append(_blob(conn, rec["template"].encode(), "application/vnd.ollama.image.template"))
    if rec and rec["params"]:
        layers.append(_blob(conn, json.dumps(rec["params"], separators=(",", ":")).encode(),
                            "application/vnd.ollama.image.params"))
    cfg = _blob(conn, json.dumps(config, separators=(",", ":")).encode(), "application/vnd.docker.container.image.v1+json")
    manifest = {"schemaVersion": 2, "mediaType": MANIFEST_TYPE, "config": cfg, "layers": layers,
                "runner": "llamacpp", "format": "gguf"}
    notes = {"architecture": arch, "recipe": rec["source"] if rec else None}
    return manifest, notes


def pick(conn, ns: str, name: str, tag: str) -> tuple[Any, str, str | None] | str:
    """-> (revision row with category, main relpath, projector relpath) or an error message."""
    tag = (tag or "latest").lower()
    if ns.lower() == "library":
        rev = serve.resolve_alias(conn, name, "default" if tag in LATEST else tag)
        if rev is None:
            return f"no alias {name!r} (profile {tag!r}) in this archive"
        quant = ""
    elif ns.lower() == "ollama":                  # archived from the Ollama library: ollama/<name>:<tag>
        rev = conn.execute(
            "SELECT r.*, m.category FROM models m JOIN revisions r ON r.model_id=m.id WHERE m.source='ollama' "
            "AND lower(m.repo_id)=lower(?) AND r.status='present' AND NOT r.quarantined ORDER BY r.downloaded_at DESC, r.id DESC LIMIT 1",
            (f"library/{name}:{'latest' if tag in LATEST else tag}",)).fetchone()
        if rev is None:
            return f"{name}:{tag} from the Ollama library is not in this archive"
        quant = ""
    else:
        rev = conn.execute(
            "SELECT r.*, m.category FROM models m JOIN revisions r ON r.model_id=m.id WHERE lower(m.repo_id)=lower(?) "
            "AND r.status='present' AND NOT r.quarantined ORDER BY r.downloaded_at DESC, r.id DESC LIMIT 1", (f"{ns}/{name}",)).fetchone()
        if rev is None:
            return f"{ns}/{name} is not in this archive"
        quant = "" if tag in LATEST else tag
    files = serve.revision_files(conn, rev["id"])
    ggufs = [(p, s) for p, s in files if p.lower().endswith(".gguf") and not serve.PROJECTOR.search(p)]
    if quant:
        ggufs = [(p, s) for p, s in ggufs if quant in Path(p).name.lower()]
    if not ggufs:
        return "no GGUF" + (f" matching {quant!r}" if quant else "") + " in this revision"
    cat = rev["category"] if rev["category"].startswith("llm") else "llm/general"
    main = serve.primary_file(cat, ggufs)
    if main is None or serve.is_sharded(main):
        return "Ollama needs a single-file GGUF; this one is split into shards"
    return rev, main, serve.projector_file(files)


def router(conn: Any, settings: Any) -> APIRouter:
    r = APIRouter(prefix="/v2")

    @r.get("/")
    def ping():
        return {}

    @r.api_route("/{ns}/{name}/manifests/{tag}", methods=["GET", "HEAD"])
    def manifest(ns: str, name: str, tag: str, request: Request):
        got = pick(conn, ns, name, tag)
        if isinstance(got, str):
            return _err("MANIFEST_UNKNOWN", got)
        rev, main, proj = got
        original = settings.rev_dir(rev) / "ollama-manifest.json"
        if conn.execute("SELECT 1 FROM files WHERE revision_id=? AND relpath='ollama-manifest.json'", (rev["id"],)).fetchone()                 and original.is_file():
            body = original.read_bytes()             # archived from the Ollama library: serve it byte for byte
        else:
            m, _ = manifest_for(conn, settings.rev_dir(rev), rev, main, proj)
            body = json.dumps(m).encode()
        headers = {"Docker-Content-Digest": "sha256:" + hashlib.sha256(body).hexdigest()}
        if request.method == "HEAD":
            return Response(media_type=MANIFEST_TYPE, headers={**headers, "Content-Length": str(len(body))})
        return Response(body, media_type=MANIFEST_TYPE, headers=headers)

    @r.api_route("/{ns}/{name}/blobs/{digest}", methods=["GET", "HEAD"])
    def blob(ns: str, name: str, digest: str, request: Request):
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            return _err("DIGEST_INVALID", "bad digest", 400)
        small = conn.execute("SELECT data FROM registry_blobs WHERE digest=?", (digest,)).fetchone()
        if small:   # generated config/template/params; a file so ranges work like for weights (see below)
            path = settings.db_path.parent / "registry-blobs" / digest.replace(":", "-")
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                tmp.write_bytes(bytes(small["data"]))
                tmp.replace(path)
            return FileResponse(path, media_type="application/octet-stream",
                                headers={"Docker-Content-Digest": digest, "Location": request.url.path})
        row = conn.execute("SELECT f.relpath, r.path, r.location, r.id AS rev_id FROM files f JOIN revisions r ON r.id=f.revision_id "
                           "WHERE f.sha256=? AND r.status='present' AND NOT r.quarantined LIMIT 1", (digest[7:],)).fetchone()
        if row is None:
            return _err("BLOB_UNKNOWN", "blob not in this archive")
        base = settings.rev_dir(row).resolve()
        target = (base / row["relpath"]).resolve()
        if base not in target.parents or not target.is_file():
            return _err("BLOB_UNKNOWN", "blob not in this archive")
        # Ollama resolves a "direct URL" for big blobs (normally its CDN): it follows same-host redirects and then
        # reads the Location header of the final response, then fetches that URL in parallel ranges. So the blob
        # itself carries a Location pointing at the range-capable file URL.
        return FileResponse(target, media_type="application/octet-stream", headers={
            "Docker-Content-Digest": digest, "Location": f"/files/{row['rev_id']}/{quote(row['relpath'])}"})

    return r
