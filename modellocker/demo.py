"""Fill an EMPTY registry with realistic demo data, for screenshots and for trying the UI.

    docker compose run --rm modellocker demo

Nothing is downloaded: every model of the starter list gets one revision whose files are sparse placeholders
of the real size (they take no disk space and are not valid weights). Use a throwaway data folder.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import benchmarks, collections as coll, db, seed_import
from .config import Settings

SEED_DIRS = (Path("/app/seed"), Path(__file__).resolve().parent.parent / "seed", Path("seed"))
# One model held in quarantine, so its page shows the note and Release from quarantine: a real repository whose
# only weights are pickle files, at its real commit, sizes and published SHA-256. Like every demo file these are
# sparse placeholders (zero bytes, not pickles), so nothing here can run code.
QUARANTINED = {
    "repo": "Bingsu/adetailer", "revision": "53cc19de382014514d9d4038601d261a7faa9b7b", "license": "apache-2.0",
    "category": "computer-vision", "why": "YOLO face, hand and person detectors",
    "files": {"face_yolov8n.pt": (6_230_011, "70b640f8f60b1cf0dcc72f30caf3da9495eb2fb6509da48c53374ad6806e6a9c"),
              "hand_yolov8n.pt": (6_237_883, "3991202eb69e9ddcb3b9ba80cdeb41e734ffaf844403d6c9f47d515cd88c6f29"),
              "person_yolov8n-seg.pt": (6_777_003, "38fc8aaae97cb6e70be4ec44770005b26ed473471362afcda62a0037d7ccf432")},
}


def _seed(name: str) -> Path | None:
    for d in SEED_DIRS:
        if (d / name).is_file():
            return d / name
    return None


def _ago(days: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")


def _fake_sha(*parts: str) -> str:
    return hashlib.sha256("/".join(parts).encode()).hexdigest()


def _placeholder(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.truncate(size)          # sparse: no blocks allocated


def run(settings: Settings, verified: Path | None = None) -> str:
    settings.ensure_dirs()
    conn = db.connect(settings.db_path)
    if conn.execute("SELECT COUNT(*) FROM models").fetchone()[0]:
        raise SystemExit("demo data only goes into an empty registry: point MODELLOCKER_DB at a new file")
    verified = verified or _seed("starter-list.verified.json")
    if verified is None:
        raise SystemExit("no seed list found (seed/starter-list.verified.json)")
    entries = json.loads(verified.read_text(encoding="utf-8"))
    seed_import.apply(conn, settings.root, seed_import.plan(conn, entries))
    conn.execute("DELETE FROM jobs")
    if (d := _seed("descriptions.json")):
        seed_import.apply_descriptions(conn, settings.root, json.loads(d.read_text(encoding="utf-8")))
    if (b := _seed("benchmarks.json")):
        benchmarks.apply(conn, settings.root, json.loads(b.read_text(encoding="utf-8")))

    rev_of: dict[str, int] = {}
    for i, e in enumerate(entries):
        source, repo_id, key, rev = seed_import.split_source(e)
        m = conn.execute("SELECT * FROM models WHERE key=?", (key,)).fetchone()
        if m is None:
            continue
        weights = e.get("weight_files") or [f"{m['name']}.safetensors"]
        total = int(e.get("size") or 1_000_000_000)
        main_share = total * 0.9 if len(weights) > 1 else total
        path = f"models/{m['category']}/{repo_id.replace('/', '__')}/{rev}"
        days = 3 + (i * 37) % 90
        rid = conn.execute(
            "INSERT INTO revisions(model_id, revision, path, size, license, downloaded_at, last_verified) VALUES (?,?,?,?,?,?,?)",
            (m["id"], rev, path, total, e.get("license") or "", _ago(days), _ago(days % 6))).lastrowid
        for j, w in enumerate(weights):
            size = int(main_share if j == 0 else (total - main_share) / (len(weights) - 1))
            _placeholder(settings.root / path / w, size)
            conn.execute("INSERT INTO files(revision_id, relpath, size, sha256, upstream_check) VALUES (?,?,?,?,?)",
                         (rid, w, size, _fake_sha(key, w), "hf-lfs-sha256" if source == "hf" else "civitai-sha256"))
        (settings.root / path / "README.md").write_text(f"# {m['name']}\n\nDemo placeholder.\n", encoding="utf-8")
        conn.execute("UPDATE models SET status='active', upstream_state='ok', upstream_sha=?, last_checked=? WHERE id=?",
                     (rev, _ago(0.2), m["id"]))
        rev_of[repo_id] = rid

    _quarantined(conn, settings.root)

    def pick(*needles: str) -> int | None:
        for repo, rid in rev_of.items():
            if all(n.lower() in repo.lower() for n in needles):
                return rid
        return None

    def model_id(rid: int | None) -> int | None:
        return conn.execute("SELECT model_id FROM revisions WHERE id=?", (rid,)).fetchone()[0] if rid else None

    # an update waiting for review, and a model that went gated upstream (its copy is kept)
    if (r := pick("gemma-4-12b")):
        conn.execute("UPDATE models SET upstream_state='update-available', upstream_sha=? WHERE id=?",
                     ("7c1e9a04b2d85f36e0a9c4b1d7f2e8a3c5b60d19", model_id(r)))
        db.event(conn, "new-revision", "hf:unsloth/gemma-4-12b-it-GGUF: new upstream 7c1e9a04b2d8", model_id(r))
        # the review page compares with Hugging Face, which doesn't have this made-up commit: keep a canned answer
        from . import review
        local = conn.execute("SELECT * FROM revisions WHERE id=?", (r,)).fetchone()
        main = conn.execute("SELECT relpath, size FROM files WHERE revision_id=? ORDER BY size DESC LIMIT 1", (r,)).fetchone()
        rows = [review._row(main["relpath"], "changed", main["size"], main["size"] + 41_943_040),
                review._row("chat_template.jinja", "added", None, 7_412),
                review._row("README.md", "changed", 4_096, 5_210)]
        canned = review._summarise(rows, local, "7c1e9a04b2d85f36e0a9c4b1d7f2e8a3c5b60d19", [],
                                   "https://huggingface.co/unsloth/gemma-4-12b-it-GGUF")
        db.kv_set(conn, f"demo-review:{model_id(r)}", json.dumps(canned))
    # models that download new versions by themselves: one just did, after its files verified
    for needles in (("Qwen3.5-9B",), ("Embedding",), ("whisper",)):
        if (r := pick(*needles)):
            conn.execute("UPDATE models SET auto_update=1 WHERE id=?", (model_id(r),))
    if (r := pick("Embedding")):
        repo = conn.execute("SELECT repo_id FROM models WHERE id=?", (model_id(r),)).fetchone()[0]
        rev = conn.execute("SELECT revision FROM revisions WHERE id=?", (r,)).fetchone()[0]
        db.event(conn, "auto-update-queued", f"{repo}: 3f1b2a9c4d5e -> {rev[:12]}, 0.3 GB to download", model_id(r))
        db.event(conn, "auto-updated", f"{repo} to {rev[:12]}", model_id(r))
    # a model kept exactly as it is
    if (r := pick("UltraSharp")):
        conn.execute("UPDATE models SET track=0, upstream_state='ok' WHERE id=?", (model_id(r),))
    # a desktop (the default), a two-GPU workstation and a laptop: fit marks, speeds and aliases are per machine
    from . import machines
    machines.ensure(conn, settings)
    first = machines.default(conn)
    if first is not None and first["source"] == "settings" and not first["gpus"]:
        machines.save(conn, first["name"], 0, first["ram_gb"], source="settings", ram_kind="ddr5",
                      gpus=[{"name": "RTX 4070 Ti SUPER", "vram_gb": first["vram_gb"] or 16}])
    machines.save(conn, "workstation", 0, 128, source="reported", ram_kind="ddr4",
                  gpus=[{"name": "RTX 3090", "vram_gb": 24}, {"name": "RTX 3090", "vram_gb": 24}])
    machines.save(conn, "laptop", 0, 24.0, source="reported", unified=True,
                  gpus=[{"name": "Apple M3 Pro", "vram_gb": 18.0}])
    for name, profile, needles in (("best-general", "default", ("Qwen3.5-9B",)), ("best-coding", "default", ("Qwen4-35B",)),
                                   ("best-general", "laptop", ("gemma-4-E4B",)), ("embeddings", "default", ("Embedding",)),
                                   ("speech", "default", ("whisper",))):
        if (r := pick(*needles)):
            conn.execute("INSERT OR REPLACE INTO aliases(name, profile, revision_id, updated_at) VALUES (?,?,?,?)",
                         (name, profile, r, _ago(2)))
    conn.execute("INSERT OR REPLACE INTO alias_policies(name, profile, mode, follow, metric, category, min_gain, fit, "
                 "soak_hours, last_decision, updated_at) VALUES ('best-coding','default','notify','category',"
                 "'LiveCodeBench','llm/coding',2,'gpu',24,'current pick is the best',?)", (db.now(),))
    for cname, notes, picks in (
            ("Laptop kit", "Small enough for a 16 GB laptop, offline.", (("gemma-4-E4B",), ("whisper",), ("Embedding",))),
            ("Image & video", "ComfyUI set: checkpoints, encoders, upscaler.", (("FLUX",), ("z_image",), ("Wan2.2-TI2V",),
                                                                                   ("UltraSharp",)))):
        cid = coll.get_or_create(conn, cname, notes)
        for needles in picks:
            if (mid := model_id(pick(*needles))):
                coll.add(conn, cid, mid)
    for vname, q in (("Fits my GPU", "fit=gpu"), ("Coding", "category=llm%2Fcoding&view=rows")):
        conn.execute("INSERT OR IGNORE INTO saved_views(name, query, created_at) VALUES (?,?,?)", (vname, q, db.now()))
    if (mid := model_id(pick("Inkling"))):
        conn.execute("INSERT INTO jobs(kind, model_id, status, message, total, done_bytes, created_at, updated_at) "
                     "VALUES ('download', ?, 'paused', 'paused by request', 18000000000, 7400000000, ?, ?)",
                     (mid, _ago(0.1), _ago(0.05)))
    conn.execute("UPDATE events SET seen=1 WHERE kind != 'new-revision'")
    db.kv_set(conn, "last_watch", datetime.now(timezone.utc).isoformat())    # no upstream check right away
    db.write_manifest(conn, settings.root)
    n = conn.execute("SELECT COUNT(*) FROM models").fetchone()[0]
    return f"demo library ready: {n} models, placeholder files under {settings.root}"


def _quarantined(conn, root: Path) -> None:
    q = QUARANTINED
    key, total = f"hf:{q['repo']}", sum(size for size, _ in q["files"].values())
    mid = conn.execute(
        "INSERT INTO models(key, source, repo_id, name, category, publisher, license, notes, est_memory, status, "
        "upstream_state, upstream_sha, last_checked, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (key, "hf", q["repo"], q["repo"].split("/")[-1], q["category"], q["repo"].split("/")[0], q["license"], q["why"],
         f"{total / 1e9:.1f}", "quarantined", "ok", q["revision"], _ago(0.2), _ago(2))).lastrowid
    path = f"quarantine/{q['category']}/{q['repo'].replace('/', '__')}/{q['revision']}"
    rid = conn.execute(
        "INSERT INTO revisions(model_id, revision, path, size, license, quarantined, downloaded_at, last_verified) "
        "VALUES (?,?,?,?,?,1,?,?)", (mid, q["revision"], path, total, q["license"], _ago(2), _ago(2))).lastrowid
    for name, (size, sha) in q["files"].items():
        _placeholder(root / path / name, size)
        conn.execute("INSERT INTO files(revision_id, relpath, size, sha256, upstream_check) VALUES (?,?,?,?,?)",
                     (rid, name, size, sha, "hf-lfs-sha256"))
    db.event(conn, "added", f"{key} (quarantined: pickle files)", mid)


def main(argv: list[str] | None = None) -> int:
    settings = Settings.from_env()
    if os.environ.get("MODELLOCKER_DEMO_OK") != "1" and not (argv and "--yes" in argv):
        print("This fills an empty registry with demo data (no real weights). Re-run with --yes.")
        return 1
    print(run(settings))
    return 0
