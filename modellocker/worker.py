"""Background worker: runs queued jobs one at a time, and the weekly upstream check."""
from __future__ import annotations

import json
import logging
from pathlib import Path
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from . import comfy, db, visuals, fetch, ollama, policies, providers, recovery, selfupdate, watch
from .config import Settings, in_window

log = logging.getLogger("modellocker.worker")


# Jobs that move files around the LAN run in their own lane, so they never wait behind a long download.
PUSH_KINDS = ("ollama-push",)


def claim_next(conn, push_lane: bool | None = None) -> Any:
    """Oldest queued job. push_lane=True: only push jobs; False: everything else; None: any."""
    where = "" if push_lane is None else (" AND kind IN (%s)" if push_lane else " AND kind NOT IN (%s)") %         ",".join("?" * len(PUSH_KINDS))
    args = () if push_lane is None else PUSH_KINDS
    # never two downloads of the same model at once (parallel workers): they would race to commit the same revision
    where += (" AND NOT (kind='download' AND model_id IN (SELECT model_id FROM jobs WHERE status='running' "
              "AND kind='download' AND model_id IS NOT NULL))")
    with db.tx(conn):            # check and claim in one step, so two workers can't both start the same model
        row = conn.execute(f"SELECT * FROM jobs WHERE status='queued'{where} ORDER BY id LIMIT 1", args).fetchone()
        if row is None:
            return None
        cur = conn.execute("UPDATE jobs SET status='running', updated_at=? WHERE id=? AND status='queued'",
                           (db.now(), row["id"]))
        if cur.rowcount != 1:
            return None
    return conn.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()


def stop_check(conn, job_id: int) -> Callable[[], str | None]:
    def check() -> str | None:
        row = conn.execute("SELECT control FROM jobs WHERE id=?", (job_id,)).fetchone()
        return (row["control"] or None) if row else "cancel"
    return check


def run_job(settings: Settings, conn, job, api: Any, download: Callable, http: Any) -> None:
    model = conn.execute("SELECT * FROM models WHERE id=?", (job["model_id"],)).fetchone() if job["model_id"] else None
    stop = stop_check(conn, job["id"])
    try:
        if job["kind"] == "download":
            conn.execute("UPDATE models SET status='downloading' WHERE id=? AND status IN ('approved','discovered')",
                         (model["id"],))
            model = conn.execute("SELECT * FROM models WHERE id=?", (model["id"],)).fetchone()
            if model["source"] == "hf":
                msg = fetch.run_hf(settings, conn, job, model, api, download, stop)
            elif model["source"] == "civitai":
                msg = fetch.run_civitai(settings, conn, job, model, http, stop)
            elif model["source"] in providers.DOWNLOADERS:
                msg = providers.DOWNLOADERS[model["source"]](settings, conn, job, model, http, stop)
            else:
                raise fetch.FetchError(f"{model['source']} models have no upstream to download from")
        elif job["kind"] == "verify":
            msg = fetch.verify_revision(settings, conn, job["revision_id"])
        elif job["kind"] in ("move", "backup", "restore"):
            from . import storage
            if job["kind"] == "move":
                msg = storage.move_revision(settings, conn, job["revision_id"], json.loads(job["params"] or "{}").get("location", ""))
            elif job["kind"] == "backup":
                msg = storage.backup_revision(settings, conn, job["revision_id"])
            else:
                msg = storage.restore_revision(settings, conn, job["revision_id"])
        elif job["kind"] == "import":
            from . import importer
            msg = importer.run_import(settings, conn, job, http)
        elif job["kind"] == "ollama-push":
            msg = run_ollama_push(settings, conn, job, http)
        elif job["kind"] in ("release", "quarantine"):
            from . import quarantine
            msg = quarantine.set_quarantine(settings, conn, job["revision_id"], job["kind"] == "release", job["id"])
        else:
            raise fetch.FetchError(f"unknown job kind {job['kind']}")
        conn.execute("UPDATE jobs SET status='done', message=?, control='', updated_at=? WHERE id=?", (msg, db.now(), job["id"]))
        params = json.loads(job["params"] or "{}")
        if job["kind"] == "download" and params.get("auto"):
            # only a revision this job archived (every file verified) counts as an update
            new = conn.execute("SELECT revision, status, quarantined FROM revisions WHERE model_id=? AND id>? "
                               "ORDER BY id DESC LIMIT 1", (job["model_id"], params.get("after_revision", 0))).fetchone()
            key = conn.execute("SELECT key FROM models WHERE id=?", (job["model_id"],)).fetchone()["key"]
            if new and new["status"] == "present" and not new["quarantined"]:
                db.event(conn, "auto-updated", f"{key} to {new['revision'][:12]}", job["model_id"])
            elif new:
                db.event(conn, "auto-update-skipped", f"{key}: the new revision {new['revision'][:12]} went to "
                         f"quarantine (its only weights are pickle files); open the model to review and release it", job["model_id"])
            else:
                db.event(conn, "auto-update-skipped", f"{key}: nothing new to download ({msg})", job["model_id"])
        if job["kind"] in ("download", "import") and settings.s3_auto and settings.s3_url:
            queue_backups(conn)
        if job["kind"] in ("download", "import", "restore"):
            policies.evaluate(conn, settings)
    except fetch.Stopped as exc:
        if exc.action == "cancel":
            staging = fetch.owned_staging(settings, conn.execute("SELECT staging FROM jobs WHERE id=?",
                                                                 (job["id"],)).fetchone()["staging"])
            if staging is not None:
                fetch.remove_tree(staging)
        status = "paused" if exc.action == "pause" else "cancelled"
        conn.execute("UPDATE jobs SET status=?, control='', message=?, updated_at=? WHERE id=?",
                     (status, "paused: Resume continues from the last finished file" if status == "paused"
                      else "cancelled; partial files removed", db.now(), job["id"]))
        if model is not None:
            conn.execute("UPDATE models SET status=CASE WHEN EXISTS (SELECT 1 FROM revisions WHERE model_id=? AND "
                         "status!='deleted') THEN 'active' ELSE 'approved' END WHERE id=? AND status='downloading'",
                         (model["id"], model["id"]))
    except Exception as exc:  # keep staging so a retry resumes
        log.exception("job %s failed", job["id"])
        if job["kind"] == "download" and json.loads(job["params"] or "{}").get("auto") and model is not None:
            db.event(conn, "auto-update-failed", f"{model['key']}: {exc.__class__.__name__}: {exc}"[:400]
                     + ". It's tried again at the next check (3 tries per revision).", model["id"])
        conn.execute("UPDATE jobs SET status='failed', message=?, updated_at=? WHERE id=?",
                     (f"{exc.__class__.__name__}: {exc}"[:2000], db.now(), job["id"]))
        if model is not None:
            conn.execute("UPDATE models SET status='approved' WHERE id=? AND status='downloading' "
                         "AND NOT EXISTS (SELECT 1 FROM revisions WHERE model_id=? AND status!='deleted')",
                         (model["id"], model["id"]))
            conn.execute("UPDATE models SET status='active' WHERE id=? AND status='downloading'", (model["id"],))
    db.write_manifest(conn, settings.root)


def run_ollama_push(settings: Settings, conn, job, http: Any) -> str:
    p = json.loads(job["params"] or "{}")
    url = settings.ollama_targets.get(p.get("target", ""))
    if not url:
        raise fetch.FetchError(f"Ollama target {p.get('target')!r} is not configured (MODELLOCKER_OLLAMA)")
    rev = conn.execute("SELECT * FROM revisions WHERE id=? AND status='present'", (job["revision_id"],)).fetchone()
    if rev is None:
        raise fetch.FetchError("revision is not present")
    base = settings.rev_dir(rev)
    files = []
    for rel in p.get("files", []):
        f = conn.execute("SELECT * FROM files WHERE revision_id=? AND relpath=?", (rev["id"], rel)).fetchone()
        if f is None:
            raise fetch.FetchError(f"{rel} is not part of this revision")
        files.append((rel.rsplit("/", 1)[-1], base / rel, f["sha256"]))
    last = [-1]

    def progress(text: str) -> None:
        pct = text.rsplit(" ", 1)[-1]
        if pct != last[0] and (not pct.endswith("%") or int(pct[:-1]) % 5 == 0):
            last[0] = pct
            conn.execute("UPDATE jobs SET message=?, updated_at=? WHERE id=?", (text, db.now(), job["id"]))
    msg = ollama.push(http, url, p["name"], files, progress)
    try:   # remember what this Ollama chose (renderer, parser, stop tokens) so registry pulls can match it
        from . import registry
        client = ollama._Client(http)
        client.request("GET", f"{url}/api/version", timeout=10)
        main = files[0]
        arch = registry.learn(conn, client, url, p["name"], main[1], main[2])
        if arch:
            msg += f"; learned the {arch} recipe"
    except Exception:
        log.exception("could not learn the Ollama recipe")
    db.event(conn, "ollama", f"{p['name']} -> {p['target']}", rev["model_id"])
    return msg


def queue_backups(conn) -> int:
    """Off-site copies for every present revision that has none and no backup job waiting (MODELLOCKER_S3_AUTO)."""
    rows = conn.execute("SELECT r.id, r.model_id FROM revisions r WHERE r.status='present' AND NOT EXISTS "
                        "(SELECT 1 FROM backups b WHERE b.revision_id=r.id) AND NOT EXISTS (SELECT 1 FROM jobs j WHERE "
                        "j.kind='backup' AND j.revision_id=r.id AND j.status IN ('queued','running','failed'))").fetchall()
    for r in rows:
        conn.execute("INSERT INTO jobs(kind, model_id, revision_id, created_at, updated_at) VALUES ('backup',?,?,?,?)",
                     (r["model_id"], r["id"], db.now(), db.now()))
    return len(rows)


MAX_PARALLEL = 4


def parallel(conn, settings: Settings) -> int:
    """How many download jobs run at once: set on the Activity page, else MODELLOCKER_PARALLEL_DOWNLOADS."""
    raw = db.kv_get(conn, "parallel_downloads")
    n = int(raw) if raw and raw.isdigit() else settings.parallel_downloads
    return max(1, min(MAX_PARALLEL, n))


def sweep_staging(settings: Settings, conn) -> int:
    """Remove staging folders no job can resume: the job finished, was cancelled, or is gone. A failed or paused
    job keeps its folder, so Try again continues from the files it already has. -> folders removed."""
    import re
    removed = 0
    for root in settings.all_locations().values():
        base = Path(root) / "staging"
        if not base.is_dir():
            continue
        for d in base.iterdir():
            m = re.match(r"job(\d+)-", d.name)
            if not d.is_dir() or not m:
                continue
            job = conn.execute("SELECT status FROM jobs WHERE id=?", (int(m.group(1)),)).fetchone()
            if job is None or job["status"] in ("done", "cancelled"):
                fetch.remove_tree(d)
                removed += 1
    return removed


def requeue_interrupted(conn) -> int:
    """Jobs left 'running' by a restart go back to the queue (call once, before any worker starts)."""
    return conn.execute("UPDATE jobs SET status='queued', control='', updated_at=? WHERE status='running'",
                        (db.now(),)).rowcount


def queue_fixity(conn, days: int, now: datetime | None = None) -> int | None:
    """Queue a re-hash of the revision checked longest ago, if it is older than `days`. One at a time, so the
    whole archive is re-read gradually and downloads are never held up for long. -> job id or None."""
    if days <= 0:
        return None
    if conn.execute("SELECT 1 FROM jobs WHERE kind='verify' AND status IN ('queued','running')").fetchone():
        return None
    cutoff = ((now or datetime.now(timezone.utc)) - timedelta(days=days)).replace(microsecond=0).isoformat()
    rev = conn.execute("SELECT id, model_id FROM revisions WHERE status='present' AND "
                       "COALESCE(last_verified, downloaded_at, '') < ? ORDER BY COALESCE(last_verified, downloaded_at, '') "
                       "LIMIT 1", (cutoff,)).fetchone()
    if rev is None:
        return None
    return conn.execute("INSERT INTO jobs(kind, model_id, revision_id, requested_revision, params, created_at, updated_at) "
                        "VALUES ('verify',?,?,'','{\"scheduled\": true}',?,?)",
                        (rev["model_id"], rev["id"], db.now(), db.now())).lastrowid


def watch_due(conn, hours: int) -> bool:
    last = db.kv_get(conn, "last_watch")
    if not last:
        return True
    return datetime.now(timezone.utc) - datetime.fromisoformat(last) >= timedelta(hours=hours)


class Worker(threading.Thread):
    def __init__(self, settings: Settings, api_factory: Callable, download: Callable, http_factory: Callable,
                 notify: Callable[[str], None] | None = None, push_lane: bool = False, index: int = 0):
        super().__init__(daemon=True, name="modellocker-push" if push_lane else f"modellocker-worker-{index}")
        self.push_lane = push_lane
        self.index = index
        self.settings = settings
        self.api_factory = api_factory
        self.download = download
        self.http_factory = http_factory
        self.notify = notify
        self.stop_event = threading.Event()
        self.watch_now = threading.Event()

    def run(self) -> None:
        conn = db.connect(self.settings.db_path)
        api = None if self.push_lane else self.api_factory()
        http = self.http_factory()
        last_view = 0.0
        while not self.stop_event.is_set():
            try:
                active = self.push_lane or self.index < parallel(conn, self.settings)
                job = claim_next(conn, self.push_lane) if active else None
                if job is not None:
                    run_job(self.settings, conn, job, api, self.download, http)
                    continue
                if self.push_lane or self.index != 0:
                    pass
                elif watch.run_requested(self.settings, conn, api, http):
                    db.write_manifest(conn, self.settings.root)            # one model, right after Don't update
                elif self.watch_now.is_set() or watch_due(conn, self.settings.watch_interval_hours):
                    self.watch_now.clear()
                    report = watch.run_all(self.settings, conn, api, http)
                    db.write_manifest(conn, self.settings.root)
                    policies.evaluate(conn, self.settings)
                    text = watch.notify_text(report["summary"])
                    if text and self.notify:
                        self.notify(text)
                elif not in_window(self.settings.maintenance_hours, datetime.now().hour):
                    pass                     # heavy background work waits for the maintenance window
                elif recovery.snapshot_due(conn, self.settings):
                    db.kv_set(conn, "last_registry_snapshot", db.now())   # once a day even if it fails
                    try:
                        recovery.snapshot(self.settings, conn)
                    except Exception as exc:  # noqa: BLE001 - shown on Activity, tried again tomorrow
                        log.exception("registry snapshot failed")
                        db.event(conn, "snapshot-failed", f"registry snapshot failed: {exc}")
                elif policies.prune_due(conn, self.settings):
                    policies.prune_plan(conn, self.settings)
                elif queue_fixity(conn, self.settings.verify_days):
                    continue
                elif time.monotonic() - last_view > 30:
                    last_view = time.monotonic()
                    try:
                        comfy.refresh_view(self.settings, conn)
                    except Exception:  # noqa: BLE001 - a view is a convenience; log and keep going
                        log.exception("ComfyUI view refresh failed")
                elif self.settings.update_check and http is not None and selfupdate.due(conn):
                    selfupdate.check(conn, http)
                elif self.settings.fetch_pictures and http is not None:
                    visuals.run_one(self.settings, conn, http)   # one logo per pass
            except Exception:
                log.exception("worker loop error")
                time.sleep(30)
            self.stop_event.wait(3)
