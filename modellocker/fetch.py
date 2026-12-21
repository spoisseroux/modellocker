"""Download a model revision into staging, verify it, then commit it as an immutable snapshot.

Nothing downloaded is ever imported or executed. Pickle-format weights are committed to
quarantine/ instead of models/.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
from urllib.parse import urlparse
import shutil
import sqlite3
import stat
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable

from . import db
from .config import Settings

WEIGHT_EXT = {
    ".safetensors", ".gguf", ".bin", ".pt", ".pth", ".ckpt", ".onnx", ".pkl", ".pickle",
    ".msgpack", ".h5", ".npz", ".npy", ".tflite", ".mlmodel", ".nemo", ".ot", ".sft",
}
PICKLE_EXT = {".bin", ".pt", ".pth", ".ckpt", ".pkl", ".pickle", ".nemo"}
SAFE_EXT = {".safetensors", ".gguf", ".sft"}
DUPLICATE_EXT = PICKLE_EXT | {".h5", ".msgpack", ".onnx", ".tflite", ".ot", ".mlmodel", ".npz"}
SMALL_FILE_LIMIT = 50 * 10**6
CIVITAI_API = "https://civitai.com/api/v1"


class FetchError(Exception):
    pass


class IntegrityError(FetchError):
    pass


class Stopped(FetchError):
    """The user paused or cancelled the job. `action` is 'pause' or 'cancel'."""

    def __init__(self, action: str):
        super().__init__("paused by request" if action == "pause" else "cancelled by request")
        self.action = action


StopCheck = Callable[[], "str | None"]


def stop_tqdm(stop: StopCheck | None):
    """A tqdm class for huggingface_hub that aborts the transfer when the job is paused or cancelled."""
    if stop is None:
        return None
    import time
    from tqdm.auto import tqdm as base

    class StopTqdm(base):
        _last = 0.0

        def update(self, n=1):
            now = time.monotonic()
            if now - StopTqdm._last > 1.0:
                StopTqdm._last = now
                action = stop()
                if action:
                    raise Stopped(action)
            return super().update(n)
    return StopTqdm


# ---------- helpers ----------

def slug(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", text.replace("/", "__")).strip("._")
    return s or "model"


def model_folder(model) -> str:
    """hf: org__name. Civitai: name-id (as always). Others: source__id, e.g. ollama__library__qwen3_0.6b."""
    src, repo = model["source"], model["repo_id"]
    if src == "hf":
        return slug(repo)
    if src == "civitai":
        return slug(model["name"] + "-" + repo)
    if src == "url":
        u = urlparse(repo)
        return slug(f"url__{u.netloc}__{PurePosixPath(u.path).name}")
    return slug(f"{src}__{repo}")


def safe_relpath(name: str) -> str:
    raw = name.replace("\\", "/")
    parts = raw.split("/")
    if raw.startswith("/") or ":" in parts[0] or any(part in ("..", ".", "") for part in parts):
        raise FetchError(f"unsafe file path from upstream: {name!r}")
    return raw


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def git_blob_sha1(path: Path) -> str:
    size = path.stat().st_size
    h = hashlib.sha1()
    h.update(f"blob {size}\0".encode())
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def tree_size(path: Path) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


def library_used(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COALESCE(SUM(size),0) FROM revisions WHERE status!='deleted'").fetchone()[0]


def is_weight(name: str) -> bool:
    return PurePosixPath(name).suffix.lower() in WEIGHT_EXT


def parse_patterns(text: str) -> list[str]:
    return [p.strip() for p in (text or "").replace("\n", ",").split(",") if p.strip()]


def select_files(siblings: Iterable[Any], patterns: list[str]) -> list[Any]:
    """Weights only when they match a pattern. With no patterns: all weights, except that when a safe
    format (safetensors/GGUF) exists, duplicate pickle/TF/Flax/ONNX copies are skipped.
    Small non-weight files (cards, licenses, configs, tokenizers, chat templates) always."""
    siblings = list(siblings)
    has_safe = any(PurePosixPath(s.rfilename).suffix.lower() in SAFE_EXT for s in siblings)
    chosen = []
    for s in siblings:
        name = s.rfilename
        if name == ".gitattributes":
            continue
        if is_weight(name):
            if not patterns and has_safe and PurePosixPath(name).suffix.lower() in DUPLICATE_EXT:
                continue
            if not patterns or any(fnmatch.fnmatch(name, p) or fnmatch.fnmatch(PurePosixPath(name).name, p) for p in patterns):
                chosen.append(s)
        elif (s.size or 0) <= SMALL_FILE_LIMIT:
            chosen.append(s)
        elif name in patterns:
            # Large non-weight files (e.g. "*.gguf_file" duplicates, archives) only when named exactly,
            # so a quant pattern like "*Q4_K_M*" can't pull in renamed copies.
            chosen.append(s)
    return chosen


def make_readonly(path: Path) -> None:
    for dirpath, dirs, files in os.walk(path):
        for name in files:
            p = os.path.join(dirpath, name)
            os.chmod(p, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    for dirpath, dirs, files in os.walk(path, topdown=False):
        os.chmod(dirpath, 0o555)


def remove_tree(path: Path) -> None:
    """Delete a revision folder without making its files writable first. Unchanged files are hard-linked between
    revisions, so chmod on a file here would also make the newer revision's copy writable. Unlinking only needs
    write access to the folders (on Windows a read-only file is made writable just before it is removed)."""
    if not path.exists():
        return
    for dirpath, dirs, files in os.walk(path):
        os.chmod(dirpath, 0o755)

    def retry(func, p, *_):
        os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
        func(p)
    shutil.rmtree(path, onerror=retry)


def make_writable(path: Path) -> None:
    for dirpath, dirs, files in os.walk(path):
        os.chmod(dirpath, 0o755)
        for name in files:
            os.chmod(os.path.join(dirpath, name), 0o644)


def _card_license(card: Any) -> str:
    if card is None:
        return ""
    value = card.get("license") if hasattr(card, "get") else getattr(card, "license", None)
    if isinstance(value, list):
        value = ", ".join(map(str, value))
    return str(value or "")


# ---------- commit ----------

def model_location(settings: Settings, model: sqlite3.Row) -> str:
    loc = (model["location"] if "location" in model.keys() else "") or settings.default_location
    return loc if loc in settings.all_locations() else "main"


def staging_dir(settings: Settings, model: sqlite3.Row | None, name: str) -> Path:
    """Staging lives on the same disk as the model's location, so committing is an atomic rename."""
    root = settings.loc_root(model_location(settings, model)) if model is not None else settings.root
    return root / "staging" / name


def check_free_space(staging: Path, total: int, margin: int = 256 * 2**20) -> None:
    """Refuse to start a download the disk can't hold (counting files a paused or failed try already finished)."""
    have = sum(p.stat().st_size for p in staging.rglob("*") if p.is_file()) if staging.exists() else 0
    need = max(0, total - have)
    free = shutil.disk_usage(staging if staging.exists() else staging.parent).free
    if need + margin > free:
        raise FetchError(f"not enough free disk space: {need / 1e9:.1f} GB still to download, {free / 1e9:.1f} GB free. "
                         "Free some space, then Try again: files already downloaded are kept")


def owned_staging(settings: Settings, path: str | Path | None) -> Path | None:
    """A job's staging folder, if it is inside one of the archive's locations (never anything else)."""
    if not path:
        return None
    p = Path(path).resolve()
    for root in settings.all_locations().values():
        if Path(root).resolve() in p.parents and p.is_dir():
            return p
    return None


def move_tree(src: Path, dest: Path) -> None:
    try:
        os.rename(src, dest)                            # same filesystem: atomic
    except OSError:
        tmp = dest.with_name(dest.name + ".incoming")
        shutil.copytree(src, tmp)
        os.rename(tmp, dest)
        shutil.rmtree(src, ignore_errors=True)


def commit_snapshot(settings: Settings, conn: sqlite3.Connection, model: sqlite3.Row, revision: str,
                    staging: Path, files: list[dict], license_text: str, quarantine: bool,
                    manifest_extra: dict, replace: bool = False) -> int:
    """Move a verified staging folder into place and record it, as one step: the registry rows are written in a
    transaction that only commits once the folder is in place, so a crash never leaves a revision without its files.

    A revision downloaded again (it was deleted, or verify found it corrupt) reuses its registry row, so aliases and
    links to it keep working. replace=True swaps a present revision for a fuller copy of the same commit (another
    quant added to a model); its unchanged files were hard-linked into staging, so nothing is downloaded twice."""
    existing = conn.execute("SELECT * FROM revisions WHERE model_id=? AND revision=?", (model["id"], revision)).fetchone()
    if existing is not None and existing["status"] == "present" and not replace:
        raise FetchError(f"revision {revision[:12]} is already archived")
    if existing is not None and existing["status"] == "present":
        # Adding files keeps a decision made by hand: a revision you quarantined stays quarantined, and one you
        # released stays released unless the new files bring a pickle it didn't have.
        before = {r["relpath"] for r in conn.execute("SELECT relpath FROM files WHERE revision_id=?", (existing["id"],))}
        added_pickle = any(PurePosixPath(f["relpath"]).suffix.lower() in PICKLE_EXT and f["relpath"] not in before
                           for f in files)
        quarantine = bool(existing["quarantined"]) or (quarantine and added_pickle)
    base = "quarantine" if quarantine else "models"
    rel = f"{base}/{model['category']}/{model_folder(model)}/{slug(revision)}"
    location = model_location(settings, model)
    dest = settings.loc_root(location) / rel
    old_dir = settings.rev_dir(existing) if existing is not None else None
    if dest.exists() and dest != old_dir:
        raise FetchError(f"refusing to overwrite existing revision directory {rel}")
    manifest = {
        "model": model["key"], "source": model["source"], "repo_id": model["repo_id"],
        "revision": revision, "license": license_text, "quarantined": quarantine,
        "downloaded_at": db.now(), "files": files, **manifest_extra,
    }
    (staging / "modellocker-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    dest.parent.mkdir(parents=True, exist_ok=True)
    aside = None
    size = sum(f["size"] for f in files)
    loc_value = "" if location == "main" else location
    with db.tx(conn):
        if existing is not None:
            rev_id = existing["id"]
            conn.execute("UPDATE revisions SET path=?, size=?, license=?, quarantined=?, status='present', downloaded_at=?, "
                         "last_verified=?, location=? WHERE id=?",
                         (rel, size, license_text, int(quarantine), db.now(), db.now(), loc_value, rev_id))
            conn.execute("DELETE FROM files WHERE revision_id=?", (rev_id,))
        else:
            rev_id = conn.execute(
                "INSERT INTO revisions(model_id, revision, path, size, license, quarantined, downloaded_at, last_verified, location) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (model["id"], revision, rel, size, license_text, int(quarantine), db.now(), db.now(), loc_value)).lastrowid
        conn.executemany(
            "INSERT INTO files(revision_id, relpath, size, sha256, upstream_check) VALUES (?,?,?,?,?)",
            [(rev_id, f["relpath"], f["size"], f["sha256"], f["upstream_check"]) for f in files])
        new_status = db.model_status_from_revisions(conn, model["id"], model["status"])
        conn.execute("UPDATE models SET status=?, license=CASE WHEN license='' THEN ? ELSE license END, "
                     "upstream_sha=?, upstream_state='ok', upstream_license=? WHERE id=?",
                     (new_status, license_text, revision, license_text, model["id"]))
        verb = ("quarantined" if quarantine else
                "updated" if existing is not None and existing["status"] == "present" else
                "re-archived" if existing is not None else "archived")
        db.event(conn, verb, f"{model['key']}@{revision} ({size / 1e9:.2f} GB, {len(files)} files) -> {rel}", model["id"])
        # Last, so a failure here rolls the rows back: set the old folder aside, then move the new one in.
        if old_dir is not None and old_dir.exists():
            aside = old_dir.with_name(f"{old_dir.name}.old-{rev_id}")
            os.chmod(old_dir, 0o755)
            os.rename(old_dir, aside)
        try:
            move_tree(staging, dest)
        except BaseException:
            if aside is not None:
                os.rename(aside, old_dir)
            raise
    if aside is not None:
        remove_tree(aside)
    make_readonly(dest)
    return rev_id


# ---------- guarded downloads ----------
# huggingface_hub/hf-xet retry interrupted transfers on their own, and a retry can start a fresh
# "*.incomplete" temp file instead of resuming. On 2026-12-08 one 27 GB shard kept dropping near 2 GB
# and left 727 partial files (1.4 TB) in staging overnight. Every download now goes through
# guarded_download: a few attempts at most, stale partials removed, and a watchdog that keeps only the
# newest partial and fails the job when a file restarts too often.

MAX_ATTEMPTS = 3              # our own retries per file, on top of the library's
MAX_RESTARTS = 20             # distinct partial files seen for one file before we give up
WATCH_SECONDS = 30.0


def partials(staging: Path) -> list[Path]:
    cache = staging / ".cache"
    return sorted(cache.rglob("*.incomplete"), key=lambda p: p.stat().st_mtime) if cache.exists() else []


def prune_partials(staging: Path, keep_newest: bool = False) -> int:
    ps = partials(staging)
    if keep_newest:
        ps = ps[:-1]
    for p in ps:
        p.unlink(missing_ok=True)
    return len(ps)


CHILD = r"""
import json, os, sys
a = json.loads(sys.argv[1])
from huggingface_hub import hf_hub_download
try:
    path = hf_hub_download(a["repo"], a["file"], revision=a["rev"], local_dir=a["dir"], token=os.environ.get("HF_TOKEN") or None)
    print(json.dumps({"ok": path}))
except Exception as exc:
    print(json.dumps({"err": f"{type(exc).__name__}: {exc}"}))
    sys.exit(3)
"""


def killable_download(stop: StopCheck):
    """hf_hub_download in a child process, so pause/cancel can end a transfer mid-file: the xet transfer engine
    swallows exceptions raised from progress callbacks, so stopping it from inside the process doesn't work."""
    import subprocess
    import sys
    import time

    def run(repo_id: str, filename: str, *, revision: str, local_dir: str, token: str | None, **_kw) -> str:
        env = {**os.environ, "HF_HUB_DISABLE_PROGRESS_BARS": "1"}
        if token:
            env["HF_TOKEN"] = token                     # environment, not argv: argv is visible in ps
        proc = subprocess.Popen([sys.executable, "-c", CHILD, json.dumps({"repo": repo_id, "file": filename, "rev": revision,
                                 "dir": local_dir})], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
        last = 0.0
        while proc.poll() is None:
            time.sleep(0.25)
            if time.monotonic() - last >= 1.0:
                last = time.monotonic()
                action = stop()
                if action:
                    proc.terminate()
                    try:
                        proc.wait(10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
                    raise Stopped(action)
        out = (proc.stdout.read() or b"").decode("utf-8", "replace").strip().splitlines()
        result = json.loads(out[-1]) if out else {"err": f"download process exited with code {proc.returncode}"}
        if "ok" in result:
            return result["ok"]
        raise RuntimeError(result["err"])
    return run


def guarded_download(download: Callable[..., str], staging: Path, repo_id: str, filename: str, *,
                     revision: str, token: str | None, attempts: int = MAX_ATTEMPTS,
                     max_restarts: int = MAX_RESTARTS, interval: float = WATCH_SECONDS,
                     stop: StopCheck | None = None) -> str:
    import threading

    last: Exception | None = None
    extra = {}
    if stop is not None and getattr(download, "__module__", "").startswith("huggingface_hub"):
        download = killable_download(stop)
    elif stop is not None:
        extra = {"tqdm_class": stop_tqdm(stop)}
    for attempt in range(1, attempts + 1):
        prune_partials(staging, keep_newest=attempt == 1)    # first attempt may resume a paused partial
        seen: set[str] = set()
        done = threading.Event()
        paused = False

        def watch() -> None:
            while not done.wait(interval):
                seen.update(p.name for p in partials(staging))
                prune_partials(staging, keep_newest=True)   # disk stays bounded whatever the library does

        t = threading.Thread(target=watch, daemon=True, name="download-watchdog")
        t.start()
        try:
            try:
                return download(repo_id, filename, revision=revision, local_dir=str(staging), token=token, **extra)
            except TypeError:
                if not extra:
                    raise
                extra = {}
                return download(repo_id, filename, revision=revision, local_dir=str(staging), token=token)
        except Stopped:
            paused = True                               # keep the partial so Resume can continue it
            raise
        except FetchError:
            raise
        except Exception as exc:  # network errors etc.: retry a bounded number of times
            last = exc
        finally:
            done.set()
            t.join()
            seen.update(p.name for p in partials(staging))
            prune_partials(staging, keep_newest=paused)
        if len(seen) > max_restarts:
            raise FetchError(f"{filename}: transfer restarted {len(seen)} times; giving up") from last
    raise FetchError(f"{filename}: failed after {attempts} attempts: {last.__class__.__name__}: {last}") from last


# ---------- reuse unchanged files ----------

def reusable(settings: Settings, conn: sqlite3.Connection, model_id: int) -> dict[str, Path]:
    """sha256 -> path of files already archived for this model (present revisions), for hard-linking."""
    out: dict[str, Path] = {}
    for f in conn.execute("SELECT f.sha256, f.relpath, r.path, r.location FROM files f JOIN revisions r ON "
                          "r.id=f.revision_id WHERE r.model_id=? AND r.status='present'", (model_id,)):
        p = settings.rev_dir(f) / f["relpath"]
        if f["sha256"] not in out and p.is_file():
            out[f["sha256"]] = p
    return out


def link_or_copy(src: Path, dest: Path) -> bool:
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.unlink(missing_ok=True)     # a paused or failed try left it here: link it again (os.link won't overwrite)
    try:
        os.link(src, dest)
    except OSError:
        try:
            shutil.copyfile(src, dest)
        except OSError:
            return False
    return True


# ---------- Hugging Face ----------

def run_hf(settings: Settings, conn: sqlite3.Connection, job: sqlite3.Row, model: sqlite3.Row,
           api: Any, download: Callable[..., str], stop: StopCheck | None = None) -> str:
    info = api.model_info(model["repo_id"], revision=job["requested_revision"] or None,
                          files_metadata=True, token=settings.hf_token)
    sha = info.sha
    patterns = parse_patterns(model["include_patterns"])
    chosen = select_files(info.siblings or [], patterns)
    if patterns and not any(is_weight(s.rfilename) for s in chosen):
        raise FetchError(f"no weight files match {patterns}")
    have = conn.execute("SELECT * FROM revisions WHERE model_id=? AND revision=? AND status='present'",
                        (model["id"], sha)).fetchone()
    kept: list[dict] = []          # files of the archived copy of this commit that the new pattern doesn't ask for
    if have is not None:
        old_files = {f["relpath"]: dict(f) for f in conn.execute("SELECT * FROM files WHERE revision_id=?", (have["id"],))}
        missing = [s for s in chosen if safe_relpath(s.rfilename) not in old_files]
        if not missing:
            return f"already archived at {sha[:12]}"
        wanted = {safe_relpath(s.rfilename) for s in chosen}
        kept = [f for rel, f in old_files.items() if rel not in wanted]
    reuse = reusable(settings, conn, model["id"])
    total = sum(s.size or 0 for s in chosen if not (s.lfs and s.lfs.sha256 in reuse))
    if library_used(conn) + total > settings.cap_bytes:
        raise FetchError(f"would exceed the {settings.cap_bytes / 1e9:.0f} GB cap "
                         f"({library_used(conn) / 1e9:.1f} GB used + {total / 1e9:.1f} GB)")
    staging = staging_dir(settings, model, f"job{job['id']}-{sha[:12]}")
    staging.mkdir(parents=True, exist_ok=True)
    check_free_space(staging, total)
    conn.execute("UPDATE jobs SET staging=?, total=?, updated_at=? WHERE id=?",
                 (str(staging), total, db.now(), job["id"]))

    files, reused = [], 0
    for f in kept:                 # adding a quant never drops the files you already have
        src = settings.rev_dir(have) / f["relpath"]
        if not link_or_copy(src, staging / f["relpath"]) or sha256_file(staging / f["relpath"]) != f["sha256"]:
            raise IntegrityError(f"{f['relpath']}: the archived copy no longer matches its SHA-256; run Verify")
        files.append({"relpath": f["relpath"], "size": f["size"], "sha256": f["sha256"],
                      "upstream_check": f["upstream_check"]})
        reused += 1
    for s in chosen:
        rel = safe_relpath(s.rfilename)
        path = staging / rel
        if s.lfs and s.lfs.sha256 in reuse and link_or_copy(reuse[s.lfs.sha256], path):
            if sha256_file(path) == s.lfs.sha256:      # re-hashed: the archived copy could have rotted since
                files.append({"relpath": rel, "size": s.size, "sha256": s.lfs.sha256, "upstream_check": "lfs-sha256"})
                reused += 1
                continue                               # identical bytes already archived: no download
            path.unlink(missing_ok=True)               # it didn't match: download a fresh copy below
        if stop is not None and (action := stop()):
            raise Stopped(action)
        if not (path.is_file() and s.size is not None and path.stat().st_size == s.size):   # finished before a pause
            guarded_download(download, staging, model["repo_id"], s.rfilename, revision=sha, token=settings.hf_token,
                             stop=stop)
        if s.size is not None and path.stat().st_size != s.size:
            path.unlink(missing_ok=True)
            raise IntegrityError(f"{rel}: size {path.stat().st_size if path.exists() else 0} != {s.size}")
        digest = sha256_file(path)
        if s.lfs:
            if digest != s.lfs.sha256:
                path.unlink(missing_ok=True)
                raise IntegrityError(f"{rel}: sha256 mismatch")
            check = "lfs-sha256"
        elif s.blob_id:
            if git_blob_sha1(path) != s.blob_id:
                path.unlink(missing_ok=True)
                raise IntegrityError(f"{rel}: git blob mismatch")
            check = "git-blob"
        else:
            check = "none"
        files.append({"relpath": rel, "size": path.stat().st_size, "sha256": digest, "upstream_check": check})

    shutil.rmtree(staging / ".cache", ignore_errors=True)
    quarantine = any(PurePosixPath(f["relpath"]).suffix.lower() in PICKLE_EXT for f in files)
    license_text = _card_license(getattr(info, "card_data", None))
    commit_snapshot(settings, conn, model, sha, staging, files, license_text, quarantine,
                    {"source_url": f"https://huggingface.co/{model['repo_id']}/tree/{sha}",
                     "gated": bool(getattr(info, "gated", False)),
                     "include_patterns": patterns}, replace=have is not None)
    return (f"{'added files to' if have is not None else 'archived'} {sha[:12]}" + (f", {reused} unchanged file{'s' if reused != 1 else ''} reused from the previous revision"
                                       if reused else "") + (" (quarantined: pickle files)" if quarantine else ""))


# ---------- Civitai ----------

def civitai_license(meta: dict) -> str:
    keys = ["allowCommercialUse", "allowDerivatives", "allowDifferentLicense", "allowNoCredit"]
    parts = [f"{k}={meta.get(k)}" for k in keys if k in meta]
    return "civitai: " + ", ".join(parts) if parts else "civitai"


def check_civitai_allowed(meta: dict) -> None:
    """Hard exclusions: real-person likeness and anything flagged as involving minors."""
    if meta.get("poi"):
        raise FetchError("refused: Civitai marks this model as depicting a real person (POI)")
    if meta.get("minor"):
        raise FetchError("refused: Civitai flags this model as involving minors")


def _download_url(http: Any, url: str, dest: Path, token: str | None, stop: StopCheck | None = None) -> None:
    part = dest.with_name(dest.name + ".part")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    offset = part.stat().st_size if part.exists() else 0
    if offset:
        headers["Range"] = f"bytes={offset}-"
    with http.stream("GET", url, headers=headers, follow_redirects=True, timeout=60) as r:
        if r.status_code == 416:
            pass  # already complete
        elif r.status_code in (401, 403):
            raise FetchError("Civitai requires an API token for this file (set CIVITAI_TOKEN)")
        else:
            r.raise_for_status()
            mode = "ab" if offset and r.status_code == 206 else "wb"
            with open(part, mode) as f:
                for i, chunk in enumerate(r.iter_bytes(8 * 1024 * 1024)):
                    f.write(chunk)
                    if stop is not None and i % 16 == 15 and (action := stop()):
                        raise Stopped(action)
    part.replace(dest)


def run_civitai(settings: Settings, conn: sqlite3.Connection, job: sqlite3.Row, model: sqlite3.Row, http: Any,
                stop: StopCheck | None = None) -> str:
    meta = http.get(f"{CIVITAI_API}/models/{model['repo_id']}", timeout=30).raise_for_status().json()
    check_civitai_allowed(meta)
    vid = job["requested_revision"] or model["civitai_version"]
    if not vid:
        versions = meta.get("modelVersions") or []
        if not versions:
            raise FetchError("model has no versions")
        vid = str(versions[0]["id"])
    vid = str(vid).lstrip("v")
    revision = f"v{vid}"
    if conn.execute("SELECT 1 FROM revisions WHERE model_id=? AND revision=? AND status='present'",
                    (model["id"], revision)).fetchone():
        return f"already archived at {revision}"
    ver = http.get(f"{CIVITAI_API}/model-versions/{vid}", timeout=30).raise_for_status().json()
    patterns = parse_patterns(model["include_patterns"])
    entries = [f for f in ver.get("files", []) if not patterns or any(fnmatch.fnmatch(f["name"], p) for p in patterns)]
    if not entries:
        raise FetchError("no files selected in this version")
    total = int(sum(f.get("sizeKB", 0) * 1024 for f in entries))
    if library_used(conn) + total > settings.cap_bytes:
        raise FetchError(f"would exceed the {settings.cap_bytes / 1e9:.0f} GB cap")
    staging = staging_dir(settings, model, f"job{job['id']}-civitai-{vid}")
    staging.mkdir(parents=True, exist_ok=True)
    check_free_space(staging, total)
    conn.execute("UPDATE jobs SET staging=?, total=?, updated_at=? WHERE id=?", (str(staging), total, db.now(), job["id"]))

    files = []
    for entry in entries:
        name = safe_relpath(PurePosixPath(entry["name"]).name)
        path = staging / name
        if not path.exists():
            _download_url(http, entry["downloadUrl"], path, settings.civitai_token, stop)
        expected = ((entry.get("hashes") or {}).get("SHA256") or "").lower()
        digest = sha256_file(path)
        if expected and digest != expected:
            path.unlink(missing_ok=True)
            raise IntegrityError(f"{name}: sha256 mismatch")
        files.append({"relpath": name, "size": path.stat().st_size, "sha256": digest,
                      "upstream_check": "civitai-sha256" if expected else "none"})
    for fname, payload in (("civitai-model.json", meta), ("civitai-version.json", ver)):
        p = staging / fname
        p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        files.append({"relpath": fname, "size": p.stat().st_size, "sha256": sha256_file(p), "upstream_check": "none"})

    quarantine = any(PurePosixPath(f["relpath"]).suffix.lower() in PICKLE_EXT for f in files) or any(
        (e.get("metadata") or {}).get("format") == "PickleTensor" for e in entries)
    commit_snapshot(settings, conn, model, revision, staging, files, civitai_license(meta), quarantine,
                    {"source_url": f"https://civitai.com/models/{model['repo_id']}?modelVersionId={vid}",
                     "base_model": ver.get("baseModel", "")})
    if not model["base_model"] and ver.get("baseModel"):
        conn.execute("UPDATE models SET base_model=? WHERE id=?", (ver["baseModel"], model["id"]))
    return f"archived {revision}" + (" (quarantined: pickle files)" if quarantine else "")


# ---------- verification ----------

def verify_revision(settings: Settings, conn: sqlite3.Connection, revision_id: int) -> str:
    rev = conn.execute("SELECT * FROM revisions WHERE id=?", (revision_id,)).fetchone()
    if rev is None or rev["status"] == "deleted":
        raise FetchError("revision not present")
    bad = []
    for f in conn.execute("SELECT * FROM files WHERE revision_id=?", (revision_id,)):
        path = settings.rev_dir(rev) / f["relpath"]
        if not path.exists() or path.stat().st_size != f["size"] or sha256_file(path) != f["sha256"]:
            bad.append(f["relpath"])
    if bad:
        conn.execute("UPDATE revisions SET status='corrupt' WHERE id=?", (revision_id,))
        db.event(conn, "corrupt", f"{rev['path']}: damaged or missing on disk: {', '.join(bad)}. Restore it from "
                 "an off-site copy or download it again.", rev["model_id"])
        return f"CORRUPT: {', '.join(bad)}"
    conn.execute("UPDATE revisions SET status='present', last_verified=? WHERE id=?", (db.now(), revision_id))
    return "verified ok"
