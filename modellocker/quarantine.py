"""Release a quarantined revision into models/, or quarantine one again.

Quarantine is per revision: a revision whose only weights are pickle files (.bin .pt .pth .ckpt .pkl) lands
under quarantine/ and is never served. Releasing is a person's decision. It moves the folder to the
matching models/ path, rewrites its manifest and records who-did-what in History. Runs as a worker job, so
it survives a restart, and a retry after a crash finishes the job instead of failing it.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from . import db
from .config import Settings
from .fetch import FetchError, make_readonly, remove_tree, sha256_file

MANIFESTS = ("modellocker-manifest.json", "ai-library-manifest.json")
BUSY_KINDS = ("verify", "move", "backup", "restore", "ollama-push", "release", "quarantine")


def swapped_path(path: str, release: bool) -> str:
    src, dst = ("quarantine/", "models/") if release else ("models/", "quarantine/")
    if not path.startswith(src):
        raise FetchError(f"unexpected revision path {path!r}: it should start with {src}")
    return dst + path[len(src):]


def pickle_files(conn, rev_id: int) -> list[str]:
    from .providers import PICKLE_EXT
    return [f["relpath"] for f in conn.execute("SELECT relpath FROM files WHERE revision_id=? ORDER BY relpath",
                                               (rev_id,))
            if Path(f["relpath"]).suffix.lower() in PICKLE_EXT]


def _manifest_matches(folder: Path, rev) -> bool:
    for name in MANIFESTS:
        p = folder / name
        if p.is_file():
            try:
                return json.loads(p.read_text(encoding="utf-8")).get("revision") == rev["revision"]
            except (OSError, ValueError):
                return False
    return False


def _rewrite_manifest(folder: Path, release: bool) -> None:
    for name in MANIFESTS:
        p = folder / name
        if not p.is_file():
            continue
        data = json.loads(p.read_text(encoding="utf-8"))
        data["quarantined"] = not release
        data["released_at" if release else "quarantined_at"] = db.now()
        os.chmod(folder, 0o755)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.chmod(p, 0o644)
        os.replace(tmp, p)


def _move(src: Path, dest: Path, conn, rev_id: int) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(src, 0o755)                     # renaming a folder to a new parent needs write access to the folder itself
    try:
        os.rename(src, dest)
        return
    except OSError:
        pass                                 # another filesystem: copy, check every hash, then swap
    tmp = dest.with_name(dest.name + ".incoming")
    if tmp.exists():
        remove_tree(tmp)
    shutil.copytree(src, tmp)
    for f in conn.execute("SELECT relpath, sha256 FROM files WHERE revision_id=?", (rev_id,)):
        if f["sha256"] and sha256_file(tmp / f["relpath"]) != f["sha256"]:
            remove_tree(tmp)
            raise FetchError(f"{f['relpath']}: the copy does not match its SHA-256; nothing was moved")
    os.rename(tmp, dest)
    remove_tree(src)


def _prune_empty(start: Path, stop: Path) -> None:
    p = start
    while p != stop and stop in p.parents:
        try:
            os.chmod(p, 0o755)
            p.rmdir()
        except OSError:
            return
        p = p.parent


def set_quarantine(settings: Settings, conn, rev_id: int, release: bool, job_id: int | None = None) -> str:
    rev = conn.execute("SELECT r.*, m.key FROM revisions r JOIN models m ON m.id=r.model_id WHERE r.id=?",
                       (rev_id,)).fetchone()
    if rev is None:
        raise FetchError("revision not found")
    if rev["status"] != "present":
        raise FetchError(f"only a downloaded revision can be {'released' if release else 'quarantined'} "
                         f"(this one is {rev['status']})")
    if bool(rev["quarantined"]) != release:
        return "already released" if release else "already quarantined"
    busy = conn.execute(f"SELECT id, kind FROM jobs WHERE revision_id=? AND status IN ('queued','running','paused') "
                        f"AND kind IN ({','.join('?' * len(BUSY_KINDS))}) AND id!=?",
                        (rev_id, *BUSY_KINDS, job_id or 0)).fetchone()
    if busy is None:     # a download adding files to this model may be about to replace this revision
        busy = conn.execute("SELECT id, kind FROM jobs WHERE model_id=? AND kind='download' AND status='running' "
                            "AND id!=?", (rev["model_id"], job_id or 0)).fetchone()
    if busy:
        raise FetchError(f"job {busy['id']} ({busy['kind']}) is using this revision; try again when it has finished")
    new_rel = swapped_path(rev["path"], release)
    root = settings.loc_root(rev["location"] or "main")
    src, dest = root / rev["path"], root / new_rel
    if src.exists():
        if dest.exists():
            raise FetchError(f"{new_rel} already exists; move or delete it first")
        _move(src, dest, conn, rev_id)
    elif not (dest.exists() and _manifest_matches(dest, rev)):
        raise FetchError(f"the revision folder is missing ({rev['path']}); run Verify or Rebuild")
    _rewrite_manifest(dest, release)
    make_readonly(dest)
    _prune_empty(src.parent, root / rev["path"].split("/", 1)[0])
    names = pickle_files(conn, rev_id)
    with db.tx(conn):
        conn.execute("UPDATE revisions SET path=?, quarantined=? WHERE id=?", (new_rel, int(not release), rev_id))
        m = conn.execute("SELECT status FROM models WHERE id=?", (rev["model_id"],)).fetchone()
        conn.execute("UPDATE models SET status=? WHERE id=?",
                     (db.model_status_from_revisions(conn, rev["model_id"], m["status"]), rev["model_id"]))
        if release:
            db.event(conn, "released", f"{rev['key']}@{rev['revision'][:12]} out of quarantine -> {new_rel}. "
                     f"Pickle files ({', '.join(names[:5]) or 'none'}) can run code when loaded. Paths changed: "
                     "re-copy local paths and llama-swap.yaml", rev["model_id"])
        else:
            db.event(conn, "quarantined", f"{rev['key']}@{rev['revision'][:12]} quarantined by hand -> {new_rel}",
                     rev["model_id"])
    db.write_manifest(conn, settings.root)
    return (f"released into {new_rel}" if release else f"quarantined into {new_rel}")
