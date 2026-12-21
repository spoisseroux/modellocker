"""Retention. Only suggests; deleting needs an explicit confirmation from the UI."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from . import db
from .config import Settings
from .fetch import remove_tree, FetchError

PROTECTED_UPSTREAM = ("removed", "gated", "disabled")


def candidates(conn: sqlite3.Connection, keep: int) -> list[dict]:
    """Revisions older than the newest `keep` of each model that are not pinned, not aliased,
    and whose model still exists upstream (a vanished model's copies are never suggested)."""
    out = []
    aliased = {r[0] for r in conn.execute("SELECT revision_id FROM aliases")}
    for m in conn.execute("SELECT * FROM models"):
        if m["upstream_state"] in PROTECTED_UPSTREAM or m["priority"] == "critical":
            continue
        revs = conn.execute("SELECT * FROM revisions WHERE model_id=? AND status!='deleted' "
                            "ORDER BY downloaded_at DESC, id DESC", (m["id"],)).fetchall()
        for r in revs[keep:]:
            if r["pinned"] or r["id"] in aliased:
                continue
            out.append({"revision_id": r["id"], "model": m["key"], "revision": r["revision"],
                        "size": r["size"], "downloaded_at": r["downloaded_at"]})
    return out


def usage(conn: sqlite3.Connection, settings: Settings) -> dict:
    used = conn.execute("SELECT COALESCE(SUM(size),0) FROM revisions WHERE status!='deleted'").fetchone()[0]
    by_cat = conn.execute(
        "SELECT m.category, COALESCE(SUM(r.size),0) AS size FROM revisions r JOIN models m ON m.id=r.model_id "
        "WHERE r.status!='deleted' GROUP BY m.category ORDER BY size DESC").fetchall()
    return {"used": used, "cap": settings.cap_bytes, "by_category": [dict(r) for r in by_cat]}


def delete_revision(settings: Settings, conn: sqlite3.Connection, revision_id: int, confirm: str) -> str:
    rev = conn.execute("SELECT r.*, m.key, m.upstream_state FROM revisions r JOIN models m ON m.id=r.model_id "
                       "WHERE r.id=?", (revision_id,)).fetchone()
    if rev is None or rev["status"] == "deleted":
        raise FetchError("revision not found")
    if confirm != rev["revision"]:
        raise FetchError("confirmation text does not match the revision id")
    if rev["upstream_state"] in PROTECTED_UPSTREAM:
        raise FetchError("this model is gone upstream; its local copies are not deletable here")
    if rev["pinned"] or conn.execute("SELECT 1 FROM aliases WHERE revision_id=?", (revision_id,)).fetchone():
        raise FetchError("revision is pinned or used by an alias")
    path = settings.rev_dir(rev).resolve()
    if settings.loc_root(rev["location"]).resolve() not in path.parents:
        raise FetchError("revision path escapes the library root")
    if path.exists():
        remove_tree(path)
    conn.execute("UPDATE revisions SET status='deleted' WHERE id=?", (revision_id,))
    db.event(conn, "deleted", f"{rev['key']}@{rev['revision']} ({rev['size'] / 1e9:.2f} GB freed)", rev["model_id"])
    return "deleted"


def delete_model(settings: Settings, conn: sqlite3.Connection, model_id: int) -> dict:
    """Remove a model and every copy of it: its folders, revisions and registry rows. Refuses while an alias points at
    it (tools pulling the alias would break) or a job for it is queued or running. Returns what was freed."""
    m = conn.execute("SELECT * FROM models WHERE id=?", (model_id,)).fetchone()
    if m is None:
        raise FetchError("model not found")
    names = [r[0] for r in conn.execute(
        "SELECT a.name || CASE WHEN a.profile='default' THEN '' ELSE '@' || a.profile END FROM aliases a "
        "JOIN revisions r ON r.id=a.revision_id WHERE r.model_id=? ORDER BY a.name", (model_id,))]
    if names:
        raise FetchError(f"aliases still point at it ({', '.join(names)}): remove or move them on Aliases first")
    if m["upstream_state"] in PROTECTED_UPSTREAM:
        raise FetchError("it is gone upstream, so this may be the last copy anywhere: it can't be deleted here")
    if conn.execute("SELECT 1 FROM revisions WHERE model_id=? AND pinned=1 AND status!='deleted'", (model_id,)).fetchone():
        raise FetchError("a revision of it is pinned: unpin it first")
    if conn.execute("SELECT 1 FROM jobs WHERE model_id=? AND status IN ('queued','running')", (model_id,)).fetchone():
        raise FetchError("a job for it is queued or running: cancel it on Activity first")
    revs = conn.execute("SELECT * FROM revisions WHERE model_id=?", (model_id,)).fetchall()
    freed = 0
    for rev in revs:
        if rev["status"] == "deleted":
            continue
        path = settings.rev_dir(rev).resolve()
        if settings.loc_root(rev["location"]).resolve() not in path.parents:
            raise FetchError("revision path escapes the library root")
        if path.exists():
            remove_tree(path)
        try:
            path.parent.rmdir()                                  # the model's own folder, once it holds nothing
        except OSError:
            pass
        freed += rev["size"] or 0
    ids = [r["id"] for r in revs]
    marks = ",".join("?" * len(ids))
    if ids:
        for table in ("files", "prune_plan", "backups"):
            conn.execute(f"DELETE FROM {table} WHERE revision_id IN ({marks})", ids)
        conn.execute(f"DELETE FROM revisions WHERE id IN ({marks})", ids)
    root = settings.root.resolve()
    for j in conn.execute("SELECT staging FROM jobs WHERE model_id=? AND staging!=''", (model_id,)).fetchall():
        staging = Path(j["staging"]).resolve()                  # a paused or failed download's partial files
        if root in staging.parents and staging.is_dir():
            remove_tree(staging)
    conn.execute("DELETE FROM jobs WHERE model_id=?", (model_id,))
    conn.execute("UPDATE events SET model_id=NULL WHERE model_id=?", (model_id,))
    conn.execute("DELETE FROM models WHERE id=?", (model_id,))
    db.kv_set(conn, f"dismissed:{m['key']}", db.now())          # a watched publisher doesn't bring it back
    db.event(conn, "deleted", f"{m['key']} removed ({freed / 1e9:.2f} GB freed)")
    return {"name": m["name"], "freed": freed}
