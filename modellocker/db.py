"""SQLite registry. Lives on the Docker VM's local disk (SQLite over NFS corrupts)."""
from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS models (
  id INTEGER PRIMARY KEY,
  key TEXT NOT NULL UNIQUE,            -- hf:org/name  or  civitai:<modelId>
  source TEXT NOT NULL,                -- hf | civitai
  repo_id TEXT NOT NULL,               -- org/name, or civitai model id
  name TEXT NOT NULL,
  category TEXT NOT NULL,
  publisher TEXT DEFAULT '',
  base_model TEXT DEFAULT '',
  variant TEXT DEFAULT '',
  modality TEXT DEFAULT '',
  license TEXT DEFAULT '',
  params TEXT DEFAULT '',
  active_params TEXT DEFAULT '',
  context_len TEXT DEFAULT '',
  quant TEXT DEFAULT '',
  est_memory TEXT DEFAULT '',
  engines TEXT DEFAULT '',
  limitations TEXT DEFAULT '',
  priority TEXT DEFAULT 'normal',      -- low | normal | high | critical
  status TEXT DEFAULT 'approved',
  retention_reason TEXT DEFAULT '',
  notes TEXT DEFAULT '',
  include_patterns TEXT DEFAULT '',    -- comma separated globs; empty = whole repo
  civitai_version TEXT DEFAULT '',
  track INTEGER DEFAULT 1,
  upstream_state TEXT DEFAULT 'unknown',  -- ok | update-available | removed | gated | disabled | check-failed
  upstream_sha TEXT DEFAULT '',
  upstream_license TEXT DEFAULT '',
  last_checked TEXT DEFAULT '',
  last_used TEXT DEFAULT '',
  eval_mode TEXT DEFAULT '',           -- '' = library default | published | local | off
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS revisions (
  id INTEGER PRIMARY KEY,
  model_id INTEGER NOT NULL REFERENCES models(id),
  revision TEXT NOT NULL,              -- commit sha, or v<versionId> for civitai
  path TEXT NOT NULL,                  -- relative to library root
  size INTEGER NOT NULL DEFAULT 0,
  license TEXT DEFAULT '',
  quarantined INTEGER DEFAULT 0,
  pinned INTEGER DEFAULT 0,
  status TEXT DEFAULT 'present',       -- present | deleted | corrupt
  downloaded_at TEXT NOT NULL,
  last_verified TEXT DEFAULT '',
  UNIQUE(model_id, revision)
);
CREATE TABLE IF NOT EXISTS files (
  id INTEGER PRIMARY KEY,
  revision_id INTEGER NOT NULL REFERENCES revisions(id),
  relpath TEXT NOT NULL,
  size INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  upstream_check TEXT DEFAULT ''       -- lfs-sha256 | git-blob | civitai-sha256 | none
);
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,                  -- download | verify
  model_id INTEGER REFERENCES models(id),
  revision_id INTEGER,
  requested_revision TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'queued',  -- queued | running | done | failed
  total INTEGER DEFAULT 0,
  message TEXT DEFAULT '',
  staging TEXT DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS aliases (
  name TEXT NOT NULL,
  profile TEXT NOT NULL DEFAULT 'default',
  revision_id INTEGER NOT NULL REFERENCES revisions(id),
  updated_at TEXT NOT NULL,
  PRIMARY KEY (name, profile)
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY,
  at TEXT NOT NULL,
  model_id INTEGER,
  kind TEXT NOT NULL,
  detail TEXT DEFAULT '',
  seen INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS benchmarks (   -- published scores, keyed by model key so they can be imported first
  id INTEGER PRIMARY KEY,
  model_key TEXT NOT NULL,
  name TEXT NOT NULL,
  value TEXT NOT NULL,
  source TEXT DEFAULT '',
  url TEXT DEFAULT '',
  self_reported INTEGER DEFAULT 0,
  basis TEXT DEFAULT '',              -- '' = this exact model; else e.g. 'base: Qwen3.8-27B'
  imported_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS benchmarks_key ON benchmarks(model_key);
CREATE INDEX IF NOT EXISTS jobs_model ON jobs(model_id, kind, status);
CREATE TABLE IF NOT EXISTS ollama_recipes (  -- what Ollama's create decides per GGUF architecture (registry pulls)
  architecture TEXT PRIMARY KEY,
  renderer TEXT DEFAULT '',
  parser TEXT DEFAULT '',
  template TEXT DEFAULT '',
  params TEXT DEFAULT '{}',
  source TEXT DEFAULT '',
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS registry_blobs (digest TEXT PRIMARY KEY, data BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS api_keys (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  prefix TEXT NOT NULL,
  hash TEXT NOT NULL UNIQUE,           -- sha256 of the key; the key itself is shown once
  scopes TEXT NOT NULL,
  created_at TEXT NOT NULL,
  last_used TEXT,
  revoked_at TEXT
);
CREATE TABLE IF NOT EXISTS saved_views (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  query TEXT NOT NULL,                 -- the library page's query string
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS collections (
  id INTEGER PRIMARY KEY,
  slug TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  notes TEXT DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS collection_models (
  collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
  model_id INTEGER NOT NULL REFERENCES models(id) ON DELETE CASCADE,
  added_at TEXT NOT NULL,
  PRIMARY KEY (collection_id, model_id)
);
CREATE TABLE IF NOT EXISTS alias_policies (
  name TEXT NOT NULL,
  profile TEXT NOT NULL DEFAULT 'default',
  mode TEXT NOT NULL DEFAULT 'manual',     -- manual | notify | auto
  follow TEXT NOT NULL DEFAULT 'model',    -- model | category
  metric TEXT DEFAULT '',
  category TEXT DEFAULT '',
  min_gain REAL DEFAULT 0,
  fit TEXT DEFAULT 'gpu',                  -- gpu | offload | any
  soak_hours REAL DEFAULT 24,
  previous_revision_id INTEGER,
  last_decision TEXT DEFAULT '',
  last_checked TEXT,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (name, profile)
);
CREATE TABLE IF NOT EXISTS prune_plan (
  revision_id INTEGER PRIMARY KEY REFERENCES revisions(id),
  planned_at TEXT NOT NULL,
  delete_after TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS backups (       -- off-site copies (S3) of a revision
  revision_id INTEGER NOT NULL,
  target TEXT NOT NULL,                -- s3://bucket/prefix/<revision path>
  bytes INTEGER DEFAULT 0,
  at TEXT NOT NULL,
  PRIMARY KEY (revision_id, target)
);
CREATE TABLE IF NOT EXISTS source_keys (  -- tokens for model sources, set from the UI, API or CLI; never shown again
  name TEXT PRIMARY KEY,               -- huggingface | civitai
  value TEXT NOT NULL,
  set_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS machines (     -- computers that run the models; each one decides the fit marks for it
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,           -- also the alias profile for this machine
  vram_gb REAL NOT NULL DEFAULT 0,
  ram_gb REAL NOT NULL DEFAULT 0,
  gpu TEXT DEFAULT '',
  unified INTEGER DEFAULT 0,           -- GPU shares system memory (Apple silicon)
  is_default INTEGER DEFAULT 0,
  source TEXT DEFAULT 'manual',        -- manual | reported | settings
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS api_log (
  id INTEGER PRIMARY KEY,
  at TEXT NOT NULL,
  key_id INTEGER,
  tool TEXT NOT NULL,
  args TEXT DEFAULT '',
  ok INTEGER,
  detail TEXT DEFAULT ''
);
"""


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connect(path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=30, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    migrate(conn)
    return conn


# Columns added after the first release: (table, column, definition). CREATE TABLE IF NOT EXISTS won't add them.
ADDED_COLUMNS = [("models", "eval_mode", "TEXT DEFAULT ''"),
                 ("jobs", "params", "TEXT DEFAULT ''"),          # JSON for jobs that need more than a revision
                 ("jobs", "control", "TEXT DEFAULT ''"),         # '' | pause | cancel, set by the UI for a running job
                 ("jobs", "done_bytes", "INTEGER DEFAULT 0"),
                 ("revisions", "location", "TEXT DEFAULT ''"),     # '' = the main archive root
                 ("models", "location", "TEXT DEFAULT ''"),
                 ("machines", "gpus", "TEXT DEFAULT ''"),        # JSON [{name, vram_gb, bw}]; '' = one card of vram_gb
                 ("machines", "ram_kind", "TEXT DEFAULT ''"),    # '' | ddr4 | ddr5 | ddr5-4 | server (fit.RAM_KINDS)
                 ("machines", "ram_bw", "REAL DEFAULT 0"),       # GB/s measured or reported; 0 = from ram_kind
                 ("machines", "local", "INTEGER DEFAULT 0"),     # ModelLocker runs on this computer too
                 ("machines", "runner_url", "TEXT DEFAULT ''"),  # its OpenAI-compatible server (llama-swap, Ollama...)
                 ("models", "auto_update", "INTEGER DEFAULT 0"),  # download new upstream revisions without asking
                 ("models", "pinned_sha256", "TEXT DEFAULT ''")]  # URL sources: the SHA-256 every download must match


def migrate(conn: sqlite3.Connection) -> None:
    for table, col, ddl in ADDED_COLUMNS:
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if col not in have:
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
            except sqlite3.OperationalError as exc:  # another process (the app, a CLI command) added it first
                if "duplicate column" not in str(exc):
                    raise
    # Before 0.3.0 the agent log kept tool arguments as given, tokens included: hide them in old rows.
    if kv_get(conn, "api-log-redacted") != "1":
        for row in conn.execute("SELECT id, args FROM api_log").fetchall():
            try:
                clean = json.dumps(redact(json.loads(row["args"] or "{}")))[:2000]
            except ValueError:
                clean = "{}"
            if clean != row["args"]:
                conn.execute("UPDATE api_log SET args=? WHERE id=?", (clean, row["id"]))
        kv_set(conn, "api-log-redacted", "1")


SECRET_KEY = re.compile(r"token|secret|password|passwd|api_?key|access_?key|notify_url|webhook|authorization", re.I)
HIDDEN = "(hidden)"


def redact(value: Any, key: str = "") -> Any:
    """A copy with anything that looks like a credential replaced, for logs that people and agents can read."""
    if isinstance(value, dict):
        return {k: redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, key) for v in value]
    if key and SECRET_KEY.search(key) and value not in (None, ""):
        return HIDDEN
    if isinstance(value, str):
        return redact_text(value)
    return value


def redact_text(text: str) -> str:
    # A sha256 is also 64 hex characters, so only hide long hex next to the word token/key.
    text = re.sub(r"\b(hf_[A-Za-z0-9]{20,}|ak_[A-Za-z0-9_-]{16,})", HIDDEN, text or "")
    return re.sub(r"(?i)((?:token|key|secret)[\"':= ]+)[A-Za-z0-9_-]{24,}", r"\1" + HIDDEN, text)


def revision_manifest(conn: sqlite3.Connection, rev_id: int) -> dict:
    """The modellocker-manifest.json a revision folder carries, rebuilt from the registry (what `rebuild` reads)."""
    r = conn.execute("SELECT r.*, m.key, m.source, m.repo_id FROM revisions r JOIN models m ON m.id=r.model_id "
                     "WHERE r.id=?", (rev_id,)).fetchone()
    return {"model": r["key"], "source": r["source"], "repo_id": r["repo_id"], "revision": r["revision"],
            "license": r["license"] or "", "quarantined": bool(r["quarantined"]), "downloaded_at": r["downloaded_at"],
            "files": [{"relpath": f["relpath"], "size": f["size"], "sha256": f["sha256"], "upstream_check": f["upstream_check"]}
                      for f in conn.execute("SELECT * FROM files WHERE revision_id=? ORDER BY relpath", (rev_id,))]}


def queue_download(conn: sqlite3.Connection, model_id: int, revision: str = "", params: dict | None = None) -> int:
    """Queue a model's download once. A download already waiting or running is reused; a failed one for the same
    revision is queued again, so it keeps its staging folder and continues from the files it finished."""
    with tx(conn):
        busy = conn.execute("SELECT id FROM jobs WHERE model_id=? AND kind='download' AND status IN "
                            "('queued','running','paused') ORDER BY id LIMIT 1", (model_id,)).fetchone()
        if busy:
            return busy["id"]
        failed = conn.execute("SELECT id FROM jobs WHERE model_id=? AND kind='download' AND status='failed' "
                              "AND requested_revision=? ORDER BY id DESC LIMIT 1", (model_id, revision)).fetchone()
        if failed:
            conn.execute("UPDATE jobs SET status='queued', message='', control='', params=?, updated_at=? WHERE id=?",
                         (json.dumps(params) if params else "", now(), failed["id"]))
            return failed["id"]
        return conn.execute("INSERT INTO jobs(kind, model_id, requested_revision, params, created_at, updated_at) "
                            "VALUES ('download',?,?,?,?,?)",
                            (model_id, revision, json.dumps(params) if params else "", now(), now())).lastrowid


@contextlib.contextmanager
def tx(conn: sqlite3.Connection):
    """One write transaction on an autocommit connection. Nested use joins the outer transaction."""
    if conn.in_transaction:
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def model_status_from_revisions(conn: sqlite3.Connection, model_id: int, current: str) -> str:
    """The model-wide status that follows from its revisions: quarantined only while every present revision is."""
    safe = conn.execute("SELECT 1 FROM revisions WHERE model_id=? AND status='present' AND NOT quarantined",
                        (model_id,)).fetchone()
    held = conn.execute("SELECT 1 FROM revisions WHERE model_id=? AND status='present' AND quarantined",
                        (model_id,)).fetchone()
    if safe:
        return "active" if current in ("discovered", "approved", "downloading", "quarantined") else current
    if held:
        return "quarantined"
    return "approved" if current == "quarantined" else current


def event(conn: sqlite3.Connection, kind: str, detail: str, model_id: int | None = None) -> None:
    conn.execute("INSERT INTO events(at, model_id, kind, detail) VALUES (?,?,?,?)", (now(), model_id, kind, detail))


def kv_get(conn: sqlite3.Connection, k: str) -> str | None:
    row = conn.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return row["v"] if row else None


def kv_set(conn: sqlite3.Connection, k: str, v: str) -> None:
    conn.execute("INSERT INTO kv(k, v) VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))


def export_model(conn: sqlite3.Connection, m: sqlite3.Row) -> dict:
    """One model as it appears in the export (and /api/models): its row, revisions with files, and scores."""
    md = dict(m)
    md["revisions"] = []
    for r in conn.execute("SELECT * FROM revisions WHERE model_id=? ORDER BY downloaded_at", (m["id"],)):
        rd = dict(r)
        rd["files"] = [dict(f) for f in conn.execute(
            "SELECT relpath, size, sha256, upstream_check FROM files WHERE revision_id=? ORDER BY relpath", (r["id"],))]
        md["revisions"].append(rd)
    md["benchmarks"] = [dict(b) for b in conn.execute(
        "SELECT name, value, source, url, self_reported, basis FROM benchmarks WHERE model_key=? ORDER BY id",
        (m["key"],))]
    return md


def export(conn: sqlite3.Connection) -> dict:
    """Everything in the registry as plain JSON (the portable manifest)."""
    out = {"exported_at": now(), "models": []}
    for m in conn.execute("SELECT * FROM models ORDER BY category, name"):
        out["models"].append(export_model(conn, m))
    out["collections"] = [{"slug": c["slug"], "name": c["name"], "notes": c["notes"], "models": [r[0] for r in conn.execute(
        "SELECT m.key FROM collection_models cm JOIN models m ON m.id=cm.model_id WHERE cm.collection_id=? ORDER BY m.key",
        (c["id"],))]} for c in conn.execute("SELECT * FROM collections ORDER BY name")]
    out["alias_policies"] = [{k: p[k] for k in ("name", "profile", "mode", "follow", "metric", "category", "min_gain", "fit",
                                                 "soak_hours")} for p in conn.execute("SELECT * FROM alias_policies ORDER BY name")]
    out["machines"] = [{k: r[k] for k in ("name", "vram_gb", "ram_gb", "gpu", "unified", "is_default", "source",
                                                       "gpus", "ram_kind", "ram_bw")}
                       for r in conn.execute("SELECT * FROM machines ORDER BY name")]
    out["aliases"] = [dict(a) for a in conn.execute(
        "SELECT a.name, a.profile, m.key AS model, r.revision FROM aliases a "
        "JOIN revisions r ON r.id=a.revision_id JOIN models m ON m.id=r.model_id ORDER BY a.name, a.profile")]
    return out


def write_manifest(conn: sqlite3.Connection, root: Path) -> Path:
    """Write the JSON manifest to the share, atomically, so the library is readable without the app."""
    dest = root / "manifests" / "library.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".library.{os.getpid()}.{threading.get_ident()}.tmp")   # two workers may write at once
    tmp.write_text(json.dumps(export(conn), indent=2), encoding="utf-8")
    tmp.replace(dest)
    return dest
