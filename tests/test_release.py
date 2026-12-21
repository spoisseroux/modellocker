"""0.3.4: quarantine is enforced when serving, can be released (and re-applied), and revisions can be re-downloaded."""
import json
import os
import stat

from modellocker import db, fetch, prune, quarantine

from test_library import FakeRepo, GGUF_REPO, add_model, client, env, queue, run_next  # noqa: F401

H = {"origin": "http://lib.test"}
PICKLE_REPO = {"README.md": b"r", "config.json": b"{}", "pytorch_model.bin": b"pickle!" * 10}


def _quarantined(s, conn, api, repo="org/old"):
    api.repos[repo] = FakeRepo(PICKLE_REPO)
    mid = add_model(conn, repo=repo)
    queue(conn, mid)
    assert run_next(s, conn, api)["status"] == "done"
    return mid, conn.execute("SELECT * FROM revisions WHERE model_id=?", (mid,)).fetchone()


def test_quarantined_files_are_not_served(client):
    c, s, conn, api = client
    mid, rev = _quarantined(s, conn, api)
    assert c.get(f"/files/{rev['id']}/pytorch_model.bin").status_code == 403
    assert c.get("/hf/api/models/org/old").status_code == 404                  # invisible to Hugging Face tools
    r = c.post("/alias", data={"name": "risky", "revision_id": rev["id"]}, headers=H)
    assert r.status_code == 400 and "quarantined" in r.text
    assert not conn.execute("SELECT 1 FROM aliases").fetchone()
    page = c.get(f"/model/{mid}").text
    assert "Release from quarantine" in page and "pytorch_model.bin" in page
    assert "only downloaded version keeps its weights in pickle files" in page
    assert 'data-tabs="use"' not in page                                         # no copyable commands into quarantine/


def test_release_moves_files_rewrites_manifest_and_logs(client):
    c, s, conn, api = client
    mid, rev = _quarantined(s, conn, api)
    assert c.post(f"/revision/{rev['id']}/release", headers=H).status_code in (200, 303)
    job = run_next(s, conn, api)
    assert job["status"] == "done" and "released" in job["message"], job["message"]
    new = conn.execute("SELECT * FROM revisions WHERE id=?", (rev["id"],)).fetchone()
    assert new["path"] == rev["path"].replace("quarantine/", "models/", 1) and new["quarantined"] == 0
    assert not (s.root / rev["path"]).exists() and (s.root / new["path"] / "pytorch_model.bin").is_file()
    man = json.loads((s.root / new["path"] / "modellocker-manifest.json").read_text())
    assert man["quarantined"] is False and man["released_at"]
    assert not os.access(s.root / new["path"] / "pytorch_model.bin", os.W_OK) or os.geteuid() == 0
    assert stat.S_IMODE(os.stat(s.root / new["path"]).st_mode) == 0o555
    assert conn.execute("SELECT status FROM models WHERE id=?", (mid,)).fetchone()[0] == "active"
    ev = conn.execute("SELECT detail FROM events WHERE kind='released'").fetchone()
    assert ev and "pytorch_model.bin" in ev["detail"]
    assert c.get(f"/files/{rev['id']}/pytorch_model.bin").status_code == 200    # same URL, now served
    assert not (s.root / "quarantine" / "llm").exists()                          # empty folders cleaned up
    # and back again
    assert c.post(f"/revision/{rev['id']}/quarantine", headers=H).status_code in (200, 303)
    assert run_next(s, conn, api)["status"] == "done"
    assert conn.execute("SELECT quarantined, path FROM revisions WHERE id=?", (rev["id"],)).fetchone()[0] == 1
    assert c.get(f"/files/{rev['id']}/pytorch_model.bin").status_code == 403


def test_release_is_refused_while_another_job_uses_it_and_retries_cleanly(env):
    s, conn, api = env
    mid, rev = _quarantined(s, conn, api)
    queue(conn, mid, kind="verify", revision_id=rev["id"])
    try:
        quarantine.set_quarantine(s, conn, rev["id"], True)
        raise AssertionError("should be refused")
    except fetch.FetchError as exc:
        assert "verify" in str(exc)
    conn.execute("DELETE FROM jobs WHERE kind='verify'")
    # a crash after the folder moved but before the registry changed: the retry finishes the job
    src = s.root / rev["path"]
    dest = s.root / quarantine.swapped_path(rev["path"], True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(src, 0o755)
    os.rename(src, dest)
    assert quarantine.set_quarantine(s, conn, rev["id"], True).startswith("released")
    assert conn.execute("SELECT quarantined FROM revisions WHERE id=?", (rev["id"],)).fetchone()[0] == 0


def test_status_field_cannot_fake_a_release(client):
    c, s, conn, api = client
    mid, rev = _quarantined(s, conn, api)
    r = c.post(f"/model/{mid}/edit", data={"status": "active"}, headers=H)
    assert r.status_code == 400 and "Release" in r.text
    assert conn.execute("SELECT status FROM models WHERE id=?", (mid,)).fetchone()[0] == "quarantined"


def test_model_status_follows_its_revisions(env):
    s, conn, api = env
    api.repos["org/mixed"] = FakeRepo({"README.md": b"r", "model.safetensors": b"safe" * 10}, sha="a" * 40)
    mid = add_model(conn, repo="org/mixed")
    queue(conn, mid)
    assert run_next(s, conn, api)["status"] == "done"
    api.repos["org/mixed"] = FakeRepo(PICKLE_REPO, sha="b" * 40)                # the next upstream commit is pickle-only
    queue(conn, mid)
    assert run_next(s, conn, api)["status"] == "done"
    assert conn.execute("SELECT status FROM models WHERE id=?", (mid,)).fetchone()[0] == "active"   # a safe version remains


def test_deleted_or_corrupt_revision_downloads_again(env):
    s, conn, api = env
    api.repos["org/Model-GGUF"] = FakeRepo(GGUF_REPO)
    mid = add_model(conn)
    queue(conn, mid)
    assert run_next(s, conn, api)["status"] == "done"
    rev = conn.execute("SELECT * FROM revisions").fetchone()
    conn.execute("INSERT INTO aliases(name, profile, revision_id, updated_at) VALUES ('keep', 'default', ?, ?)",
                 (rev["id"], db.now()))
    f = s.root / rev["path"] / "model-Q4_K_M.gguf"
    os.chmod(f, 0o644)
    f.write_bytes(b"tampered" + f.read_bytes()[8:])
    assert fetch.verify_revision(s, conn, rev["id"]).startswith("CORRUPT")
    queue(conn, mid)
    job = run_next(s, conn, api)
    assert job["status"] == "done", job["message"]
    again = conn.execute("SELECT * FROM revisions").fetchall()
    assert len(again) == 1 and again[0]["id"] == rev["id"] and again[0]["status"] == "present"   # same row: aliases hold
    assert fetch.verify_revision(s, conn, rev["id"]) == "verified ok"
    assert not list((s.root / "models").rglob("*.old-*"))
    # deleted, then downloaded again
    conn.execute("DELETE FROM aliases")
    prune.delete_revision(s, conn, rev["id"], rev["revision"])
    queue(conn, mid)
    assert run_next(s, conn, api)["status"] == "done"
    assert conn.execute("SELECT status FROM revisions WHERE id=?", (rev["id"],)).fetchone()[0] == "present"
    assert conn.execute("SELECT COUNT(*) FROM files WHERE revision_id=?", (rev["id"],)).fetchone()[0] == len(GGUF_REPO)


def test_adding_another_quant_downloads_it_and_keeps_the_first(client):
    c, s, conn, api = client
    api.repos["org/Model-GGUF"] = FakeRepo(GGUF_REPO)
    r = c.post("/add", data={"source": "org/Model-GGUF", "category": "llm/general", "include_patterns": "*Q4_K_M*", "download_now": "1"},
               headers=H)
    assert r.status_code in (200, 303)
    assert run_next(s, conn, api)["status"] == "done"
    c.post("/add", data={"source": "org/Model-GGUF", "category": "llm/general", "include_patterns": "*Q8_0*", "download_now": "1"}, headers=H)
    job = run_next(s, conn, api)
    assert job["status"] == "done" and job["message"].startswith("added files to"), job["message"]
    m = conn.execute("SELECT * FROM models").fetchone()
    assert m["include_patterns"] == "*Q4_K_M*, *Q8_0*"
    revs = conn.execute("SELECT * FROM revisions").fetchall()
    assert len(revs) == 1
    names = {f["relpath"] for f in conn.execute("SELECT relpath FROM files WHERE revision_id=?", (revs[0]["id"],))}
    assert {"model-Q4_K_M.gguf", "model-Q8_0.gguf"} <= names
    assert fetch.verify_revision(s, conn, revs[0]["id"]) == "verified ok"
    assert conn.execute("SELECT 1 FROM events WHERE kind='edited' AND detail LIKE '%Q8_0%'").fetchone()


def test_deleting_an_old_revision_keeps_the_new_ones_shared_files_read_only(env):
    s, conn, api = env
    data = dict(GGUF_REPO)
    api.repos["org/Model-GGUF"] = FakeRepo(data, sha="a" * 40)
    mid = add_model(conn)
    queue(conn, mid)
    assert run_next(s, conn, api)["status"] == "done"
    api.repos["org/Model-GGUF"] = FakeRepo({**data, "README.md": b"# new card"}, sha="b" * 40)
    queue(conn, mid)
    assert run_next(s, conn, api)["status"] == "done"
    old, new = conn.execute("SELECT * FROM revisions ORDER BY id").fetchall()
    shared = s.root / new["path"] / "model-Q8_0.gguf"
    assert os.stat(shared).st_ino == os.stat(s.root / old["path"] / "model-Q8_0.gguf").st_ino   # hard-linked
    prune.delete_revision(s, conn, old["id"], old["revision"])
    assert stat.S_IMODE(os.stat(shared).st_mode) & 0o222 == 0


def test_edits_are_logged_once_and_only_when_something_changed(client):
    c, s, conn, api = client
    mid = add_model(conn, status="active")
    c.post(f"/model/{mid}/edit", data={"notes": "hello", "status": "retained", "priority": "high"}, headers=H)
    ev = conn.execute("SELECT detail FROM events WHERE kind='edited'").fetchall()
    assert len(ev) == 1 and "status: 'active' -> 'retained'" in ev[0]["detail"] and "notes" in ev[0]["detail"]
    c.post(f"/model/{mid}/edit", data={"notes": "hello", "status": "retained", "priority": "high"}, headers=H)
    assert conn.execute("SELECT COUNT(*) FROM events WHERE kind='edited'").fetchone()[0] == 1
    assert c.post(f"/model/{mid}/edit", data={"priority": "urgent"}, headers=H).status_code == 400
    assert c.post(f"/model/{mid}/edit", data={"name": "  "}, headers=H).status_code == 400
    assert c.post(f"/model/{mid}/edit", data={"status": "downloading"}, headers=H).status_code == 400


def test_a_quarantine_you_set_survives_adding_a_quant(client):
    c, s, conn, api = client
    api.repos["org/Model-GGUF"] = FakeRepo(GGUF_REPO)
    c.post("/add", data={"source": "org/Model-GGUF", "category": "llm/general", "include_patterns": "*Q4_K_M*",
                         "download_now": "1"}, headers=H)
    assert run_next(s, conn, api)["status"] == "done"
    rev = conn.execute("SELECT * FROM revisions").fetchone()
    c.post(f"/revision/{rev['id']}/quarantine", headers=H)
    assert run_next(s, conn, api)["status"] == "done"
    c.post("/add", data={"source": "org/Model-GGUF", "category": "llm/general", "include_patterns": "*Q8_0*",
                         "download_now": "1"}, headers=H)
    assert run_next(s, conn, api)["status"] == "done"
    after = conn.execute("SELECT * FROM revisions WHERE id=?", (rev["id"],)).fetchone()
    assert after["quarantined"] == 1 and after["path"].startswith("quarantine/")
    assert c.get(f"/files/{rev['id']}/model-Q8_0.gguf").status_code == 403


def test_a_failed_add_quant_resumes_with_the_files_it_linked(client):
    c, s, conn, api = client
    api.repos["org/Model-GGUF"] = FakeRepo(GGUF_REPO)
    c.post("/add", data={"source": "org/Model-GGUF", "category": "llm/general", "include_patterns": "*Q4_K_M*",
                         "download_now": "1"}, headers=H)
    assert run_next(s, conn, api)["status"] == "done"
    api.repos["org/Model-GGUF"].corrupt.add("model-Q8_0.gguf")
    c.post("/add", data={"source": "org/Model-GGUF", "category": "llm/general", "include_patterns": "*Q8_0*",
                         "download_now": "1"}, headers=H)
    first = run_next(s, conn, api)
    assert first["status"] == "failed" and "mismatch" in first["message"], first["message"]
    api.repos["org/Model-GGUF"].corrupt.clear()
    mid = conn.execute("SELECT id FROM models").fetchone()[0]
    assert db.queue_download(conn, mid) == first["id"]                  # Try again reuses the job and its staging
    job = run_next(s, conn, api)
    assert job["status"] == "done" and job["message"].startswith("added files to"), job["message"]
