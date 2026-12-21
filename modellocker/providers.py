"""Sources beyond Hugging Face and Civitai: ModelScope, the Ollama library, and plain URLs.

Each download is verified against a hash the source publishes (ModelScope lists a SHA-256 for every file, Ollama
blobs are addressed by their SHA-256, a URL can carry #sha256=...), then committed like any other revision.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import sqlite3
import time
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import quote, urlparse

from . import db
from .config import Settings
from . import archive
from .fetch import (FetchError, IntegrityError, PICKLE_EXT, Stopped, StopCheck, check_free_space, commit_snapshot, is_weight,
                    remove_tree,
                    library_used, parse_patterns, safe_relpath, sha256_file, staging_dir, SMALL_FILE_LIMIT)

MODELSCOPE = "https://modelscope.cn/api/v1/models"
OLLAMA_REGISTRY = "https://registry.ollama.ai/v2"
OLLAMA_ACCEPT = "application/vnd.docker.distribution.manifest.v2+json"
OLLAMA_FILES = {"application/vnd.ollama.image.model": "model.gguf", "application/vnd.ollama.image.projector": "mmproj.gguf",
                "application/vnd.ollama.image.template": "template", "application/vnd.ollama.image.params": "params",
                "application/vnd.ollama.image.system": "system", "application/vnd.ollama.image.license": "LICENSE",
                "application/vnd.ollama.image.messages": "messages"}


def stream_to(http: Any, url: str, dest, *, headers: dict | None = None, stop: StopCheck | None = None,
              auth_hint: str = "", attempts: int = 6, max_bytes: int | None = None) -> None:
    """GET url into dest, resuming the .part file with a Range request when the connection drops."""
    for attempt in range(1, attempts + 1):
        part = dest.with_name(dest.name + ".part")
        before = part.stat().st_size if part.exists() else 0
        try:
            return _stream_once(http, url, dest, headers=headers, stop=stop, auth_hint=auth_hint, max_bytes=max_bytes)
        except (FetchError, Stopped):
            raise
        except Exception as exc:  # noqa: BLE001 - dropped connections, timeouts
            name = exc.__class__.__name__
            if attempt == attempts or not any(k in name for k in ("Protocol", "Timeout", "Network", "Read", "Connect")):
                raise
            grew = (part.stat().st_size if part.exists() else 0) > before
            time.sleep(0 if grew else min(30, 2 ** attempt))


def _stream_once(http: Any, url: str, dest, *, headers: dict | None, stop: StopCheck | None, auth_hint: str,
                 max_bytes: int | None = None) -> None:
    part = dest.with_name(dest.name + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    h = dict(headers or {})
    offset = part.stat().st_size if part.exists() else 0
    if offset:
        h["Range"] = f"bytes={offset}-"
    with http.stream("GET", url, headers=h, follow_redirects=True, timeout=60) as r:
        if r.status_code == 416:
            pass
        elif r.status_code in (401, 403):
            raise FetchError(f"{urlparse(url).netloc} refused the download (HTTP {r.status_code}){auth_hint}")
        else:
            r.raise_for_status()
            mode = "ab" if offset and r.status_code == 206 else "wb"
            written = offset if mode == "ab" else 0
            with open(part, mode) as f:
                for i, chunk in enumerate(r.iter_bytes(8 * 1024 * 1024)):
                    written += len(chunk)
                    if max_bytes is not None and written > max_bytes:
                        f.close()
                        part.unlink(missing_ok=True)
                        raise FetchError(f"{dest.name}: the download passed {max_bytes / 1e9:.2f} GB, more than the "
                                         "archive size limit leaves room for; stopped")
                    f.write(chunk)
                    if stop is not None and i % 16 == 15 and (action := stop()):
                        raise Stopped(action)
    part.replace(dest)


def _begin(settings: Settings, conn, job, model, total: int, name: str):
    if library_used(conn) + total > settings.cap_bytes:
        raise FetchError(f"would exceed the {settings.cap_bytes / 1e9:.0f} GB cap "
                         f"({library_used(conn) / 1e9:.1f} GB used + {total / 1e9:.1f} GB)")
    staging = staging_dir(settings, model, f"job{job['id']}-{name}")
    staging.mkdir(parents=True, exist_ok=True)
    check_free_space(staging, total)
    conn.execute("UPDATE jobs SET staging=?, total=?, updated_at=? WHERE id=?", (str(staging), total, db.now(), job["id"]))
    return staging


def _already(conn, model, revision: str) -> bool:
    return bool(conn.execute("SELECT 1 FROM revisions WHERE model_id=? AND revision=? AND status='present'",
                             (model["id"], revision)).fetchone())


def _check(path, expected: str, rel: str) -> str:
    digest = sha256_file(path)
    if expected and digest != expected.lower():
        path.unlink(missing_ok=True)
        raise IntegrityError(f"{rel}: sha256 mismatch")
    return digest


# ---------- ModelScope ----------

def modelscope_head(http: Any, repo: str, branch: str = "master") -> str:
    data = http.get(f"{MODELSCOPE}/{repo}/revisions", timeout=30).raise_for_status().json()
    for b in ((data.get("Data") or {}).get("RevisionMap") or {}).get("Branches") or []:
        if b.get("Revision") == branch:
            return b["Sha"]
    raise FetchError(f"ModelScope: no branch {branch!r} for {repo}")


def modelscope_files(http: Any, repo: str, revision: str) -> list[dict]:
    data = http.get(f"{MODELSCOPE}/{repo}/repo/files", params={"Revision": revision, "Recursive": "true"},
                    timeout=60).raise_for_status().json()
    if data.get("Code") not in (200, None) or "Data" not in data:
        raise FetchError(f"ModelScope: {data.get('Message') or 'no such repo'}")
    return [f for f in (data["Data"].get("Files") or []) if f.get("Type") == "blob"]


def select_modelscope(files: list[dict], patterns: list[str]) -> list[dict]:
    out = []
    for f in files:
        name = f["Path"]
        if name == ".gitattributes":
            continue
        if is_weight(name):
            if not patterns or any(fnmatch.fnmatch(name, p) or fnmatch.fnmatch(PurePosixPath(name).name, p) for p in patterns):
                out.append(f)
        elif int(f.get("Size") or 0) <= SMALL_FILE_LIMIT:
            out.append(f)
    return out


def run_modelscope(settings: Settings, conn: sqlite3.Connection, job, model, http: Any,
                   stop: StopCheck | None = None) -> str:
    repo = model["repo_id"]
    sha = job["requested_revision"] or modelscope_head(http, repo)
    if _already(conn, model, sha):
        return f"already archived at {sha[:12]}"
    patterns = parse_patterns(model["include_patterns"])
    chosen = select_modelscope(modelscope_files(http, repo, sha), patterns)
    if patterns and not any(is_weight(f["Path"]) for f in chosen):
        raise FetchError(f"no weight files match {patterns}")
    staging = _begin(settings, conn, job, model, sum(int(f.get("Size") or 0) for f in chosen), f"ms-{sha[:12]}")
    files = []
    for f in chosen:
        rel = safe_relpath(f["Path"])
        path = staging / rel
        if stop is not None and (action := stop()):
            raise Stopped(action)
        if not (path.is_file() and path.stat().st_size == int(f.get("Size") or -1)):
            stream_to(http, f"{MODELSCOPE}/{repo}/repo?Revision={sha}&FilePath={quote(f['Path'])}", path, stop=stop)
        digest = _check(path, f.get("Sha256") or "", rel)
        files.append({"relpath": rel, "size": path.stat().st_size, "sha256": digest,
                      "upstream_check": "modelscope-sha256" if f.get("Sha256") else "none"})
    quarantine = any(PurePosixPath(f["relpath"]).suffix.lower() in PICKLE_EXT for f in files)
    commit_snapshot(settings, conn, model, sha, staging, files, model["license"] or "", quarantine,
                    {"source_url": f"https://modelscope.cn/models/{repo}/files?Revision={sha}", "include_patterns": patterns})
    return f"archived {sha[:12]} from ModelScope" + (" (quarantined: pickle files)" if quarantine else "")


def check_modelscope(conn, m, http: Any) -> str:
    sha = modelscope_head(http, m["repo_id"])
    return _state(conn, m, sha)


# ---------- Ollama library ----------

def ollama_ref(repo_id: str) -> tuple[str, str]:
    """'library/qwen3:0.6b' -> ('library/qwen3', '0.6b')."""
    name, _, tag = repo_id.partition(":")
    return name, tag or "latest"


def ollama_manifest(http: Any, repo_id: str) -> tuple[bytes, dict]:
    name, tag = ollama_ref(repo_id)
    r = http.get(f"{OLLAMA_REGISTRY}/{name}/manifests/{tag}", headers={"Accept": OLLAMA_ACCEPT}, timeout=30)
    if r.status_code == 404:
        raise FetchError(f"Ollama library has no {name.removeprefix('library/')}:{tag}")
    r.raise_for_status()
    return r.content, json.loads(r.content)


def run_ollama(settings: Settings, conn: sqlite3.Connection, job, model, http: Any, stop: StopCheck | None = None) -> str:
    body, man = ollama_manifest(http, model["repo_id"])
    revision = hashlib.sha256(body).hexdigest()
    if _already(conn, model, revision):
        return f"already archived at {revision[:12]}"
    name, _ = ollama_ref(model["repo_id"])
    blobs = [(OLLAMA_FILES.get(layer.get("mediaType", "")), layer) for layer in man.get("layers") or []]
    blobs = [(fname, layer) for fname, layer in blobs if fname]
    if man.get("config"):
        blobs.append(("config.json", man["config"]))
    if not any(fname == "model.gguf" for fname, _ in blobs):
        raise FetchError("this Ollama model has no GGUF layer")
    staging = _begin(settings, conn, job, model, sum(int(layer.get("size") or 0) for _, layer in blobs), f"ollama-{revision[:12]}")
    files, seen = [], set()
    for fname, layer in blobs:
        if fname in seen:
            continue
        seen.add(fname)
        path = staging / fname
        digest = str(layer["digest"]).removeprefix("sha256:")
        if stop is not None and (action := stop()):
            raise Stopped(action)
        if not (path.is_file() and path.stat().st_size == int(layer.get("size") or -1)):
            stream_to(http, f"{OLLAMA_REGISTRY}/{name}/blobs/{layer['digest']}", path, stop=stop)
        _check(path, digest, fname)
        files.append({"relpath": fname, "size": path.stat().st_size, "sha256": digest, "upstream_check": "ollama-sha256"})
    (staging / "ollama-manifest.json").write_bytes(body)
    files.append({"relpath": "ollama-manifest.json", "size": len(body), "sha256": revision, "upstream_check": "ollama-sha256"})
    commit_snapshot(settings, conn, model, revision, staging, files, "", False,
                    {"source_url": f"https://ollama.com/{name.removeprefix('library/')}", "ollama_manifest": man})
    return f"archived {model['repo_id'].removeprefix('library/')} ({revision[:12]}) from the Ollama library"


def check_ollama(conn, m, http: Any) -> str:
    body, _ = ollama_manifest(http, m["repo_id"])
    return _state(conn, m, hashlib.sha256(body).hexdigest())


# ---------- plain URL ----------

def split_url(raw: str) -> tuple[str, str]:
    """'https://x/y.gguf#sha256=abc' -> ('https://x/y.gguf', 'abc')."""
    url, _, frag = raw.partition("#")
    sha = frag.removeprefix("sha256=").lower() if frag.startswith("sha256=") else ""
    return url, sha


def run_url(settings: Settings, conn: sqlite3.Connection, job, model, http: Any, stop: StopCheck | None = None) -> str:
    url = model["repo_id"]
    pinned = (model["pinned_sha256"] if "pinned_sha256" in model.keys() else "") or ""
    expected = (job["requested_revision"] or pinned or "").lower()
    if expected and _already(conn, model, expected):
        return f"already archived at {expected[:12]}"
    fname = safe_relpath(PurePosixPath(urlparse(url).path).name or "download.bin")
    is_zip = fname.lower().endswith(".zip")
    if is_zip and not expected:
        raise FetchError("a .zip is only unpacked when its SHA-256 is pinned: add the model again with "
                         "#sha256=<its SHA-256> at the end of the link")
    head = http.head(url, follow_redirects=True, timeout=30)
    total = int(head.headers.get("content-length") or 0) if head.status_code < 400 else 0
    staging = _begin(settings, conn, job, model, total, f"url-{hashlib.sha1(url.encode()).hexdigest()[:10]}")
    room = max(0, settings.cap_bytes - library_used(conn))
    path = staging / fname
    if not path.is_file():                                   # a retry keeps a finished download
        stream_to(http, url, path, stop=stop, max_bytes=room)
    digest = _check(path, expected, fname)
    if _already(conn, model, digest):
        remove_tree(staging)
        return f"already archived at {digest[:12]} (the file did not change)"
    files = [{"relpath": fname, "size": path.stat().st_size, "sha256": digest,
              "upstream_check": "url-sha256" if expected else "none"}]
    with open(path, "rb") as fh:          # read 8 bytes to tell what it is; nothing is loaded or unpickled
        first = fh.read(8)
    quarantine = archive.looks_like_pickle(fname, first) and not is_zip
    extra = {"source_url": url, "expected_sha256": expected or None}
    if is_zip:
        folder = safe_relpath(PurePosixPath(fname).stem or "archive")
        out = staging / folder
        if out.exists():
            remove_tree(out)                                 # a half-unpacked earlier try
        check_free_space(out, archive.unpacked_size(path))   # the disk, not just the size limit, must hold it
        unpacked = archive.extract_zip(path, out, max_total=max(0, room - path.stat().st_size))
        for f in unpacked:
            files.append({"relpath": f"{folder}/{f['relpath']}", "size": f["size"], "sha256": f["sha256"],
                          "upstream_check": "archive-sha256"})
        held = [f["relpath"] for f in unpacked if f["pickle"]]
        quarantine = quarantine or bool(held)
        extra.update({"archive": fname, "unpacked_to": folder, "pickle_files": held})
    commit_snapshot(settings, conn, model, digest, staging, files, model["license"] or "", quarantine, extra)
    etag = head.headers.get("etag") or head.headers.get("last-modified") or ""
    if etag:
        conn.execute("UPDATE models SET upstream_sha=? WHERE id=?", (etag, model["id"]))
        db.kv_set(conn, f"upstream-new:{model['id']}", "")
    msg = f"archived {fname} ({digest[:12]})" + (", SHA-256 matched" if expected else ", no published hash to check against")
    if is_zip:
        msg += f", unpacked {len(files) - 1} files into {folder}/"
    return msg + (" (quarantined: pickle files)" if quarantine else "")


def check_url(conn, m, http: Any) -> str:
    head = http.head(m["repo_id"], follow_redirects=True, timeout=30)
    if head.status_code in (404, 410):
        return "removed"
    head.raise_for_status()
    etag = head.headers.get("etag") or head.headers.get("last-modified") or ""
    if not etag or not m["upstream_sha"]:
        if etag:
            conn.execute("UPDATE models SET upstream_sha=? WHERE id=?", (etag, m["id"]))
        return "ok"
    if etag == m["upstream_sha"]:
        db.kv_set(conn, f"upstream-new:{m['id']}", "")
        return "ok"
    if db.kv_get(conn, f"upstream-new:{m['id']}") != etag:      # the archived file's ETag stays in upstream_sha
        db.kv_set(conn, f"upstream-new:{m['id']}", etag)
        if m["pinned_sha256"] if "pinned_sha256" in m.keys() else "":
            db.event(conn, "upstream-changed", f"{m['key']}: the file changed upstream ({etag[:24]}), so it no longer "
                     "matches the pinned SHA-256. Your copy is kept; to take the new file, add the link again with "
                     "its new #sha256=", m["id"])
        else:
            db.event(conn, "new-revision", f"{m['key']}: the file changed upstream ({etag[:24]})", m["id"])
    if m["pinned_sha256"] if "pinned_sha256" in m.keys() else "":
        return "ok"                  # a pinned file can't update itself: offering an update would only fail the check
    return "update-available"


def _state(conn, m, upstream: str) -> str:
    have = conn.execute("SELECT 1 FROM revisions WHERE model_id=? AND revision=? AND status!='deleted'",
                        (m["id"], upstream)).fetchone()
    any_rev = conn.execute("SELECT 1 FROM revisions WHERE model_id=? AND status!='deleted'", (m["id"],)).fetchone()
    state = "ok" if have else ("update-available" if any_rev else "not-downloaded")
    if state == "update-available" and m["upstream_sha"] != upstream:
        db.event(conn, "new-revision", f"{m['key']}: new upstream {upstream[:12]}", m["id"])
    conn.execute("UPDATE models SET upstream_sha=? WHERE id=?", (upstream, m["id"]))
    return state


DOWNLOADERS = {"modelscope": run_modelscope, "ollama": run_ollama, "url": run_url}
CHECKERS = {"modelscope": check_modelscope, "ollama": check_ollama, "url": check_url}
