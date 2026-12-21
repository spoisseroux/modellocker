"""Where revisions live: several local locations (a fast NVMe for what you use, a big disk for the rest), and an
optional off-site copy in S3-compatible storage (AWS, Backblaze B2, Cloudflare R2, Wasabi, MinIO...).

Moves and restores copy into a temporary folder on the destination, hash every file against the registry, and
only then switch the registry over and remove the old copy.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from . import db
from .config import Settings
from .fetch import FetchError, make_readonly, remove_tree, sha256_file


def usage_by_location(settings: Settings, conn) -> list[dict]:
    out = []
    sizes = {r["location"] or "main": r["size"] for r in conn.execute(
        "SELECT COALESCE(location,'') AS location, COALESCE(SUM(size),0) AS size FROM revisions "
        "WHERE status='present' GROUP BY COALESCE(location,'')")}
    for name, root in settings.all_locations().items():
        try:
            du = shutil.disk_usage(root)
            total, free = du.total, du.free
        except OSError:
            total = free = 0
        out.append({"name": name, "path": str(root), "used": sizes.get(name, 0), "disk_total": total, "disk_free": free,
                    "default": name == (settings.default_location if settings.default_location in settings.all_locations()
                                        else "main")})
    return out


def _rev(conn, rev_id: int):
    rev = conn.execute("SELECT r.*, m.key FROM revisions r JOIN models m ON m.id=r.model_id WHERE r.id=?", (rev_id,)).fetchone()
    if rev is None:
        raise FetchError("revision not found")
    return rev


def _files(conn, rev_id: int) -> list:
    return conn.execute("SELECT * FROM files WHERE revision_id=? ORDER BY relpath", (rev_id,)).fetchall()


def move_revision(settings: Settings, conn, rev_id: int, location: str) -> str:
    rev = _rev(conn, rev_id)
    if rev["status"] != "present":
        raise FetchError("only a present revision can be moved")
    if location not in settings.all_locations():
        raise FetchError(f"unknown location {location!r}")
    current = rev["location"] or "main"
    if current == location:
        return f"already on {location}"
    src = settings.rev_dir(rev)
    dest_root = settings.loc_root(location)
    dest = dest_root / rev["path"]
    if dest.exists():
        raise FetchError(f"{dest} already exists")
    tmp = dest_root / "staging" / f"move-{rev_id}"
    if tmp.exists():
        remove_tree(tmp)
    tmp.mkdir(parents=True)
    for f in _files(conn, rev_id):
        target = tmp / f["relpath"]
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src / f["relpath"], target)
        if sha256_file(target) != f["sha256"]:
            remove_tree(tmp)
            raise FetchError(f"{f['relpath']}: copy does not match its SHA-256; the original stays where it is")
    copied = False
    for name in ("modellocker-manifest.json", "ai-library-manifest.json"):     # older revisions carry the old name
        if (src / name).exists():
            shutil.copyfile(src / name, tmp / name)
            copied = True
    if not copied:
        (tmp / "modellocker-manifest.json").write_text(json.dumps(db.revision_manifest(conn, rev_id), indent=2),
                                                       encoding="utf-8")
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.rename(tmp, dest)
    make_readonly(dest)
    conn.execute("UPDATE revisions SET location=? WHERE id=?", ("" if location == "main" else location, rev_id))
    remove_tree(src)
    db.event(conn, "moved", f"{rev['key']}@{rev['revision'][:12]}: {current} -> {location}", rev["model_id"])
    return f"moved to {location} ({rev['size'] / 1e9:.2f} GB, every file re-hashed)"


# ---------- S3 ----------

class S3Store:
    """The few S3 calls we need. boto3 is imported only when S3 is configured."""

    def __init__(self, settings: Settings):
        if not settings.s3_url:
            raise FetchError("S3 is not configured (MODELLOCKER_S3_URL)")
        u = urlparse(settings.s3_url)
        if u.scheme != "s3" or not u.netloc:
            raise FetchError("MODELLOCKER_S3_URL must look like s3://bucket/prefix")
        try:
            import boto3
        except ImportError as exc:  # pragma: no cover
            raise FetchError("boto3 is not installed; S3 needs the image built with it") from exc
        self.bucket, self.prefix = u.netloc, u.path.strip("/")
        self.client = boto3.client("s3", endpoint_url=settings.s3_endpoint or None, region_name=settings.s3_region or None)

    def key(self, rel: str) -> str:
        return f"{self.prefix}/{rel}" if self.prefix else rel

    def target(self, rel: str) -> str:
        return f"s3://{self.bucket}/{self.key(rel)}"

    def head(self, rel: str) -> dict | None:
        try:
            r = self.client.head_object(Bucket=self.bucket, Key=self.key(rel))
        except Exception:  # noqa: BLE001 - missing or no access
            return None
        return {"size": r.get("ContentLength"), "sha256": (r.get("Metadata") or {}).get("sha256", "")}

    def upload(self, path: Path, rel: str, sha256: str) -> None:
        self.client.upload_file(str(path), self.bucket, self.key(rel), ExtraArgs={"Metadata": {"sha256": sha256}})

    def download(self, rel: str, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.client.download_file(self.bucket, self.key(rel), str(path))


store_factory: Callable[[Settings], Any] = S3Store       # tests swap in a fake


def backup_revision(settings: Settings, conn, rev_id: int) -> str:
    rev = _rev(conn, rev_id)
    if rev["status"] != "present":
        raise FetchError("only a present revision can be backed up")
    store = store_factory(settings)
    src = settings.rev_dir(rev)
    sent = skipped = total = 0
    for f in _files(conn, rev_id):
        rel = f"{rev['path']}/{f['relpath']}"
        have = store.head(rel)
        if have and have["size"] == f["size"] and have["sha256"] == f["sha256"]:
            skipped += 1
            continue
        if sha256_file(src / f["relpath"]) != f["sha256"]:
            raise FetchError(f"{f['relpath']} no longer matches its SHA-256 locally; not uploading a damaged file")
        store.upload(src / f["relpath"], rel, f["sha256"])
        sent += 1
        total += f["size"]
    manifest = {**db.revision_manifest(conn, rev_id), "path": rev["path"]}
    tmp = settings.root / "staging" / f"backup-{rev_id}.json"
    tmp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    store.upload(tmp, f"{rev['path']}/modellocker-manifest.json", sha256_file(tmp))
    tmp.unlink()
    conn.execute("INSERT INTO backups(revision_id, target, bytes, at) VALUES (?,?,?,?) ON CONFLICT(revision_id, target) "
                 "DO UPDATE SET bytes=excluded.bytes, at=excluded.at", (rev_id, store.target(rev["path"]), rev["size"], db.now()))
    db.event(conn, "backup", f"{rev['key']}@{rev['revision'][:12]} -> {store.target(rev['path'])}", rev["model_id"])
    return f"backed up: {sent} files sent ({total / 1e9:.2f} GB), {skipped} already there"


def restore_revision(settings: Settings, conn, rev_id: int) -> str:
    """Bring a revision back from S3: after local damage (status corrupt) or after its local copy was deleted."""
    rev = _rev(conn, rev_id)
    if not conn.execute("SELECT 1 FROM backups WHERE revision_id=?", (rev_id,)).fetchone():
        raise FetchError("this revision has no off-site copy")
    store = store_factory(settings)
    dest = settings.rev_dir(rev)
    tmp = settings.loc_root(rev["location"]) / "staging" / f"restore-{rev_id}"
    if tmp.exists():
        remove_tree(tmp)
    for f in _files(conn, rev_id):
        target = tmp / f["relpath"]
        store.download(f"{rev['path']}/{f['relpath']}", target)
        if sha256_file(target) != f["sha256"]:
            remove_tree(tmp)
            raise FetchError(f"{f['relpath']}: the off-site copy does not match its SHA-256")
    # the folder's manifest is what `rebuild` reads: write it from the registry (S3 only kept a copy of it)
    (tmp / "modellocker-manifest.json").write_text(json.dumps(db.revision_manifest(conn, rev_id), indent=2), encoding="utf-8")
    if dest.exists():
        remove_tree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.rename(tmp, dest)
    make_readonly(dest)
    conn.execute("UPDATE revisions SET status='present', last_verified=? WHERE id=?", (db.now(), rev_id))
    db.event(conn, "restored", f"{rev['key']}@{rev['revision'][:12]} from {settings.s3_url}", rev["model_id"])
    return f"restored {rev['size'] / 1e9:.2f} GB from the off-site copy, every file re-hashed"
