"""0.3.4: the per-model JSON API, adding models from scripts, and the agent tools that misbehaved."""
import json
import shutil

from modellocker import agent, db, fetch, worker
from test_agent import rpc
from test_library import FakeRepo, GGUF_REPO, add_model, client, env, queue, run_next  # noqa: F401
from test_network import lib  # noqa: F401  (fixture)

H = {"origin": "http://lib.test"}


def test_models_api_finds_a_repo_and_says_if_it_is_quarantined(client):
    c, s, conn, api = client
    api.repos["someorg/Lip-Sync"] = FakeRepo({"README.md": b"r", "model.pt": b"pickle" * 5})
    mid = add_model(conn, repo="someorg/Lip-Sync")
    queue(conn, mid)
    run_next(s, conn, api)
    got = c.get("/api/models", params={"repo": "SOMEORG/lip-sync"}).json()["models"]
    assert [m["id"] for m in got] == [mid] and got[0]["quarantined"] is True
    assert got[0]["revisions"][0]["quarantined"] is True and got[0]["revisions"][0]["file_url"] is None
    one = c.get(f"/api/models/{mid}").json()
    assert one["repo"] == "someorg/Lip-Sync" and one["revisions"][0]["path"].startswith("quarantine/")
    assert c.get("/api/models", params={"quarantined": "0"}).json()["models"] == []
    r = c.get("/api/models/9999")
    assert r.status_code == 404 and "no model" in r.json()["error"]


def test_scripts_add_models_with_json_and_a_queue_key(client):
    c, s, conn, api = client
    body = {"source": "org/Model-GGUF", "category": "llm/general", "files": ["*Q4_K_M*"]}
    assert c.post("/api/models", data={"source": "x"}).status_code == 415          # a form can't do it
    assert c.post("/api/models", json=body).status_code == 403                     # anonymous: read only
    reader = agent.create_key(conn, "reader", ["read"])
    assert c.post("/api/models", json=body, headers={"Authorization": f"Bearer {reader}"}).status_code == 403
    key = agent.create_key(conn, "script", ["read", "queue"])
    r = c.post("/api/models", json=body, headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["job_id"] and out["url"] == f"/model/{out['model_id']}"
    again = c.post("/api/models", json=body, headers={"Authorization": f"Bearer {key}"}).json()
    assert again["job_id"] == out["job_id"]                                        # one download, not two
    bad = c.post("/api/models", json={"source": "not a source"}, headers={"Authorization": f"Bearer {key}"})
    assert bad.status_code == 400 and "error" in bad.json()
    r = c.post("/add", data=body)                                                  # a script hitting the form
    assert r.status_code == 403 and "/api/models" in r.json()["error"]


def test_mcp_takes_json_only(client):
    c, s, conn, api = client
    r = c.post("/mcp", content=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}', headers={"content-type": "text/plain"})
    assert r.status_code == 415
    assert c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 200


def test_try_again_continues_the_failed_download(env):
    s, conn, api = env
    api.repos["org/Model-GGUF"] = FakeRepo(GGUF_REPO)
    api.repos["org/Model-GGUF"].corrupt.add("model-Q8_0.gguf")
    mid = add_model(conn)
    first = db.queue_download(conn, mid)
    assert run_next(s, conn, api)["status"] == "failed"
    staging = conn.execute("SELECT staging FROM jobs WHERE id=?", (first,)).fetchone()["staging"]
    api.repos["org/Model-GGUF"].corrupt.clear()
    assert db.queue_download(conn, mid) == first                                    # same job, same staging folder
    job = run_next(s, conn, api)
    assert job["id"] == first and job["status"] == "done"
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
    assert staging


def test_sweep_keeps_resumable_staging_only(env):
    s, conn, api = env
    mid = add_model(conn)
    done = queue(conn, mid)
    failed = queue(conn, mid)
    conn.execute("UPDATE jobs SET status='done' WHERE id=?", (done,))
    conn.execute("UPDATE jobs SET status='failed' WHERE id=?", (failed,))
    for j in (done, failed, 999):
        (s.root / "staging" / f"job{j}-abc" / "part").mkdir(parents=True)
    assert worker.sweep_staging(s, conn) == 2
    assert [p.name for p in (s.root / "staging").iterdir() if p.name.startswith("job")] == [f"job{failed}-abc"]


def test_a_full_disk_is_refused_before_downloading(env, monkeypatch):
    s, conn, api = env
    api.repos["org/Model-GGUF"] = FakeRepo(GGUF_REPO)
    mid = add_model(conn)
    queue(conn, mid)
    monkeypatch.setattr(shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10, 10, 5))
    job = run_next(s, conn, api)
    assert job["status"] == "failed" and "not enough free disk space" in job["message"]


def test_agent_alias_and_ollama_tools(lib):  # noqa: F811
    c, conn = lib["c"], lib["conn"]
    admin = agent.create_key(conn, "admin", ["read", "queue", "mutate"])
    bad = rpc(c, "tools/call", {"name": "set_alias", "arguments": {"model": "org/Chat-9B-GGUF", "alias": "Foo Bar"}},
              key=admin).json()
    assert bad["result"]["isError"] and "lowercase" in json.dumps(bad)
    bad = rpc(c, "tools/call", {"name": "set_alias", "arguments": {"model": "org/Chat-9B-GGUF", "alias": "ok",
                                                                      "profile": "nosuchpc"}}, key=admin).json()
    assert bad["result"]["isError"] and "no machine called nosuchpc" in json.dumps(bad)
    push = rpc(c, "tools/call", {"name": "push_to_ollama", "arguments": {"model": "org/Chat-9B-GGUF", "target": "pc",
                                                                           "name": "chat"}}, key=admin).json()
    job = push["result"]["structuredContent"]["job_id"]
    params = json.loads(conn.execute("SELECT params FROM jobs WHERE id=?", (job,)).fetchone()["params"])
    assert params["files"] == ["Chat-9B-Q4_K_M.gguf", "mmproj-Chat-F16.gguf"]
    shard = rpc(c, "tools/call", {"name": "push_to_ollama", "arguments": {"model": "org/Big-GGUF", "target": "pc",
                                                                            "name": "big"}}, key=admin).json()
    assert shard["result"]["isError"] and "single-file GGUF" in json.dumps(shard)


def test_free_space_check_counts_finished_files(tmp_path, monkeypatch):
    (tmp_path / "a").write_bytes(b"x" * 1000)
    monkeypatch.setattr(shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10**9, 0, 300 * 2**20))
    fetch.check_free_space(tmp_path, 1000 + 10 * 2**20)                              # 10 MB left: fits
    try:
        fetch.check_free_space(tmp_path, 1000 + 100 * 2**20)
        raise AssertionError("should refuse")
    except fetch.FetchError as exc:
        assert "Try again" in str(exc)
