import hashlib
import json
import os
import stat

import pytest
from fastapi.testclient import TestClient

from modellocker import db, providers, sources, watch, worker
from modellocker.config import Settings
from modellocker.web import create_app
from tests.test_agent import tiny_gguf


def sha(b):
    return hashlib.sha256(b).hexdigest()


@pytest.mark.parametrize("text,expected", [
    ("https://modelscope.cn/models/Qwen/Qwen3-0.6B-GGUF/files", ("modelscope", "Qwen/Qwen3-0.6B-GGUF", "")),
    ("ms:Qwen/Qwen3-0.6B-GGUF", ("modelscope", "Qwen/Qwen3-0.6B-GGUF", "")),
    ("https://ollama.com/library/qwen3:0.6b", ("ollama", "library/qwen3:0.6b", "")),
    ("ollama.com/qwen3", ("ollama", "library/qwen3:latest", "")),
    ("ollama:someone/tool-model:q4", ("ollama", "someone/tool-model:q4", "")),
    ("https://example.com/models/m-Q4_K_M.gguf#sha256=" + "a" * 64, ("url", "https://example.com/models/m-Q4_K_M.gguf", "a" * 64)),
])
def test_parse_new_sources(text, expected):
    s = sources.parse(text)
    assert (s.source, s.repo_id, s.revision) == expected


@pytest.mark.parametrize("bad", ["https://example.com/page.html", "http://example.com/m.gguf", "ollama:Bad Name",
                                 "https://example.com/m.gguf#sha256=nothex"])
def test_parse_rejects_new(bad):
    with pytest.raises(ValueError):
        sources.parse(bad)


class Resp:
    def __init__(self, status=200, body=b"", headers=None):
        self.status_code, self.content, self.headers = status, body, headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"http {self.status_code}")
        return self

    def json(self):
        return json.loads(self.content)

    def iter_bytes(self, n):
        yield self.content

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Http:
    def __init__(self):
        self.routes = {}

    def get(self, url, params=None, headers=None, **kw):
        if params:
            url += "?" + "&".join(f"{k}={v}" for k, v in params.items())
        return self.routes.get(url, Resp(404))

    def head(self, url, **kw):
        r = self.routes.get(url, Resp(404))
        return Resp(r.status_code, b"", r.headers)

    def stream(self, method, url, headers=None, **kw):
        return self.routes.get(url, Resp(404))


@pytest.fixture
def env(tmp_path):
    s = Settings(root=tmp_path / "lib", db_path=tmp_path / "d" / "r.sqlite3")
    http = Http()
    app = create_app(s, start_worker=False, api_factory=lambda: None, download=None, http_factory=lambda: http)
    yield s, app.state.conn, http, TestClient(app, base_url="http://lib.test")
    for dirpath, dirs, files in os.walk(tmp_path):
        os.chmod(dirpath, 0o755)
        for f in files:
            os.chmod(os.path.join(dirpath, f), stat.S_IWUSR | stat.S_IRUSR)


def add(c, source, category="llm/general"):
    r = c.post("/add", data={"source": source, "category": category, "download_now": "1"},
               headers={"origin": "http://lib.test"}, follow_redirects=False)
    assert r.status_code == 303 and "error" not in r.headers["location"], r.headers["location"]
    return int(r.headers["location"].rsplit("/", 1)[1])


def drain(s, conn, http):
    while (job := worker.claim_next(conn)) is not None:
        worker.run_job(s, conn, job, None, None, http)
    return conn.execute("SELECT status, message FROM jobs ORDER BY id DESC").fetchone()


def test_modelscope_download_and_check(env):
    s, conn, http, c = env
    w, card = tiny_gguf(), b"# card"
    base = f"{providers.MODELSCOPE}/Qwen/Tiny-GGUF"
    http.routes[f"{base}/revisions"] = Resp(body=json.dumps({"Data": {"RevisionMap": {"Branches": [
        {"Revision": "master", "Sha": "f" * 40}]}}}).encode())
    http.routes[f"{base}/repo/files?Revision={'f' * 40}&Recursive=true"] = Resp(body=json.dumps({"Code": 200, "Data": {"Files": [
        {"Path": "Tiny-Q4_K_M.gguf", "Size": len(w), "Sha256": sha(w), "Type": "blob"},
        {"Path": "README.md", "Size": len(card), "Sha256": sha(card), "Type": "blob"}]}}).encode())
    http.routes[f"{base}/repo?Revision={'f' * 40}&FilePath=Tiny-Q4_K_M.gguf"] = Resp(body=w)
    http.routes[f"{base}/repo?Revision={'f' * 40}&FilePath=README.md"] = Resp(body=card)
    mid = add(c, "modelscope.cn/models/Qwen/Tiny-GGUF")
    job = drain(s, conn, http)
    assert job["status"] == "done" and "ModelScope" in job["message"], job["message"]
    checks = {r[0] for r in conn.execute("SELECT upstream_check FROM files")}
    assert checks == {"modelscope-sha256"}
    m = conn.execute("SELECT * FROM models WHERE id=?", (mid,)).fetchone()
    assert watch.check_other(conn, m, http) == "ok"
    page = c.get(f"/model/{mid}").text
    assert "modelscope.cn/models/Qwen/Tiny-GGUF" in page and "hf download Qwen/Tiny-GGUF" in page   # served by /hf too
    http.routes[f"{base}/repo?Revision={'f' * 40}&FilePath=README.md"] = Resp(body=b"tampered")
    http.routes[f"{base}/revisions"] = Resp(body=json.dumps({"Data": {"RevisionMap": {"Branches": [
        {"Revision": "master", "Sha": "e" * 40}]}}}).encode())
    assert watch.check_other(conn, conn.execute("SELECT * FROM models WHERE id=?", (mid,)).fetchone(), http) == "update-available"


def test_ollama_library_roundtrip_serves_original_manifest(env):
    s, conn, http, c = env
    model, tmpl, params, cfg = tiny_gguf(), b"{{ .Prompt }}", b'{"stop":["<end>"]}', b'{"model_format":"gguf"}'
    man = {"schemaVersion": 2, "mediaType": providers.OLLAMA_ACCEPT,
           "config": {"mediaType": "application/vnd.docker.container.image.v1+json", "digest": f"sha256:{sha(cfg)}", "size": len(cfg)},
           "layers": [{"mediaType": "application/vnd.ollama.image.model", "digest": f"sha256:{sha(model)}", "size": len(model)},
                      {"mediaType": "application/vnd.ollama.image.template", "digest": f"sha256:{sha(tmpl)}", "size": len(tmpl)},
                      {"mediaType": "application/vnd.ollama.image.params", "digest": f"sha256:{sha(params)}", "size": len(params)}]}
    body = json.dumps(man).encode()
    reg = f"{providers.OLLAMA_REGISTRY}/library/tiny"
    http.routes[f"{reg}/manifests/1b"] = Resp(body=body)
    for data in (model, tmpl, params, cfg):
        http.routes[f"{reg}/blobs/sha256:{sha(data)}"] = Resp(body=data)
    mid = add(c, "ollama:tiny:1b")
    job = drain(s, conn, http)
    assert job["status"] == "done", job["message"]
    rev = conn.execute("SELECT * FROM revisions WHERE model_id=?", (mid,)).fetchone()
    assert rev["revision"] == sha(body) and "/ollama__library__tiny_1b/" in rev["path"]
    r = c.get("/v2/ollama/tiny/manifests/1b")
    assert r.status_code == 200 and r.content == body and r.headers["docker-content-digest"] == f"sha256:{sha(body)}"
    for data in (model, tmpl, params, cfg):                     # every layer and the config blob are servable
        assert c.get(f"/v2/ollama/tiny/blobs/sha256:{sha(data)}").content == data
    page = c.get(f"/model/{mid}").text
    assert "ollama pull --insecure lib.test/ollama/tiny:1b" in page and "hf download" not in page
    assert "~/.lmstudio/models/ollama/tiny-1b/model.gguf" in page


def test_url_with_sha256(env):
    s, conn, http, c = env
    data = tiny_gguf()
    url = "https://files.example/m-Q4_K_M.gguf"
    http.routes[url] = Resp(body=data, headers={"content-length": str(len(data)), "etag": '"v1"'})
    mid = add(c, f"{url}#sha256={'0' * 64}")
    job = drain(s, conn, http)
    assert job["status"] == "failed" and "sha256 mismatch" in job["message"]
    conn.execute("UPDATE jobs SET status='queued', requested_revision=? WHERE status='failed'", (sha(data),))
    job = drain(s, conn, http)
    assert job["status"] == "done" and "SHA-256 matched" in job["message"], job["message"]
    m = conn.execute("SELECT * FROM models WHERE id=?", (mid,)).fetchone()
    assert m["upstream_sha"] == '"v1"' and watch.check_other(conn, m, http) == "ok"
    http.routes[url].headers["etag"] = '"v2"'
    assert watch.check_other(conn, m, http) == "ok"            # pinned: a changed file can't pass, so no update
    assert conn.execute("SELECT 1 FROM events WHERE kind='upstream-changed' AND model_id=?", (mid,)).fetchone()
    assert "llama-server -mu http://lib.test/files/" in c.get(f"/model/{mid}").text


class Dropping(Resp):
    """Sends half the body, then the connection drops; honours Range on the retry."""
    def __init__(self, body):
        super().__init__(body=body)
        self.calls = []

    def stream(self, headers):
        self.calls.append((headers or {}).get("Range"))
        start = int(headers["Range"][6:-1]) if headers and "Range" in headers else 0
        body = self.content
        outer = self

        class R(Resp):
            def iter_bytes(self, n):
                if len(outer.calls) == 1:
                    yield body[: len(body) // 2]
                    raise type("RemoteProtocolError", (Exception,), {})("peer closed connection")
                yield body[start:]
        return R(206 if start else 200, body[start:])


def test_stream_resumes_after_drop(tmp_path):
    data = os.urandom(100_000)
    d = Dropping(data)

    class H:
        def stream(self, method, url, headers=None, **kw):
            return d.stream(headers)
    providers.stream_to(H(), "https://x/m.gguf", tmp_path / "m.gguf")
    assert (tmp_path / "m.gguf").read_bytes() == data and d.calls == [None, "bytes=50000-"]
