"""One search across sources, the Ollama tag picker, watching publishers and the New alias form."""
import json

import httpx
from fastapi.testclient import TestClient

from modellocker import db, finder
from modellocker.config import Settings
from modellocker.web import create_app
from test_network import lib  # noqa: F401  (fixture)

SAME = {"Origin": "http://lib.test"}
CIVITAI = {"items": [
    {"id": 11, "name": "Sharp XL", "type": "Checkpoint", "nsfw": False, "creator": {"username": "maker"},
     "stats": {"downloadCount": 5000}, "modelVersions": [{"baseModel": "SDXL 1.0", "files": [{"sizeKB": 2048}]}]},
    {"id": 12, "name": "Hidden", "type": "LORA", "nsfw": True, "stats": {}, "modelVersions": [{}]}]}
MODELSCOPE = {"Data": {"Model": {"Models": [{"Path": "Qwen", "Name": "Qwen3-8B-GGUF", "Downloads": 77,
                                             "Tasks": [{"Name": "text-generation"}]}]}}}
OLLAMA_SEARCH = '<a href="/library/qwen3">qwen3</a><a href="/library/qwen3-coder">x</a><a href="/library/qwen3">again</a>'
OLLAMA_TAGS = '<a href="/library/qwen3:8b">8b</a><a href="/library/qwen3:8b-fp16">fp16</a><a href="/library/qwen3:235b">big</a>'
SIZES = {"8b": 5 * 10**9, "8b-fp16": 16 * 10**9, "235b": 140 * 10**9}


def handler(req: httpx.Request) -> httpx.Response:
    u = str(req.url)
    if "civitai.com/api" in u:
        assert "nsfw=false" in u
        return httpx.Response(200, json=CIVITAI)
    if "modelscope.cn" in u:
        assert req.method == "PUT" and json.loads(req.content)["Name"] == "qwen3"
        return httpx.Response(200, json=MODELSCOPE)
    if u.startswith("https://ollama.com/search"):
        return httpx.Response(200, text=OLLAMA_SEARCH)
    if u.startswith("https://ollama.com/library/qwen3/tags"):
        return httpx.Response(200, text=OLLAMA_TAGS)
    if "/manifests/" in u:
        tag = u.rsplit("/", 1)[1]
        return httpx.Response(200, json={"layers": [{"mediaType": "application/vnd.ollama.image.model", "size": SIZES[tag]}]})
    return httpx.Response(404)


def app_with(tmp_path):
    s = Settings(root=tmp_path / "lib", db_path=tmp_path / "r.sqlite3", runner_name="pc")
    app = create_app(s, start_worker=False, api_factory=lambda: None, download=None,
                     http_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    return app, TestClient(app, base_url="http://lib.test")


def test_source_or_search():
    assert finder.looks_like_source("Qwen/Qwen3-8B") and finder.looks_like_source("https://x.test/a.gguf")
    assert finder.looks_like_source("ollama:qwen3:8b") and finder.looks_like_source("civitai.com/models/1")
    assert not finder.looks_like_source("qwen coder") and not finder.looks_like_source("qwen3")


def test_search_every_source(tmp_path):
    app, c = app_with(tmp_path)
    page = c.get("/add?q=qwen3").text
    assert "Hugging Face didn" in page                                   # a failed source is reported, not fatal
    assert "Sharp XL" not in page                                         # Civitai only when picked
    civ = c.get("/add?q=qwen3&src=civitai").text
    assert "Sharp XL" in civ and "Hidden" not in civ                      # adult results are left out
    assert 'href="/add/ollama/qwen3"' in page and page.count('href="/add/ollama/qwen3"') == 1
    assert "Qwen3-8B-GGUF" in page and "ms%3AQwen/Qwen3-8B-GGUF" in page
    only = c.get("/api/search?q=qwen3&src=civitai").json()
    assert [r["source"] for r in only["results"]] == ["civitai"] and only["results"][0]["category"] == "image/checkpoints"
    # pasting a Hugging Face repo skips the search and opens its quant picker; other links fill the form
    r = c.get("/add?q=Qwen/Qwen3-8B-GGUF", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/explore/Qwen/Qwen3-8B-GGUF"
    form = c.get("/add?source=Qwen/Qwen3-8B-GGUF").text
    assert 'name="source" value="Qwen/Qwen3-8B-GGUF"' in form and '<option value="llm/general" selected>llm/general' in form
    # /discover supports the same multi-source search, labeled columns and direct-source redirects
    dpage = c.get("/discover?q=qwen3").text
    assert 'href="/add/ollama/qwen3"' in dpage and dpage.count('href="/add/ollama/qwen3"') == 1
    assert "Qwen3-8B-GGUF" in dpage and "Sharp XL" not in dpage
    assert 'data-sort-col="source"' in dpage and 'data-col-toggle="size"' in dpage
    assert "Sharp XL" in c.get("/discover?q=qwen3&src=civitai").text
    dr = c.get("/discover?q=Qwen/Qwen3-8B-GGUF", follow_redirects=False)
    assert dr.status_code == 303 and dr.headers["location"] == "/explore/Qwen/Qwen3-8B-GGUF"
    dr2 = c.get("/discover?q=civitai.com/models/11", follow_redirects=False)
    assert dr2.status_code == 303 and dr2.headers["location"] == "/add?source=civitai.com/models/11"


def test_ollama_falls_back_to_the_registry(tmp_path):
    def down(req: httpx.Request) -> httpx.Response:
        if req.url.host == "ollama.com":
            return httpx.Response(503)
        if "/library/qwen3/manifests/latest" in str(req.url):
            return httpx.Response(200, json={"layers": [{"mediaType": "application/vnd.ollama.image.model", "size": 5 * 10**9}]})
        return httpx.Response(404)
    http = httpx.Client(transport=httpx.MockTransport(down))
    assert [r["title"] for r in finder.ollama(http, "qwen3")] == ["qwen3"]      # search page down, exact name found
    try:
        finder.ollama(http, "nothing-here")
        raise AssertionError("expected the page error")
    except httpx.HTTPStatusError:
        pass
    s = Settings(root=tmp_path / "lib", db_path=tmp_path / "r.sqlite3")
    conn = db.connect(s.db_path)
    from modellocker import fit
    rows = finder.ollama_tags(conn, http, "qwen3", fit.DEFAULT)
    assert [r["tag"] for r in rows] == ["latest"] and db.kv_get(conn, "ollama-tags:qwen3") is None   # not cached


def test_ollama_tag_picker(tmp_path):
    app, c = app_with(tmp_path)
    page = c.get("/add/ollama/qwen3").text
    assert 'value="ollama:qwen3:8b"' in page and "235b" in page
    rows = finder.ollama_tags(app.state.conn, None, "qwen3", __import__("modellocker.fit", fromlist=["x"]).DEFAULT)
    assert [r["tag"] for r in rows][0] == "8b"                            # cached: no client needed the second time
    assert c.get("/add/ollama/..%2Fetc").status_code == 404


def test_watch_button(lib):  # noqa: F811
    c, s = lib["c"], lib["s"]
    page = c.get(f"/model/{lib['mid']}").text
    assert 'action="/watch"' in page and "Watch org" in page
    c.post("/watch", headers=SAME, data={"org": "org", "on": "1"})
    assert s.watch_authors == ["org"] and "Watching org" in c.get(f"/model/{lib['mid']}").text
    c.post("/watch", headers=SAME, data={"org": "org", "on": "0"})
    assert s.watch_authors == [] and db.kv_get(lib["conn"], "setting:MODELLOCKER_WATCH_AUTHORS") is None
    assert c.post("/watch", headers=SAME, data={"org": "a b/c"}).status_code == 400


def test_new_alias_form(lib):  # noqa: F811
    c, conn = lib["c"], lib["conn"]
    page = c.get("/aliases").text
    assert "New alias" in page and f'<option value="{lib["sharded"]}">Big-GGUF' in page
    r = c.post("/alias", headers=SAME, data={"name": "big-one", "revision_id": lib["sharded"], "next": "/aliases"},
               follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/aliases"
    assert conn.execute("SELECT revision_id FROM aliases WHERE name='big-one'").fetchone()[0] == lib["sharded"]
    r = c.post("/alias", headers=SAME, data={"name": "Bad Name!", "revision_id": lib["sharded"], "next": "/aliases"},
               follow_redirects=False)
    assert "error=" in r.headers["location"]
