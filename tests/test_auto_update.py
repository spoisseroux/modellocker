"""Updates: Auto-update, Ask me, or Don't update."""
from modellocker import db, watch, worker
from tests.test_library import GGUF_REPO, FakeRepo, client, env, run_next  # noqa: F401 - fixtures
from tests.test_machines import archive

H = {"origin": "http://lib.test"}


def kinds(conn, mid):
    return [r["kind"] for r in conn.execute("SELECT kind FROM events WHERE model_id=? ORDER BY id", (mid,))]


def test_auto_update_downloads_a_new_revision_once_and_says_so_after_it_verifies(client):
    c, s, conn, api = client
    mid = archive(s, conn, api)
    conn.execute("UPDATE models SET auto_update=1, track=1 WHERE id=?", (mid,))
    api.repos["org/Model-GGUF"] = FakeRepo(dict(GGUF_REPO, **{"model-Q4_K_M.gguf": b"Q4" * 100}), sha="b" * 40)
    rep = watch.run_all(s, conn, api, None)
    assert rep["summary"]["auto-update-queued"] == ["hf:org/Model-GGUF"]
    job = conn.execute("SELECT * FROM jobs WHERE model_id=? AND status='queued'", (mid,)).fetchone()
    assert job["requested_revision"] == "b" * 40 and '"auto": true' in job["params"]
    ev = conn.execute("SELECT detail FROM events WHERE kind='auto-update-queued'").fetchone()["detail"]
    assert ev.startswith("hf:org/Model-GGUF: aaaaaaaaaaaa -> bbbbbbbbbbbb") and "to download" in ev
    assert "auto-updated" not in kinds(conn, mid)                        # not until it has verified
    watch.run_all(s, conn, api, None)                                    # the next check doesn't queue it again
    assert conn.execute("SELECT COUNT(*) FROM jobs WHERE model_id=? AND kind='download'", (mid,)).fetchone()[0] == 2
    assert run_next(s, conn, api)["status"] == "done"
    assert "auto-updated" in kinds(conn, mid)
    assert conn.execute("SELECT COUNT(*) FROM revisions WHERE model_id=? AND status='present'", (mid,)).fetchone()[0] == 2
    assert 'Updates<span class="count">' in c.get("/").text              # it's news


def test_held_when_it_would_pass_the_size_limit(env):
    s, conn, api = env
    mid = archive(s, conn, api)
    conn.execute("UPDATE models SET auto_update=1 WHERE id=?", (mid,))
    api.repos["org/Model-GGUF"] = FakeRepo(dict(GGUF_REPO, **{"model-Q4_K_M.gguf": b"Q4" * 100}), sha="b" * 40)
    s.cap_bytes = 250                                                    # the archive is nearly full
    watch.run_all(s, conn, api, None)
    assert "auto-update-held" in kinds(conn, mid)
    assert "archive size limit. Nothing downloaded" in conn.execute(
        "SELECT detail FROM events WHERE kind='auto-update-held'").fetchone()["detail"]
    assert not conn.execute("SELECT 1 FROM jobs WHERE model_id=? AND status='queued'", (mid,)).fetchone()
    s.cap_bytes = 10**12                                                 # space freed: the same revision goes ahead
    watch.run_all(s, conn, api, None)
    assert conn.execute("SELECT 1 FROM jobs WHERE model_id=? AND status='queued'", (mid,)).fetchone()


def test_skipped_when_the_license_changed(env):
    s, conn, api = env
    mid = archive(s, conn, api)
    conn.execute("UPDATE models SET auto_update=1, upstream_license='apache-2.0' WHERE id=?", (mid,))
    api.repos["org/Model-GGUF"] = FakeRepo(GGUF_REPO, sha="b" * 40, license="other")
    watch.run_all(s, conn, api, None)
    detail = conn.execute("SELECT detail FROM events WHERE kind='auto-update-skipped'").fetchone()["detail"]
    assert "license changed (apache-2.0 -> other)" in detail
    assert not conn.execute("SELECT 1 FROM jobs WHERE model_id=? AND status='queued'", (mid,)).fetchone()
    api.repos["org/Model-GGUF"] = FakeRepo(GGUF_REPO, sha="c" * 40, license="other")   # the next commit stays held
    watch.run_all(s, conn, api, None)
    assert not conn.execute("SELECT 1 FROM jobs WHERE model_id=? AND status='queued'", (mid,)).fetchone()
    watch.db.kv_set(conn, watch.hold_key(mid), "")                       # what choosing again or downloading does
    watch.run_all(s, conn, api, None)
    assert conn.execute("SELECT 1 FROM jobs WHERE model_id=? AND status='queued'", (mid,)).fetchone()


def test_ask_me_and_locked_never_download(env):
    s, conn, api = env
    mid = archive(s, conn, api)
    api.repos["org/Model-GGUF"] = FakeRepo(GGUF_REPO, sha="b" * 40)
    watch.run_all(s, conn, api, None)                                    # Ask me: listed, not downloaded
    assert conn.execute("SELECT upstream_state FROM models WHERE id=?", (mid,)).fetchone()[0] == "update-available"
    assert not conn.execute("SELECT 1 FROM jobs WHERE model_id=? AND status='queued'", (mid,)).fetchone()
    conn.execute("UPDATE models SET auto_update=1, track=0 WHERE id=?", (mid,))   # locked wins over a stray flag
    watch.run_all(s, conn, api, None)
    assert not conn.execute("SELECT 1 FROM jobs WHERE model_id=? AND status='queued'", (mid,)).fetchone()


def test_one_control_for_new_versions(client):
    c, s, conn, api = client
    mid = archive(s, conn, api)
    page = c.get(f"/model/{mid}").text
    assert 'data-mode="ask"' in page and "Auto-update" in page and "nothing downloads until you say so" in page
    r = c.post(f"/model/{mid}/updates", data={"mode": "auto"}, headers=H, follow_redirects=False)
    assert r.headers["location"].endswith("?lock=auto")
    assert "New versions download by themselves" in c.get(r.headers["location"]).text
    assert tuple(conn.execute("SELECT track, auto_update FROM models WHERE id=?", (mid,)).fetchone()) == (1, 1)
    assert "auto-updates" in c.get("/").text
    c.post(f"/model/{mid}/updates", data={"mode": "locked"}, headers=H)                  # locking turns auto off
    assert tuple(conn.execute("SELECT track, auto_update FROM models WHERE id=?", (mid,)).fetchone()) == (0, 0)
    c.post(f"/model/{mid}/updates", data={"mode": "auto"}, headers=H)                    # and auto unlocks
    assert tuple(conn.execute("SELECT track, auto_update FROM models WHERE id=?", (mid,)).fetchone()) == (1, 1)
    c.post(f"/model/{mid}/updates", data={"mode": "ask"}, headers=H)
    assert tuple(conn.execute("SELECT track, auto_update FROM models WHERE id=?", (mid,)).fetchone()) == (1, 0)
    assert c.post(f"/model/{mid}/updates", data={"mode": "sometimes"}, headers=H).status_code == 422


def test_the_add_forms_and_the_settings_default(client):
    c, s, conn, api = client
    assert 'name="updates" value="ask" checked' in c.get("/add?source=org/x").text
    c.post("/add", data={"source": "org/One", "category": "llm/general", "updates": "auto"}, headers=H)
    c.post("/add", data={"source": "org/Two", "category": "llm/general", "updates": "locked"}, headers=H)
    s.auto_update_default = True
    c.post("/add", data={"source": "org/Three", "category": "llm/general"}, headers=H)   # no choice sent: the default
    c.post("/add", data={"source": "org/Four", "category": "llm/general", "lock": "1"}, headers=H)  # old checkbox
    got = {r["repo_id"]: (r["track"], r["auto_update"]) for r in conn.execute("SELECT repo_id, track, auto_update FROM models")}
    assert got == {"org/One": (1, 1), "org/Two": (0, 0), "org/Three": (1, 1), "org/Four": (0, 0)}
    assert 'name="updates" value="auto" checked' in c.get("/add?source=org/x").text


def test_a_failed_auto_download_says_so_and_is_tried_again(env):
    s, conn, api = env
    mid = archive(s, conn, api)
    conn.execute("UPDATE models SET auto_update=1 WHERE id=?", (mid,))
    api.repos["org/Model-GGUF"] = FakeRepo(dict(GGUF_REPO, **{"model-Q4_K_M.gguf": b"Q4" * 100}), sha="b" * 40)

    def broken(*a, **k):
        raise OSError("connection reset")
    for attempt in range(watch.MAX_AUTO_TRIES + 1):
        watch.run_all(s, conn, api, None)
        job = worker.claim_next(conn)
        if attempt == watch.MAX_AUTO_TRIES:
            assert job is None                                           # gave up on this revision
            break
        worker.run_job(s, conn, job, api, broken, None)
    assert kinds(conn, mid).count("auto-update-failed") == watch.MAX_AUTO_TRIES
    assert "auto-updated" not in kinds(conn, mid)


def test_nothing_new_is_not_called_an_update(env):
    s, conn, api = env
    mid = archive(s, conn, api)
    conn.execute("UPDATE models SET auto_update=1, upstream_state='update-available', upstream_sha=? WHERE id=?",
                 ("a" * 40, mid))                                        # upstream moved back to what we have
    watch.auto_update(s, conn, api, None)
    assert run_next(s, conn, api)["status"] == "done"
    assert "auto-updated" not in kinds(conn, mid) and "auto-update-skipped" in kinds(conn, mid)


def test_only_sources_with_exact_revisions_and_readding_keeps_the_choice(client):
    c, s, conn, api = client
    mid = archive(s, conn, api)
    c.post(f"/model/{mid}/updates", data={"mode": "auto"}, headers=H)
    c.post("/add", data={"source": "org/Model-GGUF", "category": "llm/general", "updates": "ask",
                         "include_patterns": "*Q8_0*"}, headers=H)                # another quant of a model you have
    assert conn.execute("SELECT auto_update FROM models WHERE id=?", (mid,)).fetchone()[0] == 1
    conn.execute("UPDATE models SET source='url' WHERE id=?", (mid,))
    assert c.post(f"/model/{mid}/updates", data={"mode": "auto"}, headers=H).status_code == 422
    conn.execute("UPDATE models SET auto_update=0 WHERE id=?", (mid,))
    assert 'value="auto"' not in c.get(f"/model/{mid}").text          # offered only where it can work



def test_two_processes_migrating_at_once(tmp_path):
    conn = db.connect(tmp_path / "r.sqlite3")                            # every column is already there

    class Stale:                                                         # what a second process saw a moment earlier
        def execute(self, sql, *a):
            if sql.startswith("PRAGMA table_info"):
                return []
            return conn.execute(sql, *a)
    db.migrate(Stale())                                                  # adding them again is not an error


def test_update_badge_update_and_skip(client):
    c, s, conn, api = client
    mid = archive(s, conn, api)
    api.repos["org/Model-GGUF"] = FakeRepo(GGUF_REPO, sha="b" * 40)
    watch.run_all(s, conn, api, None)
    page = c.get(f"/model/{mid}").text
    assert "Update available" in page and ">Dismiss</button>" in page and 'action="/model/%d/download"' % mid in page
    assert 'class="cardstate upd"' in c.get("/?view=cards").text
    r = c.post(f"/model/{mid}/skip", data={"revision": "b" * 40}, headers=H, follow_redirects=False)
    assert r.headers["location"].endswith("?lock=skipped")
    assert conn.execute("SELECT upstream_state FROM models WHERE id=?", (mid,)).fetchone()[0] == "ok"
    watch.run_all(s, conn, api, None)                                    # not offered again
    assert conn.execute("SELECT upstream_state FROM models WHERE id=?", (mid,)).fetchone()[0] == "ok"
    page = c.get(f"/model/{mid}").text                                   # but it can be brought back
    assert "You dismissed" in page and f'action="/model/{mid}/unskip"' in page and "Update to it" in page
    c.post(f"/model/{mid}/unskip", headers=H)
    assert conn.execute("SELECT upstream_state FROM models WHERE id=?", (mid,)).fetchone()[0] == "update-available"
    assert watch.skipped(conn, mid) == ""
    c.post(f"/model/{mid}/skip", data={"revision": "b" * 40}, headers=H)
    api.repos["org/Model-GGUF"] = FakeRepo(GGUF_REPO, sha="c" * 40)        # a newer one is
    watch.run_all(s, conn, api, None)
    assert conn.execute("SELECT upstream_state FROM models WHERE id=?", (mid,)).fetchone()[0] == "update-available"
    r = c.post(f"/model/{mid}/download", data={"revision": "c" * 40, "next": f"/model/{mid}"}, headers=H,
               follow_redirects=False)
    assert r.headers["location"].endswith(f"/model/{mid}")
    assert "Updating" in c.get("/?view=cards").text and "data-busy" in c.get("/").text   # spinner while it runs


def test_upstream_renamed_removed_back_and_failed_checks(env):
    s, conn, api = env
    mid = archive(s, conn, api)
    api.repos["org/Model-GGUF"] = FakeRepo(GGUF_REPO, sha="b" * 40)
    api.repos["org/Model-GGUF"].renamed_to = "neworg/Model-GGUF"
    watch.run_all(s, conn, api, None)
    assert db.kv_get(conn, f"renamed:{mid}") == "neworg/Model-GGUF" and "upstream-renamed" in kinds(conn, mid)
    real = api.model_info

    def down(*a, **k):
        raise ConnectionError("no route to host")
    api.model_info = down                                                # a failed check keeps the waiting update
    watch.run_all(s, conn, api, None)
    assert conn.execute("SELECT upstream_state FROM models WHERE id=?", (mid,)).fetchone()[0] == "update-available"
    assert "no route to host" in db.kv_get(conn, f"check-error:{mid}")
    api.model_info = real
    api.missing.add("org/Model-GGUF")
    watch.run_all(s, conn, api, None)
    assert conn.execute("SELECT upstream_state FROM models WHERE id=?", (mid,)).fetchone()[0] == "removed"
    api.missing.discard("org/Model-GGUF")
    watch.run_all(s, conn, api, None)
    assert "upstream-back" in kinds(conn, mid)
    assert db.kv_get(conn, f"check-error:{mid}") == ""


class Head:
    def __init__(self, etag, code=200):
        self.status_code, self.headers = code, {"etag": etag}

    def raise_for_status(self):
        pass


class Http:
    def __init__(self, etag):
        self.etag = etag

    def head(self, *a, **k):
        return Head(self.etag)


def state(conn, mid):
    return conn.execute("SELECT upstream_state FROM models WHERE id=?", (mid,)).fetchone()[0]


def test_skip_sticks_on_direct_links_and_shows_the_new_file(client):
    c, s, conn, api = client
    mid = archive(s, conn, api)
    conn.execute("UPDATE models SET source='url', repo_id='https://example.test/m.gguf', upstream_sha='\"v1\"' WHERE id=?",
                 (mid,))
    m = lambda: conn.execute("SELECT * FROM models WHERE id=?", (mid,)).fetchone()   # noqa: E731
    assert watch.check_other(conn, m(), Http('"v2"')) == "update-available"
    assert watch.offered(conn, m()) == '"v2"' and m()["upstream_sha"] == '"v1"'      # the archived file keeps its ETag
    assert "the file changed upstream" in c.get(f"/model/{mid}").text
    c.post(f"/model/{mid}/skip", data={"revision": '"v2"'}, headers=H)
    assert watch.check_other(conn, m(), Http('"v2"')) == "ok"                       # not offered again
    assert watch.check_other(conn, m(), Http('"v3"')) == "update-available"         # a newer file is


def test_a_stale_skip_keeps_the_newer_update_and_auto_update_clears_skips(client):
    c, s, conn, api = client
    mid = archive(s, conn, api)
    api.repos["org/Model-GGUF"] = FakeRepo(GGUF_REPO, sha="c" * 40)
    watch.run_all(s, conn, api, None)
    c.post(f"/model/{mid}/skip", data={"revision": "b" * 40}, headers=H)               # an older page's form
    assert state(conn, mid) == "update-available"
    c.post(f"/model/{mid}/skip", data={"revision": "c" * 40}, headers=H)
    assert state(conn, mid) == "ok"
    c.post(f"/model/{mid}/updates", data={"mode": "auto"}, headers=H)
    assert watch.skipped(conn, mid) == ""
    assert watch.run_all(s, conn, api, None) is not None and state(conn, mid) == "update-available"


def test_update_is_queued_once_and_a_failed_one_says_so(client):
    c, s, conn, api = client
    mid = archive(s, conn, api)
    api.repos["org/Model-GGUF"] = FakeRepo(GGUF_REPO, sha="b" * 40)
    watch.run_all(s, conn, api, None)
    for _ in range(2):
        c.post(f"/model/{mid}/download", data={"revision": "b" * 40, "next": f"/model/{mid}"}, headers=H)
    assert conn.execute("SELECT COUNT(*) FROM jobs WHERE model_id=? AND kind='download' AND status='queued'",
                        (mid,)).fetchone()[0] == 1
    api.missing.add("org/Model-GGUF")
    run_next(s, conn, api)
    page = c.get(f"/model/{mid}").text
    assert "The last download didn&#39;t finish" in page or "The last download didn't finish" in page
    assert "Try again" in page


def test_dont_update_before_the_first_download_is_not_a_dead_end(client):
    c, s, conn, api = client
    api.repos["org/Model-GGUF"] = FakeRepo(GGUF_REPO)
    from tests.test_library import add_model
    mid = add_model(conn, patterns="*Q4_K_M*")
    conn.execute("UPDATE models SET track=0 WHERE id=?", (mid,))
    page = c.get(f"/model/{mid}").text
    assert 'id="updates"' in page and f'action="/model/{mid}/download"' in page


def test_a_rename_holds_auto_update_and_old_style_ids_are_not_renames(env):
    s, conn, api = env
    mid = archive(s, conn, api)
    conn.execute("UPDATE models SET auto_update=1 WHERE id=?", (mid,))
    api.repos["org/Model-GGUF"] = FakeRepo(GGUF_REPO, sha="b" * 40)
    api.repos["org/Model-GGUF"].renamed_to = "neworg/Model-GGUF"
    watch.run_all(s, conn, api, None)
    assert "renamed" in db.kv_get(conn, watch.hold_key(mid))
    assert not conn.execute("SELECT 1 FROM jobs WHERE model_id=? AND kind='download' AND status='queued'",
                            (mid,)).fetchone()
    api.repos["org/Model-GGUF"].renamed_to = None                          # the name came back
    watch.run_all(s, conn, api, None)
    assert db.kv_get(conn, f"renamed:{mid}") == ""
    conn.execute("UPDATE models SET repo_id='gpt2' WHERE id=?", (mid,))
    api.repos["gpt2"] = FakeRepo(GGUF_REPO, sha="b" * 40)
    api.repos["gpt2"].renamed_to = "openai-community/gpt2"
    watch.run_all(s, conn, api, None)
    assert db.kv_get(conn, f"renamed:{mid}") == ""


def test_switching_off_dont_update_checks_that_model_right_away(client):
    c, s, conn, api = client
    mid = archive(s, conn, api)
    c.post(f"/model/{mid}/updates", data={"mode": "locked"}, headers=H)
    api.repos["org/Model-GGUF"] = FakeRepo(GGUF_REPO, sha="b" * 40)        # a new version while it was locked
    assert state(conn, mid) == "ok"
    r = c.post(f"/model/{mid}/updates", data={"mode": "ask"}, headers=H, follow_redirects=False)
    page = c.get(r.headers["location"]).text
    assert watch.checking(conn, mid) and "Checking for a new version now" in page and 'name="ml-refresh"' in page
    assert watch.run_requested(s, conn, api, None) and not watch.run_requested(s, conn, api, None)
    assert state(conn, mid) == "update-available" and not watch.checking(conn, mid)
    page = c.get(r.headers["location"]).text
    assert "Update available" in page and "Checking for a new version" not in page
    c.post(f"/model/{mid}/updates", data={"mode": "ask"}, headers=H)       # already on Ask me: nothing new to check
    assert not watch.checking(conn, mid)


def test_turning_on_auto_update_from_dont_update_checks_and_queues_it(client):
    c, s, conn, api = client
    mid = archive(s, conn, api)
    c.post(f"/model/{mid}/updates", data={"mode": "locked"}, headers=H)
    api.repos["org/Model-GGUF"] = FakeRepo(GGUF_REPO, sha="b" * 40)
    c.post(f"/model/{mid}/updates", data={"mode": "auto"}, headers=H)
    assert watch.run_requested(s, conn, api, None)
    assert conn.execute("SELECT COUNT(*) FROM jobs WHERE model_id=? AND kind='download' AND status='queued'",
                        (mid,)).fetchone()[0] == 1
