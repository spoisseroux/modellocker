"""Hands-off upkeep: alias upgrade policies and scheduled pruning.

Alias policy (per alias + profile)
  mode    manual  nothing automatic (default)
          notify  record an event when a better pick exists
          auto    retarget the alias, keeping the previous pick for one-click rollback
  follow  model     the newest verified revision of the model the alias points at
          category  the best-scoring model in a category, by one benchmark, that fits the GPU machine
  A candidate must be at least `soak_hours` old (time to spot a bad upload) and fully hash-checked.

Scheduled prune (MODELLOCKER_PRUNE = off | report | auto)
  Once a day the prune suggestions become a plan; each planned revision gets a delete-after date
  `grace_days` out. `report` only records the plan and an event; `auto` deletes once the date passes
  and the revision is still a suggestion (pinning it, aliasing it, or a newer suggestion list removes it).
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from . import db, fit as fitmod, machines, prune
from .config import Settings

MODES = ("manual", "notify", "auto")
FOLLOW = ("model", "category")
FITS = {"gpu": ("gpu",), "offload": ("gpu", "offload"), "any": ("gpu", "offload", "no", "unknown")}
NUM = re.compile(r"-?\d+(?:\.\d+)?")


def _ts(s: str) -> datetime:
    d = datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def score(conn, model_key: str, metric: str) -> float | None:
    best = None
    for b in conn.execute("SELECT value FROM benchmarks WHERE model_key=? AND lower(name)=lower(?) AND basis=''",
                          (model_key, metric)):
        m = NUM.search(str(b["value"]))
        if m:
            v = float(m.group(0))
            best = v if best is None else max(best, v)
    return best


def _ready(conn, rev, soak_hours: float, now: datetime) -> bool:
    if rev["status"] != "present" or rev["quarantined"] or _ts(rev["downloaded_at"]) > now - timedelta(hours=soak_hours):
        return False
    return not conn.execute("SELECT 1 FROM files WHERE revision_id=? AND (sha256 IS NULL OR sha256='')", (rev["id"],)).fetchone()


def _newest_ready(conn, model_id: int, soak: float, now: datetime):
    for r in conn.execute("SELECT * FROM revisions WHERE model_id=? AND status='present' AND NOT quarantined ORDER BY downloaded_at DESC, id DESC",
                          (model_id,)):
        if _ready(conn, r, soak, now):
            return r
    return None


def candidate(conn, p, runner: fitmod.Runner, now: datetime) -> tuple[Any, str]:
    """-> (revision row or None, reason)."""
    cur = conn.execute("SELECT r.*, m.key, m.category FROM aliases a JOIN revisions r ON r.id=a.revision_id "
                       "JOIN models m ON m.id=r.model_id WHERE a.name=? AND a.profile=?", (p["name"], p["profile"])).fetchone()
    soak = float(p["soak_hours"] or 0)
    if p["follow"] == "model":
        if cur is None:
            return None, "alias points nowhere"
        new = _newest_ready(conn, cur["model_id"], soak, now)
        if new is None or new["id"] == cur["id"] or _ts(new["downloaded_at"]) <= _ts(cur["downloaded_at"]):
            return None, "already on the newest verified revision"
        return new, f"newer revision {new['revision'][:12]} of the same model"
    metric = (p["metric"] or "").strip()
    if not metric:
        return None, "pick a benchmark to rank by"
    category = p["category"] or (cur["category"] if cur else "")
    if not category:
        return None, "pick a category"
    allowed = FITS.get(p["fit"] or "gpu", FITS["gpu"])
    best, best_score = None, None
    for m in conn.execute("SELECT * FROM models WHERE category=? AND status!='rejected'", (category,)):
        s = score(conn, m["key"], metric)
        if s is None:
            continue
        rev = _newest_ready(conn, m["id"], soak, now)
        if rev is None:
            continue
        files = conn.execute("SELECT relpath, size FROM files WHERE revision_id=?", (rev["id"],)).fetchall()
        if fitmod.assess(category, [(f["relpath"], f["size"]) for f in files], runner=runner)["level"] not in allowed:
            continue
        if best_score is None or s > best_score:
            best, best_score = (rev, m), s
    if best is None:
        return None, f"no downloaded {category} model with a {metric} score fits"
    rev, m = best
    cur_score = score(conn, cur["key"], metric) if cur else None
    if cur is not None:
        if rev["id"] == cur["id"]:
            return None, f"current pick is the best ({metric} {best_score:g})"
        if rev["model_id"] == cur["model_id"]:
            if _ts(rev["downloaded_at"]) <= _ts(cur["downloaded_at"]):
                return None, f"current pick is the best ({metric} {best_score:g})"
        elif cur_score is not None and best_score < cur_score + float(p["min_gain"] or 0):
            return None, (f"best alternative {m['name']} scores {best_score:g} on {metric}, "
                          f"needs {cur_score + float(p['min_gain'] or 0):g}")
    was = f" vs {cur_score:g}" if cur_score is not None else ""
    return rev, f"{m['name']} scores {best_score:g} on {metric}{was}"


def evaluate(conn: sqlite3.Connection, settings: Settings, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    machines.ensure(conn, settings)
    out = []
    for p in conn.execute("SELECT * FROM alias_policies WHERE mode IN ('notify','auto')").fetchall():
        rev, reason = candidate(conn, p, machines.runner(machines.for_profile(conn, p["profile"])), now)
        label = p["name"] + ("" if p["profile"] == "default" else f"@{p['profile']}")
        decision = f"{rev['id']}:{reason}" if rev is not None else reason
        if rev is not None and p["mode"] == "auto":
            prev = conn.execute("SELECT revision_id FROM aliases WHERE name=? AND profile=?", (p["name"], p["profile"])).fetchone()
            conn.execute("INSERT INTO aliases(name, profile, revision_id, updated_at) VALUES (?,?,?,?) ON CONFLICT(name, profile) "
                         "DO UPDATE SET revision_id=excluded.revision_id, updated_at=excluded.updated_at",
                         (p["name"], p["profile"], rev["id"], db.now()))
            conn.execute("UPDATE alias_policies SET previous_revision_id=? WHERE name=? AND profile=?",
                         (prev["revision_id"] if prev else None, p["name"], p["profile"]))
            db.event(conn, "alias-upgraded", f"{label} -> {rev['path']}: {reason}", rev["model_id"])
            out.append({"alias": label, "action": "upgraded", "reason": reason, "revision_id": rev["id"]})
        elif rev is not None and decision != p["last_decision"]:
            db.event(conn, "alias-upgrade-available", f"{label} could move to {rev['path']}: {reason}", rev["model_id"])
            out.append({"alias": label, "action": "suggested", "reason": reason, "revision_id": rev["id"]})
        conn.execute("UPDATE alias_policies SET last_decision=?, last_checked=? WHERE name=? AND profile=?",
                     (decision, db.now(), p["name"], p["profile"]))
    if out:
        db.write_manifest(conn, settings.root)
    return out


def set_policy(conn, name: str, profile: str, mode: str, follow: str = "model", metric: str = "", category: str = "",
               min_gain: float = 0, fit: str = "gpu", soak_hours: float = 24) -> None:
    if mode not in MODES or follow not in FOLLOW or fit not in FITS:
        raise ValueError("unknown mode, follow or fit")
    if mode != "manual" and follow == "category" and not metric.strip():
        raise ValueError("ranking a category needs a benchmark name, e.g. LiveCodeBench")
    conn.execute(
        "INSERT INTO alias_policies(name, profile, mode, follow, metric, category, min_gain, fit, soak_hours, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(name, profile) DO UPDATE SET mode=excluded.mode, follow=excluded.follow, "
        "metric=excluded.metric, category=excluded.category, min_gain=excluded.min_gain, fit=excluded.fit, "
        "soak_hours=excluded.soak_hours, last_decision='', updated_at=excluded.updated_at",
        (name.lower(), profile.lower() or "default", mode, follow, metric.strip(), category.strip(), float(min_gain), fit,
         float(soak_hours), db.now()))


def rollback(conn, settings: Settings, name: str, profile: str) -> str:
    p = conn.execute("SELECT * FROM alias_policies WHERE name=? AND profile=?", (name, profile)).fetchone()
    if p is None or not p["previous_revision_id"]:
        raise ValueError("nothing to roll back to")
    rev = conn.execute("SELECT * FROM revisions WHERE id=? AND status='present' AND NOT quarantined", (p["previous_revision_id"],)).fetchone()
    if rev is None:
        raise ValueError("the previous revision is no longer present")
    conn.execute("UPDATE aliases SET revision_id=?, updated_at=? WHERE name=? AND profile=?", (rev["id"], db.now(), name, profile))
    conn.execute("UPDATE alias_policies SET mode=CASE mode WHEN 'auto' THEN 'notify' ELSE mode END, previous_revision_id=NULL "
                 "WHERE name=? AND profile=?", (name, profile))   # don't flip straight back
    db.event(conn, "alias", f"{name} [{profile}] rolled back to {rev['path']}; policy set to notify", rev["model_id"])
    db.write_manifest(conn, settings.root)
    return rev["path"]


# ---------- scheduled prune ----------

def prune_plan(conn: sqlite3.Connection, settings: Settings, now: datetime | None = None) -> dict:
    """Refresh the plan from the current suggestions; delete overdue entries when mode is auto. Returns a report."""
    now = now or datetime.now(timezone.utc)
    cands = {c["revision_id"]: c for c in prune.candidates(conn, settings.keep_revisions)}
    conn.execute(f"DELETE FROM prune_plan WHERE revision_id NOT IN ({','.join('?' * len(cands)) or 'NULL'})", list(cands))
    after = (now + timedelta(days=settings.prune_grace_days)).isoformat(timespec="seconds")
    for rid in cands:
        conn.execute("INSERT OR IGNORE INTO prune_plan(revision_id, planned_at, delete_after) VALUES (?,?,?)",
                     (rid, now.isoformat(timespec="seconds"), after))
    deleted, freed = [], 0
    if settings.prune_mode == "auto":
        for row in conn.execute("SELECT * FROM prune_plan WHERE delete_after <= ?", (now.isoformat(timespec="seconds"),)).fetchall():
            rev = conn.execute("SELECT * FROM revisions WHERE id=?", (row["revision_id"],)).fetchone()
            try:
                prune.delete_revision(settings, conn, rev["id"], rev["revision"])
            except Exception as exc:  # noqa: BLE001 - keep going; report it
                db.event(conn, "prune-skipped", f"{cands[rev['id']]['model']}@{rev['revision'][:12]}: {exc}", rev["model_id"])
                continue
            conn.execute("DELETE FROM prune_plan WHERE revision_id=?", (rev["id"],))
            deleted.append(rev["id"])
            freed += rev["size"] or 0
    plan = [dict(r) | {"model": cands[r["revision_id"]]["model"], "size": cands[r["revision_id"]]["size"]}
            for r in conn.execute("SELECT * FROM prune_plan ORDER BY delete_after") if r["revision_id"] in cands]
    report = {"mode": settings.prune_mode, "planned": plan, "planned_bytes": sum(p["size"] or 0 for p in plan),
              "deleted": deleted, "freed_bytes": freed}
    db.kv_set(conn, "last_prune", now.isoformat())
    if deleted:
        db.event(conn, "pruned", f"scheduled prune deleted {len(deleted)} revision(s), {freed / 1e9:.1f} GB freed")
    elif plan and settings.prune_mode != "off":
        first = plan[0]["delete_after"][:10]
        verb = "would be deleted from" if settings.prune_mode == "report" else "will be deleted from"
        db.event(conn, "prune-report", f"{len(plan)} old revision(s), {report['planned_bytes'] / 1e9:.1f} GB, {verb} {first}; "
                 "pin one to keep it")
    return report


def prune_due(conn, settings: Settings, now: datetime | None = None) -> bool:
    if settings.prune_mode not in ("report", "auto"):
        return False
    last = db.kv_get(conn, "last_prune")
    return not last or (now or datetime.now(timezone.utc)) - _ts(last) >= timedelta(hours=24)
