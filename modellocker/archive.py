"""Unpack a downloaded .zip safely. The archive's SHA-256 is checked before this runs; this guards against what a
correct-but-hostile archive can still do: write outside its folder, plant links, or expand to fill the disk.

Nothing in the archive is ever run or loaded. Files that would be unpickled when loaded (by name, or by their
first bytes) are reported, so the revision is quarantined like any other pickle download."""
from __future__ import annotations

import hashlib
import stat
import zipfile
from pathlib import Path, PurePosixPath

from .fetch import PICKLE_EXT, FetchError, safe_relpath

MAX_MEMBERS = 10_000
MAX_RATIO = 100                       # uncompressed / compressed, per file: a higher ratio is a zip bomb
NESTED = {".zip", ".tar", ".gz", ".tgz", ".7z", ".rar", ".xz", ".bz2", ".zst"}
PICKLE_MAGIC = (b"\x80\x02", b"\x80\x03", b"\x80\x04", b"\x80\x05")
ZIP_MAGIC = b"PK\x03\x04"             # a PyTorch .pt saved with zip serialization holds data.pkl inside


def looks_like_pickle(name: str, head: bytes) -> bool:
    """True when loading this file could unpickle it: a pickle extension, pickle bytes, or a torch zip file."""
    if PurePosixPath(name).suffix.lower() in PICKLE_EXT | NESTED:
        return True
    return head.startswith(PICKLE_MAGIC) or (head.startswith(ZIP_MAGIC) and
                                             PurePosixPath(name).suffix.lower() not in (".safetensors", ".gguf"))


def _check_members(infos: list[zipfile.ZipInfo], max_total: int) -> list[zipfile.ZipInfo]:
    if len(infos) > MAX_MEMBERS:
        raise FetchError(f"the archive holds {len(infos)} entries, more than {MAX_MEMBERS}: not unpacked")
    seen: set[str] = set()
    total = 0
    files = []
    for info in infos:
        name = info.filename
        if info.flag_bits & 0x1:
            raise FetchError(f"{name}: encrypted entries aren't unpacked")
        mode = (info.external_attr >> 16) & 0xFFFF
        if stat.S_ISLNK(mode):
            raise FetchError(f"{name}: the archive holds a symbolic link, which could point outside it")
        if info.is_dir():
            safe_relpath(name.rstrip("/"))
            continue
        rel = safe_relpath(name)
        key = rel.lower()                                       # Foo.bin and foo.bin collide on Windows and macOS
        if key in seen:
            raise FetchError(f"{name}: the archive holds two files with this name")
        seen.add(key)
        if info.file_size > max(1, info.compress_size) * MAX_RATIO and info.file_size > 10 * 2**20:
            raise FetchError(f"{name}: expands {info.file_size // max(1, info.compress_size)}x, which looks like "
                             "a zip bomb: not unpacked")
        total += info.file_size
        if total > max_total:
            raise FetchError(f"the archive unpacks to more than {max_total / 1e9:.2f} GB, more than the archive "
                             "size limit leaves room for: not unpacked")
        files.append(info)
    return files


def unpacked_size(path: Path) -> int:
    """What the archive's headers say it unpacks to (extract_zip stops a file that writes more than its header)."""
    try:
        with zipfile.ZipFile(path) as zf:
            return sum(i.file_size for i in zf.infolist() if not i.is_dir())
    except zipfile.BadZipFile as exc:
        raise FetchError(f"{path.name} is not a readable zip file ({exc})") from exc


def extract_zip(path: Path, dest: Path, *, max_total: int) -> list[dict]:
    """Unpack `path` into `dest` (which must not exist yet). -> [{relpath, size, sha256, pickle}] for each file."""
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise FetchError(f"{path.name} is not a readable zip file ({exc})") from exc
    out = []
    with zf:
        files = _check_members(zf.infolist(), max_total)
        dest.mkdir(parents=True)
        root = dest.resolve()
        for info in files:
            rel = safe_relpath(info.filename)
            target = (dest / rel).resolve()
            if root not in target.parents:
                raise FetchError(f"{info.filename}: would unpack outside its folder")
            target.parent.mkdir(parents=True, exist_ok=True)
            h, size, head = hashlib.sha256(), 0, b""
            with zf.open(info) as src, open(target, "xb") as f:
                while chunk := src.read(8 * 1024 * 1024):
                    size += len(chunk)
                    if size > info.file_size:                   # the header lied about the size
                        raise FetchError(f"{info.filename}: larger than the archive says")
                    if not head:
                        head = chunk[:8]
                    h.update(chunk)
                    f.write(chunk)
            out.append({"relpath": rel, "size": size, "sha256": h.hexdigest(),
                        "pickle": looks_like_pickle(rel, head)})
    return out
