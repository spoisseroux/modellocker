"""Agent access: scoped API keys, a request log, and an MCP server (Streamable HTTP, JSON responses) at /mcp.

Scopes:  read   - search, details, how to load, aliases, jobs, updates
         queue  - start downloads, verifications, pushes to Ollama
         mutate - move aliases, delete revisions (deletes need confirm = the revision's commit id)
Requests without a key get MODELLOCKER_ANON_SCOPES: "read" by default, nothing once a password is set; "none"
requires a key for everything.

    docker exec modellocker python -m modellocker keys create claude-code --scopes read,queue
"""
from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass, field
from typing import Any, Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from . import db

SCOPES = ("read", "queue", "mutate")
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
INSTRUCTIONS = (
    "ModelLocker: a self-hosted manager, server and archive of open-weight models. Every model here is checked against its source's "
    "hashes and served "
    "on the local network. Typical flow: search_library (optionally fits_only) -> model_details -> how_to_use, "
    "then run the returned command in the harness. Aliases such as best-coding are stable names that always "
    "point at the current pick; prefer them. Downloads and pushes are queued jobs: poll job_status. Each model's "
    "updates setting is ask (new versions wait for review_update and download_model), auto (downloaded after each "
    "upstream check unless the license changed or it would pass the size limit) or locked; change it with "
    "set_auto_update or lock_model.")


# --- keys --------------------------------------------------------------------------------------------------------

def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def create_key(conn, name: str, scopes: list[str]) -> str:
    bad = [s for s in scopes if s not in SCOPES]
    if bad or not scopes:
        raise ValueError(f"scopes must be from {', '.join(SCOPES)}")
    key = "ak_" + secrets.token_urlsafe(32)
    conn.execute("INSERT INTO api_keys(name, prefix, hash, scopes, created_at) VALUES (?,?,?,?,?)",
                 (name, key[:10], _hash(key), ",".join(scopes), db.now()))
    return key


def revoke_key(conn, ident: str) -> int:
    return conn.execute("UPDATE api_keys SET revoked_at=? WHERE revoked_at IS NULL AND (name=? OR prefix=?)",
                        (db.now(), ident, ident)).rowcount


def authenticate(conn, header: str | None, anon: list[str]) -> tuple[int | None, set[str]] | None:
    """-> (key id or None, scopes); None = a key was given but is not valid."""
    if not header:
        return None, set(anon)
    scheme, _, key = header.partition(" ")
    if scheme.lower() != "bearer" or not key.strip():
        return None
    row = conn.execute("SELECT * FROM api_keys WHERE hash=? AND revoked_at IS NULL", (_hash(key.strip()),)).fetchone()
    if row is None:
        return None
    conn.execute("UPDATE api_keys SET last_used=? WHERE id=?", (db.now(), row["id"]))
    return row["id"], set(row["scopes"].split(","))


def log_call(conn, key_id: int | None, tool: str, args: dict, ok: bool, detail: str = "") -> None:
    conn.execute("INSERT INTO api_log(at, key_id, tool, args, ok, detail) VALUES (?,?,?,?,?,?)",
                 (db.now(), key_id, tool, json.dumps(db.redact(args))[:2000], int(ok), db.redact_text(detail)[:500]))


# --- tools -------------------------------------------------------------------------------------------------------

@dataclass
class Ctx:
    conn: Any
    settings: Any
    queue: Callable[..., int]
    use_info: Callable[[str, str], dict]          # (base_url, model) -> dict, raises LookupError
    fit: Callable[[Any], dict]
    scores: Callable[[Any, dict], dict]
    delete_revision: Callable[[int, str], None]
    extra: dict = field(default_factory=dict)      # tool name -> fn(args, base) for tools defined by other modules


class ToolError(Exception):
    pass


def _s(t: str, d: str, **kw) -> dict:
    return {"type": t, "description": d, **kw}


TOOLS: list[dict] = [
    {"name": "search_library", "scope": "read", "readOnly": True,
     "description": "List archived models. Filter by text, category prefix (llm, llm/coding, image, audio...) and "
                    "whether they fit a machine (default: the default machine; see list_machines). Returns id, repo, "
                    "category, size, fit, scores, aliases.",
     "inputSchema": {"type": "object", "properties": {
         "query": _s("string", "Text to match in name, repo, publisher, base model or notes"),
         "category": _s("string", "Category or prefix, e.g. llm/coding"),
         "fits_only": _s("boolean", "Only models that run on the machine (fully on the GPU or with offload)"),
         "machine": _s("string", "Machine name to check fit for (from list_machines); default: the default machine"),
         "collection": _s("string", "Only models in this collection (name or slug)"),
         "limit": _s("integer", "Max results (default 50)")}}},
    {"name": "model_details", "scope": "read", "readOnly": True,
     "description": "Everything about one model: description, license, revisions and files with SHA-256, fit, "
                    "scores, aliases. `model` is an id, repo id or alias.",
     "inputSchema": {"type": "object", "required": ["model"], "properties": {"model": _s("string", "id, repo id or alias")}}},
    {"name": "how_to_use", "scope": "read", "readOnly": True,
     "description": "Exact commands to load a model from this archive in each harness (Ollama pull, llama.cpp, "
                    "vLLM, transformers, huggingface_hub, LM Studio, curl). Nothing comes from the internet.",
     "inputSchema": {"type": "object", "required": ["model"], "properties": {
         "model": _s("string", "alias (best-coding, best-coding@laptop) or repo id"),
         "harness": _s("string", "Only this harness, e.g. ollama or llama.cpp")}}},
    {"name": "list_aliases", "scope": "read", "readOnly": True,
     "description": "Stable names (best-coding, best-chat...) and the model each points at, per machine "
                    "(profile 'default' is the default machine).",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "list_machines", "scope": "read", "readOnly": True,
     "description": "The computers models run on: each GPU and its memory, and RAM. Fit marks and speed estimates are per machine; "
                    "language models split across all GPUs, image and video models use the largest one.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "job_status", "scope": "read", "readOnly": True,
     "description": "One job by id, or the most recent jobs (downloads, verifications, pushes).",
     "inputSchema": {"type": "object", "properties": {"job_id": _s("integer", "Job id; omit for recent jobs")}}},
    {"name": "check_updates", "scope": "read", "readOnly": True,
     "description": "Models whose upstream changed (new revision, removed, gated) since the last watch run.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "download_model", "scope": "queue",
     "description": "Download a new revision of an archived model (or its pinned revision). Queues a job.",
     "inputSchema": {"type": "object", "required": ["model"], "properties": {
         "model": _s("string", "id, repo id or alias"), "revision": _s("string", "Commit or branch (default latest)")}}},
    {"name": "verify_model", "scope": "queue",
     "description": "Re-hash every file of the model's newest revision against the stored SHA-256. Queues a job.",
     "inputSchema": {"type": "object", "required": ["model"], "properties": {"model": _s("string", "id, repo id or alias")}}},
    {"name": "push_to_ollama", "scope": "queue",
     "description": "Copy a model's GGUF into a configured Ollama server (only missing blobs are sent). Queues a job.",
     "inputSchema": {"type": "object", "required": ["model", "target", "name"], "properties": {
         "model": _s("string", "id, repo id or alias"), "target": _s("string", "Configured Ollama target name"),
         "name": _s("string", "Model name inside Ollama, e.g. gemma4-e4b")}}},
    {"name": "set_alias", "scope": "mutate",
     "description": "Point an alias (and profile) at a model's newest present revision.",
     "inputSchema": {"type": "object", "required": ["alias", "model"], "properties": {
         "alias": _s("string", "e.g. best-coding"), "model": _s("string", "id or repo id"),
         "profile": _s("string", "Hardware profile (default: default)")}}},
    {"name": "delete_revision", "scope": "mutate", "destructive": True,
     "description": "Delete one revision's files from disk. Refused for pinned or aliased revisions. "
                    "`confirm` must equal that revision's commit id (from model_details).",
     "inputSchema": {"type": "object", "required": ["revision_id", "confirm"], "properties": {
         "revision_id": _s("integer", "Revision id from model_details"), "confirm": _s("string", "The revision's commit id")}}},
    {"name": "release_quarantine", "scope": "mutate", "destructive": True,
     "description": "Release a quarantined revision (its only weights are pickle files, which can run code when loaded) "
                    "into models/ so it is served, or with release=false quarantine a revision again. Only do this when "
                    "the user has asked for it. Queues a job; local paths change, network URLs don't. "
                    "`confirm` must equal that revision's commit id (from model_details).",
     "inputSchema": {"type": "object", "required": ["revision_id", "confirm"], "properties": {
         "revision_id": _s("integer", "Revision id from model_details"), "confirm": _s("string", "The revision's commit id"),
         "release": _s("boolean", "true (default) releases; false quarantines again")}}},
]
TOOLS += [
    {"name": "search_huggingface", "scope": "read", "readOnly": True,
     "description": "Search the Hugging Face Hub (not the archive). Returns repo ids with downloads, a guessed "
                    "category and whether the repo is already archived. Follow with inspect_huggingface_repo.",
     "inputSchema": {"type": "object", "properties": {
         "query": _s("string", "Search text, e.g. qwen coder"), "gguf_only": _s("boolean", "Only GGUF repos"),
         "sort": _s("string", "trending (default), downloads, likes or recent")}}},
    {"name": "inspect_huggingface_repo", "scope": "read", "readOnly": True,
     "description": "Every download choice in a Hugging Face repo before downloading: each GGUF quant with its size "
                    "and whether it fits the configured GPU machine (gpu / offload / no), the recommended one, vision "
                    "projectors, and the commit. Pass peek_file to read a GGUF's header (architecture, parameters, "
                    "context length) over HTTP without downloading it.",
     "inputSchema": {"type": "object", "required": ["repo"], "properties": {
         "repo": _s("string", "org/name"), "peek_file": _s("string", "A .gguf path from the variants")}}},
    {"name": "add_model", "scope": "queue",
     "description": "Archive a Hugging Face repo, Civitai model, ModelScope repo, Ollama library model or URL. For a "
                    "GGUF repo pass `files` (the variant's files from inspect_huggingface_repo, plus a projector if "
                    "wanted) so only that quant is downloaded. Queues the download.",
     "inputSchema": {"type": "object", "required": ["source"], "properties": {
         "source": _s("string", "org/name, a huggingface.co/civitai.com/modelscope.cn/ollama.com link, or https URL"),
         "files": {"type": "array", "items": {"type": "string"}, "description": "Exact file names to keep"},
         "category": _s("string", "e.g. llm/coding (default: guessed)"),
         "revision": _s("string", "Commit to pin (default: latest)"),
         "lock": _s("boolean", "Lock this version: never check it for updates"),
         "auto_update": _s("boolean", "Download new upstream revisions automatically (default: the Settings page "
                                      "default). Ignored with lock."),
         "notes": _s("string", "Why it is archived")}}},
    {"name": "lock_model", "scope": "mutate",
     "description": "Lock a model so it stays at the version you have (no update checks, never offered an update), "
                    "or unlock it.",
     "inputSchema": {"type": "object", "required": ["model"], "properties": {
         "model": _s("string", "Model id or repo"),
         "locked": _s("boolean", "true to lock (default), false to unlock")}}},
    {"name": "skip_update", "scope": "mutate",
     "description": "Stay on the archived revision: the waiting upstream revision isn't offered again (a newer one "
                    "is). To take the update instead, use download_model with its revision.",
     "inputSchema": {"type": "object", "required": ["model"], "properties": {
         "model": _s("string", "Model id or repo")}}},
    {"name": "set_auto_update", "scope": "mutate",
     "description": "Turn automatic updates on or off for a model (Hugging Face, Civitai or ModelScope, with a copy "
                    "archived). On: when the upstream check finds a new revision it is downloaded and verified without "
                    "asking; the old revision stays. Held instead if it would pass the size limit, or if a Hugging Face "
                    "license change was seen (calling this again clears that hold). Turning it on unlocks the model.",
     "inputSchema": {"type": "object", "required": ["model", "enabled"], "properties": {
         "model": _s("string", "Model id or repo"),
         "enabled": _s("boolean", "true to update automatically, false to ask first")}}},
]
TOOLS += [
    {"name": "scan_imports", "scope": "read", "readOnly": True,
     "description": "List models found in the configured import folders (Hugging Face caches, Ollama model stores, "
                    "other ModelLocker archives, plain GGUF/safetensors folders) and whether each is already archived.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "import_models", "scope": "queue",
     "description": "Import candidates from scan_imports by id: files are hashed, checked against the source's "
                    "recorded hashes, and copied (or hard-linked) into the archive. Originals are never changed.",
     "inputSchema": {"type": "object", "required": ["ids"], "properties": {
         "ids": {"type": "array", "items": {"type": "string"}}, "category": _s("string", "Override the guessed category"),
         "hardlink": _s("boolean", "Hard-link instead of copying when on the same filesystem")}}},
]
TOOLS += [
    {"name": "review_update", "scope": "read", "readOnly": True,
     "description": "Before downloading an update: which files upstream added, changed or removed compared with the "
                    "archived revision, whether the weights themselves changed, and how much would be downloaded "
                    "(unchanged files are reused, not downloaded again).",
     "inputSchema": {"type": "object", "required": ["model"], "properties": {
         "model": _s("string", "id or repo id"), "revision": _s("string", "Upstream commit (default: latest)")}}},
]
TOOLS += [
    {"name": "control_job", "scope": "queue",
     "description": "Pause, cancel or resume a job. A running download stops within a few seconds; paused downloads "
                    "resume from the last finished file, cancelled ones delete their partial files.",
     "inputSchema": {"type": "object", "required": ["job_id", "action"], "properties": {
         "job_id": _s("integer", "Job id"), "action": _s("string", "pause, cancel or resume")}}},
]
TOOLS += [
    {"name": "move_revision", "scope": "queue",
     "description": "Move a revision to another storage location (e.g. a fast NVMe for models in use, a big disk for "
                    "the archive). Every file is re-hashed at the destination before the old copy is removed.",
     "inputSchema": {"type": "object", "required": ["revision_id", "location"], "properties": {
         "revision_id": _s("integer", "Revision id from model_details"), "location": _s("string", "Location name")}}},
    {"name": "backup_revision", "scope": "queue",
     "description": "Copy a revision to the configured S3-compatible bucket (files already there are skipped).",
     "inputSchema": {"type": "object", "required": ["revision_id"], "properties": {"revision_id": _s("integer", "Revision id")}}},
    {"name": "restore_revision", "scope": "queue",
     "description": "Bring a revision back from its S3 copy (after local damage, or after its local files were deleted).",
     "inputSchema": {"type": "object", "required": ["revision_id"], "properties": {"revision_id": _s("integer", "Revision id")}}},
]
TOOLS += [
    {"name": "list_collections", "scope": "read", "readOnly": True,
     "description": "Hand-picked sets of models (e.g. 'laptop kit', 'vision models') with their notes and members.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "add_to_collection", "scope": "mutate",
     "description": "Add a model to a collection, creating the collection if needed.",
     "inputSchema": {"type": "object", "required": ["model", "collection"], "properties": {
         "model": _s("string", "id or repo id"), "collection": _s("string", "Collection name"),
         "notes": _s("string", "Notes for a new collection")}}},
]
TOOLS += [
    {"name": "set_alias_policy", "scope": "mutate",
     "description": "Keep an alias current automatically. follow=model tracks new verified revisions of the same model; "
                    "follow=category picks the best-scoring downloaded model in a category (by `metric`) that fits the GPU "
                    "machine. mode=notify only records an event; auto retargets the alias (rollback stays one click away).",
     "inputSchema": {"type": "object", "required": ["alias", "mode"], "properties": {
         "alias": _s("string", "alias or alias@profile"), "mode": {"type": "string", "enum": ["manual", "notify", "auto"]},
         "follow": {"type": "string", "enum": ["model", "category"]}, "metric": _s("string", "Benchmark name, e.g. LiveCodeBench"),
         "category": _s("string", "e.g. llm/coding (default: the alias' current category)"),
         "min_gain": _s("number", "Points a challenger must win by"), "fit": {"type": "string", "enum": ["gpu", "offload", "any"]},
         "soak_hours": _s("number", "Minimum age of a new revision before switching (default 24)")}}},
]
TOOLS += [
    {"name": "server_status", "scope": "read", "readOnly": True,
     "description": "This ModelLocker: version, whether a newer release is out and the command to upgrade, storage "
                    "used and free, queued jobs, which sources have keys configured, and the setup steps still to do.",
     "inputSchema": {"type": "object", "properties": {"check_now": _s("boolean", "Look for a new release now instead of using the daily check")}}},
]
TOOLS += [
    {"name": "list_sources", "scope": "read", "readOnly": True,
     "description": "Model sources that take a token (Hugging Face, Civitai): whether one is set, where from, what it "
                    "unlocks and where to get one. Tokens are never returned.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "set_source_key", "scope": "mutate",
     "description": "Save a source token (e.g. a Hugging Face read token) so gated and sign-in-only models can be "
                    "downloaded. An empty value removes the saved token. Environment variables still win.",
     "inputSchema": {"type": "object", "required": ["source", "token"], "properties": {
         "source": {"type": "string", "enum": ["huggingface", "civitai"]}, "token": _s("string", "The token; empty to remove")}}},
    {"name": "test_source_key", "scope": "mutate", "readOnly": True,
     "description": "Check that the saved token works (Hugging Face reports the account it belongs to).",
     "inputSchema": {"type": "object", "required": ["source"], "properties": {"source": {"type": "string", "enum": ["huggingface", "civitai"]}}}},
    {"name": "list_settings", "scope": "read", "readOnly": True,
     "description": "Settings from the Settings page: each one's environment variable, current value, default, and "
                    "whether an environment variable locks it.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "set_settings", "scope": "mutate",
     "description": "Change settings, keyed by environment variable name, e.g. {\"MODELLOCKER_WATCH_HOURS\": \"24\"}. "
                    "Values are text as on the Settings page; locked ones can't be changed. Returns errors, if any; "
                    "nothing is saved when there are.",
     "inputSchema": {"type": "object", "required": ["values"], "properties": {
         "values": {"type": "object", "additionalProperties": {"type": "string"}}}}},
]
BY_NAME = {t["name"]: t for t in TOOLS}


def _model(ctx: Ctx, ref: Any):
    conn = ctx.conn
    ref = str(ref or "").strip()
    if not ref:
        raise ToolError("model is required")
    if ref.isdigit():
        m = conn.execute("SELECT * FROM models WHERE id=?", (int(ref),)).fetchone()
    else:
        m = conn.execute("SELECT * FROM models WHERE lower(repo_id)=lower(?) OR key=?", (ref, ref)).fetchone()
        if m is None:
            alias, _, profile = ref.partition("@")
            m = conn.execute("SELECT m.* FROM aliases a JOIN revisions r ON r.id=a.revision_id JOIN models m "
                             "ON m.id=r.model_id WHERE a.name=? AND a.profile=?",
                             (alias.lower(), (profile or "default").lower())).fetchone()
    if m is None:
        raise ToolError(f"no model {ref!r} in the archive (try search_library)")
    return m


def _latest_rev(ctx: Ctx, m):
    rev = ctx.conn.execute("SELECT * FROM revisions WHERE model_id=? AND status='present' AND NOT quarantined "
                           "ORDER BY downloaded_at DESC, id DESC LIMIT 1", (m["id"],)).fetchone()
    if rev is None:
        if ctx.conn.execute("SELECT 1 FROM revisions WHERE model_id=? AND status='present' AND quarantined",
                            (m["id"],)).fetchone():
            raise ToolError(f"{m['repo_id']} has only a quarantined revision (pickle files can run code when "
                            "loaded); a person must release it on its model page, or call release_quarantine")
        raise ToolError(f"{m['repo_id']} has no downloaded revision yet")
    return rev


def _summary(ctx: Ctx, m, runner=None) -> dict:
    conn = ctx.conn
    size = conn.execute("SELECT COALESCE(SUM(size),0) FROM revisions WHERE model_id=? AND status='present'",
                        (m["id"],)).fetchone()[0]
    aliases = [f"{a['name']}" + ("" if a["profile"] == "default" else f"@{a['profile']}") for a in conn.execute(
        "SELECT a.name, a.profile FROM aliases a JOIN revisions r ON r.id=a.revision_id WHERE r.model_id=?", (m["id"],))]
    fit = ctx.fit(m, runner) if runner is not None else ctx.fit(m)
    sc = ctx.scores(m, fit)
    return {"id": m["id"], "repo": m["repo_id"], "name": m["name"], "category": m["category"], "status": m["status"],
            "size_gb": round(size / 1e9, 1), "fit": {"level": fit.get("level"), "note": (fit.get("tip") or "").splitlines()[0] if fit.get("tip") else "",
                    "speed": fit.get("speed") or ""},
            "scores": sc.get("summary") or None, "aliases": aliases,
            "upstream": m["upstream_state"] or None, "locked": not m["track"],
            "quarantined": m["status"] == "quarantined",
            "updates": "locked" if not m["track"] else ("auto" if m["auto_update"] else "ask")}


def call(ctx: Ctx, name: str, args: dict, base: str) -> Any:
    conn = ctx.conn
    if name == "search_library":
        sql, qa = "SELECT * FROM models WHERE status NOT IN ('discovered')", []
        if args.get("query"):
            sql += " AND (name LIKE ? OR repo_id LIKE ? OR notes LIKE ? OR base_model LIKE ? OR publisher LIKE ?)"
            qa += [f"%{args['query']}%"] * 5
        if args.get("collection"):
            sql += (" AND id IN (SELECT cm.model_id FROM collection_models cm JOIN collections c ON c.id=cm.collection_id "
                    "WHERE c.slug=? OR lower(c.name)=lower(?))")
            qa += [args["collection"], args["collection"]]
        if args.get("category"):
            sql += " AND (category=? OR category LIKE ?)"
            qa += [args["category"], args["category"].rstrip("/") + "/%"]
        from . import machines
        if args.get("machine"):
            mc = machines.by_name(conn, str(args["machine"]))
            if mc is None:
                raise ToolError(f"no machine called {args['machine']}; see list_machines")
        else:
            mc = machines.default(conn)
        runner = machines.runner(mc)
        rows = [_summary(ctx, m, runner) for m in conn.execute(sql + " ORDER BY category, name", qa)]
        if args.get("fits_only"):
            rows = [r for r in rows if r["fit"]["level"] in ("gpu", "offload")]
        return {"machine": runner.name, "models": rows[: int(args.get("limit") or 50)]}
    if name == "model_details":
        m = _model(ctx, args.get("model"))
        out = _summary(ctx, m)
        out.update({k: m[k] for k in ("notes", "license", "publisher", "base_model", "params", "context_len",
                                       "limitations", "engines") if m[k]})
        out["revisions"] = []
        for r in conn.execute("SELECT * FROM revisions WHERE model_id=? AND status!='deleted' ORDER BY downloaded_at DESC",
                              (m["id"],)):
            files = [{"path": f["relpath"], "size": f["size"], "sha256": f["sha256"]} for f in
                     conn.execute("SELECT * FROM files WHERE revision_id=? ORDER BY relpath", (r["id"],))]
            out["revisions"].append({"id": r["id"], "revision": r["revision"], "status": r["status"],
                                     "quarantined": bool(r["quarantined"]), "path": r["path"],
                                     "location": r["location"] or "main",
                                     "pinned": bool(r["pinned"]), "downloaded_at": r["downloaded_at"], "files": files})
        return out
    if name == "how_to_use":
        ref = str(args.get("model") or "")
        if ref.isdigit():
            ref = _model(ctx, ref)["repo_id"]
        try:
            info = ctx.use_info(base, ref)
        except LookupError as exc:
            raise ToolError(str(exc)) from exc
        h = (args.get("harness") or "").lower()
        if h:
            info["use"] = {k: v for k, v in info["use"].items() if k.lower().startswith(h)}
            if not info["use"]:
                raise ToolError(f"no {h} route for this model")
        return info
    if name == "list_machines":
        from . import machines
        return [{"name": r["name"], "gpu": r["gpu"], "vram_gb": r["vram_gb"], "ram_gb": r["ram_gb"],
                 "gpus": [{"name": g["name"], "vram_gb": g["vram_gb"]} for g in machines.gpu_list(r)],
                 "unified_memory": bool(r["unified"]), "default": bool(r["is_default"])} for r in machines.all_machines(conn)]
    if name == "list_aliases":
        return [{"alias": a["name"], "profile": a["profile"], "model": a["repo_id"], "revision": a["revision"]}
                for a in conn.execute("SELECT a.*, r.revision, m.repo_id FROM aliases a JOIN revisions r ON "
                                      "r.id=a.revision_id JOIN models m ON m.id=r.model_id ORDER BY a.name, a.profile")]
    if name == "job_status":
        cols = "j.id, j.kind, j.status, j.message, j.created_at, j.updated_at, m.repo_id AS model"
        if args.get("job_id") is not None:
            j = conn.execute(f"SELECT {cols} FROM jobs j LEFT JOIN models m ON m.id=j.model_id WHERE j.id=?",
                             (int(args["job_id"]),)).fetchone()
            if j is None:
                raise ToolError("no such job")
            from .errors import explain
            return {**dict(j), "hint": explain(j["message"]) if j["status"] == "failed" else ""}
        return [dict(j) for j in conn.execute(f"SELECT {cols} FROM jobs j LEFT JOIN models m ON m.id=j.model_id "
                                               "ORDER BY j.id DESC LIMIT 20")]
    if name == "check_updates":
        return {"last_check": db.kv_get(conn, "last_watch"),
                "models": [{"id": m["id"], "repo": m["repo_id"], "state": m["upstream_state"],
                            "upstream_revision": m["upstream_sha"] or None,
                            "renamed_to": db.kv_get(conn, f"renamed:{m['id']}") or None} for m in conn.execute(
                    "SELECT * FROM models WHERE track=1 AND upstream_state IN ('update-available','removed','gated',"
                    "'disabled','check-failed') ORDER BY name")]}
    if name == "lock_model":
        m = _model(ctx, args.get("model"))
        locked = args.get("locked", True) not in (False, "false", 0, "0")
        conn.execute("UPDATE models SET track=?, auto_update=CASE WHEN ? THEN 0 ELSE auto_update END WHERE id=?",
                     (0 if locked else 1, int(locked), m["id"]))
        if locked:
            conn.execute("UPDATE models SET upstream_state='ok' WHERE id=? AND upstream_state IN "
                         "('update-available','check-failed')", (m["id"],))
        db.event(conn, "locked" if locked else "unlocked", m["key"], m["id"])
        if not locked and not m["track"]:
            from . import watch
            watch.request_check(conn, m["id"])                 # checked right away, not at the next weekly check
            return {"model": m["repo_id"], "locked": False, "checking": True}
        return {"model": m["repo_id"], "locked": locked}
    if name == "skip_update":
        from . import watch
        m = _model(ctx, args.get("model"))
        waiting = watch.offered(conn, m)
        if m["upstream_state"] != "update-available" or not waiting:
            raise ToolError(f"{m['repo_id']} has no update waiting")
        db.kv_set(conn, f"skipped:{m['id']}", waiting)
        conn.execute("UPDATE models SET upstream_state='ok' WHERE id=?", (m["id"],))
        db.event(conn, "update-skipped", f"{m['key']}: staying on the archived revision, skipped {waiting[:12]}", m["id"])
        return {"model": m["repo_id"], "skipped": waiting}
    if name == "set_auto_update":
        from . import watch
        m = _model(ctx, args.get("model"))
        on = args.get("enabled") not in (False, "false", 0, "0", None)
        if m["status"] == "discovered":
            raise ToolError(f"{m['repo_id']} is only discovered; add it first (add_model)")
        if on and m["source"] not in watch.AUTO_SOURCES:
            raise ToolError("only Hugging Face, Civitai and ModelScope models can download new versions automatically")
        db.kv_set(conn, watch.hold_key(m["id"]), "")
        if on:
            db.kv_set(conn, f"skipped:{m['id']}", "")
        conn.execute("UPDATE models SET auto_update=?, track=CASE WHEN ? THEN 1 ELSE track END WHERE id=?",
                     (int(on), int(on), m["id"]))
        db.event(conn, "auto-update-on" if on else "auto-update-off", m["key"], m["id"])
        if on and not m["track"]:
            watch.request_check(conn, m["id"])
        return {"model": m["repo_id"], "auto_update": on, "locked": bool(not on and not m["track"]),
                "checking": bool(on and not m["track"])}
    if name == "download_model":
        m = _model(ctx, args.get("model"))
        return {"job_id": ctx.queue("download", m["id"], str(args.get("revision") or "").strip()), "model": m["repo_id"]}
    if name == "verify_model":
        m = _model(ctx, args.get("model"))
        rev = _latest_rev(ctx, m)
        return {"job_id": ctx.queue("verify", m["id"], revision_id=rev["id"]), "revision": rev["revision"]}
    if name == "push_to_ollama":
        from . import ollama
        m = _model(ctx, args.get("model"))
        target, oname = str(args.get("target") or ""), str(args.get("name") or "").strip().lower()
        if target not in ctx.settings.ollama_targets:
            raise ToolError(f"unknown target; configured: {', '.join(ctx.settings.ollama_targets) or 'none'}")
        if not ollama.valid_name(oname):
            raise ToolError("not a valid Ollama model name")
        rev = _latest_rev(ctx, m)
        from . import serve
        have = serve.revision_files(conn, rev["id"])
        main = serve.primary_file(m["category"], have)
        if not main or not main.lower().endswith(".gguf") or serve.is_sharded(main):
            raise ToolError("Ollama needs a single-file GGUF (this model's newest revision has none, "
                            "or it is split into shards)")
        proj = serve.projector_file(have) if args.get("projector", True) not in (False, "false", 0, "0") else None
        files = [main] + ([proj] if proj else [])
        return {"job_id": ctx.queue("ollama-push", m["id"], revision_id=rev["id"],
                                    params={"target": target, "name": oname, "files": files})}
    if name == "set_alias":
        m = _model(ctx, args.get("model"))
        rev = _latest_rev(ctx, m)
        alias = str(args.get("alias") or "").strip().lower()
        profile = str(args.get("profile") or "default").strip().lower()
        from . import serve
        if problem := serve.alias_problem(conn, alias, profile):
            raise ToolError(problem)
        conn.execute("INSERT INTO aliases(name, profile, revision_id, updated_at) VALUES (?,?,?,?) ON CONFLICT(name, "
                     "profile) DO UPDATE SET revision_id=excluded.revision_id, updated_at=excluded.updated_at",
                     (alias, profile, rev["id"], db.now()))
        db.event(conn, "alias", f"{alias} [{profile}] -> {rev['path']} (agent)", m["id"])
        db.write_manifest(conn, ctx.settings.root)
        return {"alias": alias, "profile": profile, "model": m["repo_id"], "revision": rev["revision"]}
    if name == "delete_revision":
        try:
            ctx.delete_revision(int(args["revision_id"]), str(args.get("confirm") or ""))
        except Exception as exc:
            raise ToolError(str(exc)) from exc
        return {"deleted": int(args["revision_id"])}
    if name == "release_quarantine":
        rev = conn.execute("SELECT * FROM revisions WHERE id=?", (int(args.get("revision_id") or 0),)).fetchone()
        release = args.get("release", True) not in (False, "false", 0, "0")
        if rev is None or rev["status"] != "present":
            raise ToolError("no downloaded revision with that id (see model_details)")
        if str(args.get("confirm") or "") != rev["revision"]:
            raise ToolError("confirm must equal the revision's commit id")
        if bool(rev["quarantined"]) != release:
            raise ToolError("that revision is not quarantined" if release else "that revision is already quarantined")
        job = ctx.queue("release" if release else "quarantine", rev["model_id"], revision_id=rev["id"])
        return {"job": job, "revision_id": rev["id"], "action": "release" if release else "quarantine",
                "note": "track it with job_status; local paths change when it finishes"}
    if name in ctx.extra:
        try:
            return ctx.extra[name](args, base)
        except (ToolError, LookupError, ValueError) as exc:
            raise ToolError(str(exc)) from exc
    raise ToolError(f"unknown tool {name}")


# --- MCP over HTTP -----------------------------------------------------------------------------------------------

def _tool_listing(scopes: set[str]) -> list[dict]:
    out = []
    for t in TOOLS:
        ann = {"readOnlyHint": bool(t.get("readOnly")), "destructiveHint": bool(t.get("destructive")),
               "openWorldHint": False}
        out.append({"name": t["name"], "description": t["description"] + ("" if t["scope"] in scopes else
                    f" (needs an API key with the {t['scope']} scope)"), "inputSchema": t["inputSchema"],
                    "annotations": ann})
    return out


def router(ctx: Ctx, base_url: Callable[[Request], str], version: str = "1") -> APIRouter:
    r = APIRouter()

    def handle(msg: dict, key_id: int | None, scopes: set[str], base: str) -> dict | None:
        mid, method, params = msg.get("id"), msg.get("method", ""), msg.get("params") or {}
        if mid is None:                        # a notification: nothing to answer
            return None

        def ok(result: Any) -> dict:
            return {"jsonrpc": "2.0", "id": mid, "result": result}

        def err(code: int, text: str) -> dict:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}
        if method == "initialize":
            want = params.get("protocolVersion")
            return ok({"protocolVersion": want if want in PROTOCOLS else PROTOCOLS[0],
                       "capabilities": {"tools": {"listChanged": False}},
                       "serverInfo": {"name": "modellocker", "version": version}, "instructions": INSTRUCTIONS})
        if method == "ping":
            return ok({})
        if method == "tools/list":
            return ok({"tools": _tool_listing(scopes)})
        if method == "tools/call":
            name, args = params.get("name", ""), params.get("arguments") or {}
            tool = BY_NAME.get(name)
            if tool is None:
                return err(-32602, f"unknown tool {name}")
            if tool["scope"] not in scopes:
                log_call(ctx.conn, key_id, name, args, False, "scope")
                return ok({"isError": True, "content": [{"type": "text", "text":
                           f"Refused: {name} needs an API key with the '{tool['scope']}' scope."}]})
            try:
                result = call(ctx, name, args, base)
            except ToolError as exc:
                log_call(ctx.conn, key_id, name, args, False, str(exc))
                return ok({"isError": True, "content": [{"type": "text", "text": str(exc)}]})
            log_call(ctx.conn, key_id, name, args, True)
            text = json.dumps(result, indent=1, default=str)
            res: dict = {"content": [{"type": "text", "text": text}]}
            if isinstance(result, dict):
                res["structuredContent"] = result
            return ok(res)
        return err(-32601, f"method not found: {method}")

    @r.post("/mcp")
    async def mcp(request: Request):
        auth = authenticate(ctx.conn, request.headers.get("authorization"), ctx.settings.anon_scopes)
        if auth is None:
            return JSONResponse({"error": "invalid API key"}, status_code=401,
                                headers={"WWW-Authenticate": 'Bearer realm="modellocker"'})
        key_id, scopes = auth
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            # a web page can only send a form or text/plain without asking first; MCP clients always send JSON
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {
                "code": -32600, "message": "send JSON with Content-Type: application/json"}}, status_code=415)
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}},
                                status_code=400)
        base = base_url(request)
        if isinstance(body, list):
            out = [x for x in (handle(m, key_id, scopes, base) for m in body if isinstance(m, dict)) if x]
            return JSONResponse(out) if out else Response(status_code=202)
        if not isinstance(body, dict):
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}},
                                status_code=400)
        out = handle(body, key_id, scopes, base)
        return JSONResponse(out) if out else Response(status_code=202)

    @r.api_route("/mcp", methods=["GET", "DELETE"])
    def mcp_no_stream():
        return Response(status_code=405, headers={"Allow": "POST"})

    @r.get("/api/agent/log")
    def agent_log(request: Request, limit: int = 100):
        auth = authenticate(ctx.conn, request.headers.get("authorization"), ctx.settings.anon_scopes)
        if auth is None or "read" not in auth[1]:
            return JSONResponse({"error": "needs the read scope"}, status_code=401)
        rows = ctx.conn.execute("SELECT l.at, k.name AS key, l.tool, l.args, l.ok, l.detail FROM api_log l LEFT JOIN "
                                "api_keys k ON k.id=l.key_id ORDER BY l.id DESC LIMIT ?", (min(limit, 1000),))
        return [dict(x) for x in rows]

    return r
