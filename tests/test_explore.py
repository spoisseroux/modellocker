import hashlib
from types import SimpleNamespace

from fastapi.testclient import TestClient

from modellocker import db, explore, fit
from modellocker.config import Settings
from modellocker.web import create_app
from tests.test_agent import tiny_gguf

GB = 10**9


def sib(name, size):
    return SimpleNamespace(rfilename=name, size=size, blob_id="b", lfs=None)


class Api:
    def __init__(self):
        self.calls = []

    def list_models(self, **kw):
        self.calls.append(kw)
        return [SimpleNamespace(id="unsloth/Coder-9B-GGUF", downloads=1200, likes=40, pipeline_tag="text-generation",
                                last_modified="2026-12-01T00:00:00", gated=False, tags=["gguf"]),
                SimpleNamespace(id="org/Pic", downloads=5, likes=1, pipeline_tag="text-to-image",
                                last_modified="2026-11-01", gated=True, tags=["lora"])]

    def model_info(self, repo, files_metadata=False, token=None, **kw):
        return SimpleNamespace(id=repo, sha="c" * 40, pipeline_tag="text-generation", tags=["gguf"], downloads=9, likes=1,
                               gated=False, card_data={"license": "apache-2.0"}, siblings=[
                                   sib("README.md", 900), sib("Coder-9B-Q4_K_M.gguf", int(5.6 * GB)),
                                   sib("Coder-9B-Q8_0.gguf", int(9.8 * GB)), sib("Coder-9B-BF16-00001-of-00002.gguf", 9 * GB),
                                   sib("Coder-9B-BF16-00002-of-00002.gguf", 9 * GB),
                                   sib("mmproj-F16.gguf", 900_000_000), sib("mmproj-F32.gguf", 1_800_000_000)])


class Resp:
    def __init__(self, status, content):
        self.status_code, self.content = status, content


class Http:
    def __init__(self, data):
        self.data, self.ranges = data, []

    def get(self, url, headers=None, **kw):
        start, end = map(int, headers["Range"].removeprefix("bytes=").split("-"))
        self.ranges.append((url, start, end))
        return Resp(206, self.data[start:end + 1])


def test_variants_group_shards_and_pick_best_fit():
    d = explore.repo_variants(Api().model_info("x/y").siblings, "llm/coding", fit.Runner("pc", 12.8, 64))
    by = {v["label"]: v for v in d["variants"]}
    assert set(by) == {"Q4_K_M", "Q8_0", "BF16"}
    assert by["BF16"]["shards"] == 2 and by["BF16"]["size"] == 18 * GB and by["BF16"]["level"] == "offload"
    assert by["Q8_0"]["level"] == "gpu" and by["Q8_0"]["recommended"] and not by["Q4_K_M"]["recommended"]
    assert d["projectors"][0]["file"] == "mmproj-F16.gguf"          # F16 projector preferred
    assert explore.include_patterns(by["BF16"]["files"], "mmproj-F16.gguf") == \
        "Coder-9B-BF16-00001-of-00002.gguf, Coder-9B-BF16-00002-of-00002.gguf, mmproj-F16.gguf"


def test_guess_category():
    assert explore.guess_category("unsloth/Qwen3-Coder-30B-GGUF", "text-generation", []) == "llm/coding"
    assert explore.guess_category("x/flux-lora", "text-to-image", ["lora"]) == "image/loras"
    assert explore.guess_category("x/whisper", "automatic-speech-recognition", []) == "audio/speech-to-text"
    assert explore.guess_category("x/thing", None, ["gguf"]) == "llm/general"
    assert explore.guess_category("x/thing", "weird", []) == "other"


def test_peek_reads_header_over_ranges_and_caches(tmp_path):
    conn = db.connect(tmp_path / "r.sqlite3")
    data = tiny_gguf() + b"\0" * 5000
    http = Http(data)
    out = explore.peek(conn, http, "o/r", "c" * 40, "m.gguf")
    assert out["architecture"] == "gemma4" and out["file_type"] == "Q5_K_M" and out["chat_template"] is True
    assert http.ranges[0][0] == "https://huggingface.co/o/r/resolve/" + "c" * 40 + "/m.gguf"
    n = len(http.ranges)
    assert explore.peek(conn, http, "o/r", "c" * 40, "m.gguf")["architecture"] == "gemma4" and len(http.ranges) == n
    assert "error" in explore.peek(conn, Http(b"nope" * 10), "o/r", "c" * 40, "bad.gguf")


def test_explore_pages_and_add_pins_commit(tmp_path):
    s = Settings(root=tmp_path / "lib", db_path=tmp_path / "d" / "r.sqlite3", runner_name="pc")
    api = Api()
    app = create_app(s, start_worker=False, api_factory=lambda: api, download=None,
                     http_factory=lambda: Http(tiny_gguf() + b"\0" * 100))
    c = TestClient(app, base_url="http://lib.test")
    page = c.get("/explore?q=coder").text                     # Explore is now the search on Add
    assert "Coder-9B-GGUF" in page and api.calls[-1]["search"] == "coder" and 'href="/explore/unsloth/Coder-9B-GGUF"' in page
    page = c.get("/explore/unsloth/Coder-9B-GGUF").text
    assert "Q8_0" in page and "best fit" in page and "gemma4" in page and "llm/coding" in page
    r = c.post("/add", data={"source": "huggingface.co/unsloth/Coder-9B-GGUF/tree/" + "c" * 40, "category": "llm/coding",
                             "include_patterns": "Coder-9B-Q8_0.gguf", "projector": "mmproj-F16.gguf", "download_now": "1"},
               headers={"origin": "http://lib.test"}, follow_redirects=False)
    assert r.status_code == 303
    conn = app.state.conn
    m = conn.execute("SELECT * FROM models").fetchone()
    assert m["include_patterns"] == "Coder-9B-Q8_0.gguf, mmproj-F16.gguf"
    assert conn.execute("SELECT requested_revision FROM jobs").fetchone()[0] == "c" * 40
    assert "in library" in c.get("/add?q=coder&src=hf").text


def test_discover_nav_browse_and_filters(tmp_path):
    s = Settings(root=tmp_path / "lib", db_path=tmp_path / "d" / "r.sqlite3", runner_name="pc")
    api = Api()
    app = create_app(s, start_worker=False, api_factory=lambda: api, download=None,
                     http_factory=lambda: Http(tiny_gguf() + b"\0" * 100))
    c = TestClient(app, base_url="http://lib.test")

    # Empty /discover makes no outbound API calls and shows the sidebar link directly under Library
    empty_resp = c.get("/discover")
    assert empty_resp.headers.get("cache-control") == "no-cache"
    empty = empty_resp.text
    assert api.calls == []
    assert empty.index('href="/"') < empty.index('href="/discover"') < empty.index('href="/import"')
    assert '<a href="/discover" class="on" data-keep-state="discover">' in empty
    assert '<a href="/discovered" class="on">' not in empty

    # /discovered (labelled "Watching") stays distinct from /discover
    disc = c.get("/discovered").text
    assert '<a href="/discovered" class="on">' in disc and "<h1>Watching</h1>" in disc
    assert '<a href="/discover" class="on"' not in disc

    # Browsing trending/popular on Hugging Face and applying sort + GGUF filters
    browsed = c.get("/discover?src=hf&sort=downloads&browse=1").text
    assert "Coder-9B-GGUF" in browsed and 'data-sort-col="likes"' in browsed
    assert 'data-col="likes" data-sort-val="40" class="sub num">40</td>' in browsed
    assert 'data-col-toggle="updated"' in browsed and 'data-col="updated" data-sort-val="2026-12-01T00:00:00" class="sub num" title="2026-12-01">' in browsed
    assert "days ago" in browsed or "today" in browsed or "yesterday" in browsed or "months ago" in browsed
    assert api.calls[-1]["sort"] == "downloads" and "search" not in api.calls[-1]

    filtered = c.get("/discover?q=coder&src=hf&sort=likes&gguf=1").text
    assert "Coder-9B-GGUF" in filtered
    assert api.calls[-1]["search"] == "coder" and api.calls[-1]["sort"] == "likes" and api.calls[-1]["filter"] == "gguf"

    # Exploring a repo highlights Discover in the sidebar and links back to Discover
    repo_page = c.get("/explore/unsloth/Coder-9B-GGUF").text
    assert '<a href="/discover" class="on" data-keep-state="discover">' in repo_page
    assert 'href="/discover?src=hf&amp;q=Coder-9B-GGUF"' in repo_page or 'href="/discover?src=hf&q=Coder-9B-GGUF"' in repo_page


def test_discover_gpu_dropdown_fit_filter_and_capabilities(tmp_path):
    from modellocker import machines as machinesmod
    s = Settings(root=tmp_path / "lib", db_path=tmp_path / "d" / "r.sqlite3", runner_name="bigbox",
                 runner_vram_gb=24, runner_ram_gb=64)

    class MultiSizeApi(Api):
        def list_models(self, **kw):
            self.calls.append(kw)
            return [
                SimpleNamespace(id="unsloth/Small-8B-Instruct-GGUF", downloads=5000, likes=120,
                                pipeline_tag="text-generation", last_modified="2026-12-20T12:00:00+00:00",
                                gated=False, tags=["gguf", "conversational", "reasoning"],
                                gguf={"total": 8_000_000_000, "chat_template": "<tools><tool_call></tool_call>"}),
                SimpleNamespace(id="unsloth/Huge-70B-GGUF", downloads=9000, likes=300,
                                pipeline_tag="text-generation", last_modified="2026-12-19T12:00:00+00:00",
                                gated=False, tags=["gguf"],
                                gguf={"total": 70_000_000_000}),
                SimpleNamespace(id="Qwen/Qwen3-14B", downloads=4000, likes=80,
                                pipeline_tag="image-text-to-text", last_modified="2026-12-18T12:00:00+00:00",
                                gated=False, tags=["vision"],
                                safetensors={"parameters": {"BF16": 14_000_000_000}}),
            ]

    app = create_app(s, start_worker=False, api_factory=MultiSizeApi, download=None,
                     http_factory=lambda: Http(tiny_gguf() + b"\0" * 100))
    machinesmod.save(app.state.conn, "smallbox", 11.8, 16.5, gpu="GTX 1080 Ti")
    c = TestClient(app, base_url="http://lib.test")

    # Size and capability helpers
    sz_gguf, est = explore.estimate_size("x/y", gguf={"total": 10_000_000_000})
    assert est and 6_000_000_000 <= sz_gguf <= 6_500_000_000
    sz_st, _ = explore.estimate_size("x/y", safetensors={"parameters": {"BF16": 8_000_000_000, "FP8": 2_000_000_000}})
    assert sz_st == 18_000_000_000

    # Dropdown lists registered cards; filtering to smallbox (11.8 GB) keeps 8B GGUF and hides 70B GGUF & 28 GB BF16
    page = c.get("/discover?src=hf&browse=1&machine=smallbox").text
    assert "GTX 1080 Ti (11.8 GB) — smallbox" in page and "24 GB GPU — bigbox" in page
    assert "Small-8B-Instruct-GGUF" in page
    assert "Huge-70B-GGUF" not in page and "Qwen3-14B" not in page
    assert "1 of 3 results fit on" in page
    # Capability color-dot tags rendered for Small-8B, with sortable header and filter bar hooks
    assert "cap-tag cap-tools" in page and "cap-tag cap-reasoning" in page and "cap-tag cap-gguf" in page
    assert 'data-sort-col="capabilities" data-sort-type="caps"' in page and 'data-cap-filters' in page

    # No card filter selected: shows all models with fleet-aware fit badges across registered cards
    fleet_page = c.get("/discover?src=hf&browse=1").text
    assert "All models (no card filter)" in fleet_page
    assert "2/2 machines" in fleet_page and "all 2 registered machines" in fleet_page and "With RAM" in fleet_page
    assert "bigbox: GPU" in fleet_page and "smallbox: GPU" in fleet_page

    # fit=all shows all models with fit badges for smallbox
    all_page = c.get("/discover?src=hf&browse=1&machine=smallbox&fit=all").text
    assert "Small-8B-Instruct-GGUF" in all_page and "Huge-70B-GGUF" in all_page and "Qwen3-14B" in all_page
    assert "cap-tag cap-vision" in all_page and "Too big" in all_page


def test_agent_finds_inspects_and_adds_a_quant(tmp_path):
    from modellocker import agent
    from tests.test_agent import rpc
    s = Settings(root=tmp_path / "lib", db_path=tmp_path / "d" / "r.sqlite3", runner_name="pc", anon_scopes=["read"])
    app = create_app(s, start_worker=False, api_factory=Api, download=None,
                     http_factory=lambda: Http(tiny_gguf() + b"\0" * 100))
    c = TestClient(app, base_url="http://lib.test")
    conn = app.state.conn

    def tool(name, args, key=None):
        return rpc(c, "tools/call", {"name": name, "arguments": args}, key=key).json()["result"]
    import json
    hits = json.loads(tool("search_huggingface", {"query": "coder"})["content"][0]["text"])
    assert hits[0]["id"] == "unsloth/Coder-9B-GGUF"
    d = tool("inspect_huggingface_repo", {"repo": "unsloth/Coder-9B-GGUF", "peek_file": "Coder-9B-Q8_0.gguf"})["structuredContent"]
    best = next(v for v in d["variants"] if v["recommended"])
    assert best["label"] == "Q8_0" and d["peek"]["architecture"] == "gemma4"
    assert tool("add_model", {"source": "unsloth/Coder-9B-GGUF", "files": best["files"]})["isError"]   # anonymous: read only
    key = agent.create_key(conn, "bot", ["read", "queue"])
    out = tool("add_model", {"source": "unsloth/Coder-9B-GGUF", "files": best["files"] + ["mmproj-F16.gguf"]}, key)
    out = out["structuredContent"]
    m = conn.execute("SELECT * FROM models WHERE id=?", (out["model_id"],)).fetchone()
    assert out["category"] == "llm/coding" and out["job_id"] and m["include_patterns"] == "Coder-9B-Q8_0.gguf, mmproj-F16.gguf"
