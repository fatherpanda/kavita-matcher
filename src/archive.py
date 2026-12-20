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

    Safety:
    - copies the original to backup_dir first when given (hash suffix on
      basename collision)
    - temp file in the same directory, then os.replace (atomic)
    - streams entries one at a time (never loads the whole archive)
    - preserves each entry's order, name (duplicates included) and
      compression method
    - verifies entry order/count exactly (only allowed difference: one
      appended ComicInfo.xml when none existed) and reads ComicInfo.xml
      back to compare bytes; runs testzip()
    """
    if not zipfile.is_zipfile(archive_path):
        raise ValueError(f"not a zip/cbz archive: {archive_path}")

    with zipfile.ZipFile(archive_path) as zf:
        infos = zf.infolist()  # original order, per-ZipInfo (duplicates kept)
        had_root_comicinfo = any(
            i.filename.lower() == "comicinfo.xml" and "/" not in i.filename
            for i in infos
        )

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

    # build new archive (streaming: copy each entry with copyfileobj)
    directory = os.path.dirname(os.path.abspath(archive_path))
    fd, tmp_path = tempfile.mkstemp(suffix=".zip.tmp", dir=directory)
    os.close(fd)
    try:
        with zipfile.ZipFile(archive_path) as src, \
                zipfile.ZipFile(tmp_path, "w") as out:
            wrote_comicinfo = False
            for info in src.infolist():
                if info.filename.lower() == "comicinfo.xml" and "/" not in info.filename:
                    out.writestr(info, new_comicinfo)
                    wrote_comicinfo = True
                    continue
                # stream copy preserves compress_type and per-entry data
                with src.open(info) as fin, out.open(info, "w") as fout:
                    shutil.copyfileobj(fin, fout, length=64 * 1024)
            if not wrote_comicinfo:
                out.writestr("ComicInfo.xml", new_comicinfo)

        # verify: exact order/count, compression methods, ComicInfo bytes, CRC
        with zipfile.ZipFile(tmp_path) as check:
            after = check.infolist()
            expected = [i.filename for i in infos]
            if not had_root_comicinfo:
                expected = expected + ["ComicInfo.xml"]
            if [i.filename for i in after] != expected:
                raise RuntimeError("entry order/count changed during rewrite; aborting")
            for orig, new in zip(infos, after):
                if orig.compress_type != new.compress_type:
                    raise RuntimeError("compression method changed during rewrite; aborting")
            if check.read("ComicInfo.xml") != new_comicinfo:
                raise RuntimeError("ComicInfo.xml content mismatch after rewrite; aborting")
            if check.testzip() is not None:
                raise RuntimeError("CRC failure in rewritten archive; aborting")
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