"""A read-only, Hugging Face-compatible endpoint over the archive.

Point any HF-aware tool at it and it downloads from your verified copies instead of the internet:

    HF_ENDPOINT=http://nas:8770/hf hf download Qwen/Qwen3-Embedding-0.6B          # huggingface_hub, transformers, vLLM, SGLang
    MODEL_ENDPOINT=http://nas:8770/hf/ llama-server -hf unsloth/Qwen3.5-9B-GGUF:Q4_K_M  # llama.cpp

Only what is archived is served (no passthrough to huggingface.co). Besides real repo ids, every alias is a
virtual repo: `library/<alias>`; its revision `main` is the default profile, any other revision name is a profile
(`--revision laptop`). Implemented: model info (`/api/models/...`), refs, file tree, `resolve` (GET/HEAD, ranges),
and the llama.cpp `-hf` manifest (`/v2/<repo>/manifests/<tag>`).
"""
from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from . import serve

SHA = re.compile(r"^[0-9a-f]{7,64}$")
ALIAS_ORG = "library"
LATEST = {"", "main", "master", "head", "latest"}


def _hub_time(iso: str) -> str:
    """Our timestamps are '2026-12-10T05:08:21+00:00'; the Hub client wants '...T05:08:21.000Z'."""
    return (iso or "1970-01-01T00:00:00+00:00")[:19] + ".000Z"


def _not_found(what: str) -> HTTPException:
    # huggingface_hub turns X-Error-Code into the right exception (RepositoryNotFoundError, EntryNotFoundError...)
    code = {"repo": "RepoNotFound", "revision": "RevisionNotFound", "file": "EntryNotFound"}[what]
    return HTTPException(404, f"{what} not found in this archive", headers={"X-Error-Code": code})


def router(conn: Any, settings: Any) -> APIRouter:
    r = APIRouter(prefix="/hf")

    def find(repo_id: str, revision: str) -> Any:
        """-> revision row (+ category, repo_id), or raise 404. Aliases are virtual repos library/<alias>."""
        revision = (revision or "main").strip()
        if repo_id.startswith(ALIAS_ORG + "/"):
            alias = repo_id.split("/", 1)[1]
            row = None
            if SHA.match(revision.lower()):   # clients re-ask by the commit they got from model_info
                row = conn.execute(
                    "SELECT r.*, m.category FROM aliases a JOIN revisions r ON r.id=a.revision_id "
                    "JOIN models m ON m.id=r.model_id WHERE a.name=? AND r.revision LIKE ? AND r.status='present' AND NOT r.quarantined "
                    "LIMIT 1", (alias.lower(), revision.lower() + "%")).fetchone()
            if row is None:
                profile = "default" if revision.lower() in LATEST else revision
                row = serve.resolve_alias(conn, alias, profile)
            if row is None:
                raise _not_found("repo")
            return row
        model = conn.execute("SELECT * FROM models WHERE repo_id=? AND source='hf'", (repo_id,)).fetchone() or \
            conn.execute("SELECT * FROM models WHERE lower(repo_id)=lower(?)", (repo_id,)).fetchone()
        if model is None:
            raise _not_found("repo")
        base = ("SELECT r.*, ? AS category FROM revisions r WHERE r.model_id=? AND r.status='present' AND NOT r.quarantined", )
        if revision.lower() in LATEST:
            row = conn.execute(base[0] + " ORDER BY r.downloaded_at DESC, r.id DESC LIMIT 1",
                               (model["category"], model["id"])).fetchone()
        elif SHA.match(revision.lower()):
            row = conn.execute(base[0] + " AND r.revision LIKE ? ORDER BY r.id DESC LIMIT 1",
                               (model["category"], model["id"], revision.lower() + "%")).fetchone()
        else:
            row = None
        if row is None:
            raise _not_found("revision")
        return row

    def files_of(rev: Any) -> list[Any]:
        return conn.execute("SELECT relpath, size, sha256 FROM files WHERE revision_id=? ORDER BY relpath",
                            (rev["id"],)).fetchall()

    def info(repo_id: str, rev: Any) -> dict:
        files = files_of(rev)
        model = conn.execute("SELECT * FROM models WHERE id=?", (rev["model_id"],)).fetchone()
        return {
            "_id": f"archive-{rev['id']}", "id": repo_id, "modelId": repo_id, "sha": rev["revision"],
            "author": repo_id.split("/")[0], "private": False, "gated": False, "disabled": False,
            "downloads": 0, "likes": 0, "tags": ["archived"], "library_name": None,
            "pipeline_tag": None, "lastModified": _hub_time(rev["downloaded_at"]), "createdAt": _hub_time(rev["downloaded_at"]),
            "cardData": {"license": model["license"] or None} if model else {},
            "siblings": [{"rfilename": f["relpath"], "size": f["size"],
                          "lfs": {"sha256": f["sha256"], "size": f["size"], "pointerSize": 134}} for f in files],
            "usedStorage": sum(f["size"] for f in files),
        }

    @r.get("/api/models/{org}/{name}")
    def model_info(org: str, name: str):
        repo_id = f"{org}/{name}"
        return info(repo_id, find(repo_id, "main"))

    @r.get("/api/models/{org}/{name}/revision/{revision:path}")
    def model_info_rev(org: str, name: str, revision: str):
        repo_id = f"{org}/{name}"
        return info(repo_id, find(repo_id, revision))

    @r.get("/api/models/{org}/{name}/refs")
    def refs(org: str, name: str):
        """Branches -> commits (llama.cpp resolves `main` this way). The archive's newest copy is `main`."""
        rev = find(f"{org}/{name}", "main")
        return {"branches": [{"name": "main", "ref": "refs/heads/main", "targetCommit": rev["revision"]}],
                "tags": [], "converts": []}

    @r.get("/api/models/{org}/{name}/tree/{revision}")
    @r.get("/api/models/{org}/{name}/tree/{revision}/{path:path}")
    def tree(org: str, name: str, revision: str, path: str = "", recursive: bool = False):
        rev = find(f"{org}/{name}", revision)
        prefix = path.strip("/")
        out, dirs = [], set()
        for f in files_of(rev):
            rel = f["relpath"]
            if prefix and not rel.startswith(prefix + "/"):
                continue
            rest = rel[len(prefix) + 1:] if prefix else rel
            if not recursive and "/" in rest:
                d = (prefix + "/" if prefix else "") + rest.split("/", 1)[0]
                if d not in dirs:
                    dirs.add(d)
                    out.append({"type": "directory", "path": d, "oid": "0" * 40, "size": 0})
                continue
            out.append({"type": "file", "path": rel, "size": f["size"], "oid": f["sha256"][:40],
                        "lfs": {"oid": f["sha256"], "size": f["size"], "pointerSize": 134}})
        if recursive:
            for f in files_of(rev):
                parts = PurePosixPath(f["relpath"]).parts[:-1]
                for i in range(1, len(parts) + 1):
                    d = "/".join(parts[:i])
                    if d not in dirs and (not prefix or d.startswith(prefix + "/")):
                        dirs.add(d)
                        out.append({"type": "directory", "path": d, "oid": "0" * 40, "size": 0})
        return JSONResponse(out)

    @r.api_route("/{org}/{name}/resolve/{revision}/{path:path}", methods=["GET", "HEAD"])
    def resolve(org: str, name: str, revision: str, path: str):
        rev = find(f"{org}/{name}", revision)
        f = conn.execute("SELECT * FROM files WHERE revision_id=? AND relpath=?", (rev["id"], path)).fetchone()
        if f is None:
            raise _not_found("file")
        base = settings.rev_dir(rev).resolve()
        target = (base / path).resolve()
        if base not in target.parents or not target.is_file():
            raise _not_found("file")
        conn.execute("UPDATE models SET last_used=datetime('now') WHERE id=?", (rev["model_id"],))
        etag = f'"{f["sha256"]}"'
        headers = {"X-Repo-Commit": rev["revision"], "ETag": etag, "X-Linked-Etag": etag,
                   "X-Linked-Size": str(f["size"]), "Accept-Ranges": "bytes"}
        return FileResponse(target, headers=headers, filename=target.name)

    @r.get("/v2/{org}/{name}/manifests/{tag}")
    def llamacpp_manifest(org: str, name: str, tag: str, request: Request):
        """What llama.cpp's `-hf repo[:quant]` asks for: which GGUF (and vision projector) to fetch."""
        rev = find(f"{org}/{name}", "main")
        files = [(f["relpath"], f["size"]) for f in files_of(rev)]
        ggufs = [(p, s) for p, s in files if p.lower().endswith(".gguf") and not serve.PROJECTOR.search(p)]
        if not ggufs:
            raise _not_found("file")
        want = tag.lower()
        if want not in LATEST:
            ggufs = [(p, s) for p, s in ggufs if want in p.lower()]
            if not ggufs:
                raise _not_found("file")
        main = serve.primary_file(rev["category"] if rev["category"].startswith("llm") else "llm/general", ggufs)
        size = dict(files)[main]
        out = {"ggufFile": {"rfilename": main, "size": size, "blobId": None}}
        proj = serve.projector_file(files)
        if proj:
            out["mmprojFile"] = {"rfilename": proj, "size": dict(files)[proj]}
        return out

    return r
