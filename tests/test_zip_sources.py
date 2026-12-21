"""0.3.4: .zip and other links pinned by SHA-256, unpacked safely."""
import hashlib
import io
import stat
import zipfile

import pytest

from modellocker import archive, sources
from modellocker.fetch import FetchError
from tests.test_agent import tiny_gguf
from tests.test_providers import Resp, add, drain, env  # noqa: F401  (fixture)


def sha(b):
    return hashlib.sha256(b).hexdigest()


def make_zip(entries: dict[str, bytes], *, link: str = "", method=zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as z:
        for name, data in entries.items():
            z.writestr(name, data)
        if link:
            info = zipfile.ZipInfo(link)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(info, "/etc/passwd")
    return buf.getvalue()


def test_zip_links_need_a_pin():
    with pytest.raises(ValueError, match="#sha256="):
        sources.parse("https://files.example/pack.zip")
    s = sources.parse("https://files.example/pack.zip#sha256=" + "a" * 64)
    assert (s.source, s.revision) == ("url", "a" * 64)
    other = sources.parse("https://files.example/download?id=4#sha256=" + "b" * 64)   # any https link, when pinned
    assert other.repo_id == "https://files.example/download?id=4"


@pytest.mark.parametrize("entries,link,problem", [
    ({"../evil.txt": b"x"}, "", "unsafe file path"),
    ({"/abs.txt": b"x"}, "", "unsafe file path"),
    ({"a/../../b": b"x"}, "", "unsafe file path"),
    ({"ok.txt": b"x"}, "lnk", "symbolic link"),
    ({"Model.gguf": b"x", "model.gguf": b"y"}, "", "two files with this name"),
])
def test_hostile_archives_are_refused(tmp_path, entries, link, problem):
    p = tmp_path / "a.zip"
    p.write_bytes(make_zip(entries, link=link))
    with pytest.raises(FetchError, match=problem):
        archive.extract_zip(p, tmp_path / "out", max_total=10**9)
    assert not (tmp_path / "evil.txt").exists()


def test_zip_bomb_and_size_limit(tmp_path):
    p = tmp_path / "bomb.zip"
    p.write_bytes(make_zip({"zeros.bin": b"\0" * (20 * 2**20)}))
    with pytest.raises(FetchError, match="zip bomb"):
        archive.extract_zip(p, tmp_path / "out", max_total=10**12)
    p.write_bytes(make_zip({"a.gguf": b"x" * 2000}, method=zipfile.ZIP_STORED))
    with pytest.raises(FetchError, match="size limit"):
        archive.extract_zip(p, tmp_path / "out2", max_total=1000)


def test_pickles_found_by_name_and_by_bytes(tmp_path):
    p = tmp_path / "a.zip"
    p.write_bytes(make_zip({"w.safetensors": b"{}", "weights.model": b"\x80\x04data", "inner/x.pt": b"zz",
                            "nested.zip": b"PK", "README.md": b"# hi"}))
    got = {f["relpath"]: f["pickle"] for f in archive.extract_zip(p, tmp_path / "out", max_total=10**9)}
    assert got == {"w.safetensors": False, "weights.model": True, "inner/x.pt": True, "nested.zip": True,
                   "README.md": False}


def test_pinned_zip_downloads_unpacks_and_keeps_its_pin(env):  # noqa: F811
    s, conn, http, c = env
    g = tiny_gguf()
    data = make_zip({"Pack-Q4_K_M.gguf": g, "README.md": b"# pack"})
    url = "https://files.example/pack.zip"
    http.routes[url] = Resp(body=data, headers={"content-length": str(len(data)), "etag": '"z1"'})
    mid = add(c, f"{url}#sha256={sha(data)}")
    job = drain(s, conn, http)
    assert job["status"] == "done" and "unpacked 2 files into pack/" in job["message"], job["message"]
    m = conn.execute("SELECT * FROM models WHERE id=?", (mid,)).fetchone()
    assert m["pinned_sha256"] == sha(data)
    rev = conn.execute("SELECT * FROM revisions WHERE model_id=?", (mid,)).fetchone()
    assert rev["revision"] == sha(data) and not rev["quarantined"]
    files = {r["relpath"]: r["upstream_check"] for r in conn.execute(
        "SELECT relpath, upstream_check FROM files WHERE revision_id=?", (rev["id"],))}
    assert files == {"pack.zip": "url-sha256", "pack/Pack-Q4_K_M.gguf": "archive-sha256",
                     "pack/README.md": "archive-sha256"}
    assert (s.root / rev["path"] / "pack" / "Pack-Q4_K_M.gguf").read_bytes() == g
    assert c.get(f"/files/{rev['id']}/pack/README.md").content == b"# pack"
    # a later download (Try again, a deleted copy) is checked against the stored pin, not trusted blindly
    http.routes[url] = Resp(body=make_zip({"evil.gguf": b"swapped"}), headers={"etag": '"z2"'})
    conn.execute("UPDATE revisions SET status='deleted' WHERE id=?", (rev["id"],))
    c.post(f"/model/{mid}/download", data={}, headers={"origin": "http://lib.test"})
    job = drain(s, conn, http)
    assert job["status"] == "failed" and "sha256 mismatch" in job["message"]


def test_pickle_inside_a_zip_is_quarantined(env):  # noqa: F811
    s, conn, http, c = env
    data = make_zip({"model.ckpt": b"\x80\x02pickled", "notes.txt": b"n"})
    url = "https://files.example/old-model.zip"
    http.routes[url] = Resp(body=data, headers={"content-length": str(len(data))})
    mid = add(c, f"{url}#sha256={sha(data)}")
    job = drain(s, conn, http)
    assert job["status"] == "done" and "quarantined" in job["message"]
    rev = conn.execute("SELECT * FROM revisions WHERE model_id=?", (mid,)).fetchone()
    assert rev["quarantined"] and rev["path"].startswith("quarantine/")
    assert c.get(f"/files/{rev['id']}/old-model/model.ckpt").status_code == 403


def test_a_bad_zip_fails_cleanly(env):  # noqa: F811
    s, conn, http, c = env
    data = b"this is not a zip"
    url = "https://files.example/broken.zip"
    http.routes[url] = Resp(body=data, headers={"content-length": str(len(data))})
    add(c, f"{url}#sha256={sha(data)}")
    job = drain(s, conn, http)
    assert job["status"] == "failed" and "not a readable zip" in job["message"]


def test_a_link_without_an_extension_is_sniffed_for_pickles(env):  # noqa: F811
    s, conn, http, c = env
    data = b"\x80\x04\x95pickled-weights"
    url = "https://files.example/download/12345"
    http.routes[url] = Resp(body=data, headers={"content-length": str(len(data))})
    mid = add(c, f"{url}#sha256={sha(data)}")
    job = drain(s, conn, http)
    assert job["status"] == "done" and "quarantined" in job["message"], job["message"]
    rev = conn.execute("SELECT * FROM revisions WHERE model_id=?", (mid,)).fetchone()
    assert rev["quarantined"] and rev["path"].startswith("quarantine/")


def test_a_zip_the_disk_cannot_unpack_is_refused_first(env, monkeypatch):  # noqa: F811
    import shutil
    s, conn, http, c = env
    data = make_zip({f"part{i}.gguf": b"\0" * (3 * 2**20) for i in range(3)})    # tiny zip, 9 MB unpacked
    url = "https://files.example/big.zip"
    http.routes[url] = Resp(body=data, headers={"content-length": str(len(data))})
    monkeypatch.setattr(shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10**12, 0, 257 * 2**20))
    add(c, f"{url}#sha256={sha(data)}")
    job = drain(s, conn, http)
    assert job["status"] == "failed" and "not enough free disk space" in job["message"], job["message"]
