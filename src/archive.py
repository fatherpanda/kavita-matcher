"""Archive inspection + atomic rewrite helpers. cbz/zip only."""
from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import zipfile
from typing import Optional

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")


def is_image(name: str) -> bool:
    return name.lower().endswith(IMAGE_EXTS)


def count_pages(archive_path: str) -> Optional[int]:
    """Image entry count for cbz/zip; None for cbr or unreadable archives."""
    ext = os.path.splitext(archive_path)[1].lower()
    if ext == ".cbr":
        return None
    try:
        with zipfile.ZipFile(archive_path) as zf:
            return sum(1 for n in zf.namelist() if is_image(n) and not n.endswith("/"))
    except (zipfile.BadZipFile, OSError):
        return None


def list_entries(archive_path: str) -> list:
    with zipfile.ZipFile(archive_path) as zf:
        return zf.namelist()


def read_comicinfo(archive_path: str) -> Optional[bytes]:
    """Return existing ComicInfo.xml bytes from archive root, if any."""
    try:
        with zipfile.ZipFile(archive_path) as zf:
            for name in zf.namelist():
                if name.lower() == "comicinfo.xml" or name.lower().endswith("/comicinfo.xml"):
                    # prefer root-level
                    if "/" not in name:
                        return zf.read(name)
            return None
    except (zipfile.BadZipFile, OSError):
        return None


def rewrite_archive(
    archive_path: str,
    new_comicinfo: bytes,
    backup_dir: Optional[str] = None,
    existing_comicinfo: Optional[bytes] = None,
) -> None:
    """Atomically replace ComicInfo.xml inside a zip archive.

    - temp file in same directory, then os.replace
    - verifies new archive opens and image entries are unchanged
    - copies original to backup_dir first when given
    """
    if not zipfile.is_zipfile(archive_path):
        raise ValueError(f"not a zip/cbz archive: {archive_path}")

    with zipfile.ZipFile(archive_path) as zf:
        before_images = sorted(n for n in zf.namelist() if is_image(n))
        before_count = len(before_images)
        infos = zf.infolist()
        blobs = {i.filename: zf.read(i.filename) for i in infos}

    if backup_dir:
        os.makedirs(backup_dir, exist_ok=True)
        base_name = os.path.basename(archive_path)
        dest = os.path.join(backup_dir, base_name)
        if os.path.exists(dest):
            # same basename already backed up (different source folder):
            # add a stable hash of the source path so nothing is overwritten
            stem, ext = os.path.splitext(base_name)
            digest = hashlib.sha1(os.path.abspath(archive_path).encode("utf-8")).hexdigest()[:8]
            dest = os.path.join(backup_dir, f"{stem}.{digest}{ext}")
        shutil.copy2(archive_path, dest)

    # build new archive
    directory = os.path.dirname(os.path.abspath(archive_path))
    fd, tmp_path = tempfile.mkstemp(suffix=".zip.tmp", dir=directory)
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as out:
            for info in infos:
                data = blobs[info.filename]
                if info.filename.lower() == "comicinfo.xml" and "/" not in info.filename:
                    data = new_comicinfo
                out.writestr(info, data)
            # if no root-level ComicInfo existed, add one
            if not any(i.filename.lower() == "comicinfo.xml" and "/" not in i.filename for i in infos):
                out.writestr("ComicInfo.xml", new_comicinfo)

        # verify
        with zipfile.ZipFile(tmp_path) as check:
            after_images = sorted(n for n in check.namelist() if is_image(n))
            if after_images != before_images or len(after_images) != before_count:
                raise RuntimeError("page order/count changed during rewrite; aborting")
            check.testzip()
        os.replace(tmp_path, archive_path)
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


def file_snapshot(path: str) -> dict:
    st = os.stat(path)
    return {"size": st.st_size, "mtime": st.st_mtime}


def snapshot_matches(path: str, snap: dict) -> bool:
    try:
        cur = file_snapshot(path)
    except OSError:
        return False
    return cur["size"] == snap["size"] and abs(cur["mtime"] - snap["mtime"]) < 1e-6