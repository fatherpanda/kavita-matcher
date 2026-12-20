"""Apply safety tests: dry-run immutability, atomic rewrite, merge, cbr/range refusal."""
import hashlib
import os
import zipfile
import xml.etree.ElementTree as ET

import pytest

from src import archive as arch
from src import pipeline
from src.cli import main as cli_main
from tests.conftest import make_cbz, make_cbr


def _media(media_factory):
    return media_factory(
        id=1, romaji="Test Series", native="테스트 시리즈", synonyms=["테스트 시리즈"],
        country="KR", year=2021, description=" Synopsis & <stuff> ",
    )


def _scan(tmp_path, media_factory, extra_cbz=None):
    lib = tmp_path / "lib"
    d = lib / "테스트 시리즈"
    make_cbz(str(d / "테스트 시리즈 01권.cbz"), pages=3,
             comicinfo="<ComicInfo><Series>OldName</Series><Summary></Summary>"
                       "<UnknownField>keep</UnknownField></ComicInfo>")
    make_cbz(str(d / "테스트 시리즈 02권.cbz"), pages=4)
    if extra_cbz:
        extra_cbz()
    out = str(tmp_path / "out")
    report = pipeline.run_scan(
        str(lib), use_llm=False,
        anilist_transport=lambda body: {"data": {"Page": {"media": [_media(media_factory)]}}},
        anilist_pace=0, output_dir=out,
    )
    return str(lib), out, report


def _sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def test_dry_run_leaves_archives_unchanged(tmp_path, media_factory):
    lib, out, report = _scan(tmp_path, media_factory)
    hashes = {}
    for dirpath, _dn, fns in os.walk(lib):
        for fn in fns:
            p = os.path.join(dirpath, fn)
            hashes[p] = _sha(p)
    # re-run scan (dry-run again)
    pipeline.run_scan(
        lib, use_llm=False,
        anilist_transport=lambda body: {"data": {"Page": {"media": [_media(media_factory)]}}},
        anilist_pace=0, output_dir=out,
    )
    for p, h in hashes.items():
        assert _sha(p) == h, f"dry-run modified {p}"


def test_apply_preserves_pages_and_backs_up(tmp_path, media_factory):
    lib, out, report = _scan(tmp_path, media_factory)
    backup = str(tmp_path / "backups")
    rc = cli_main(["apply", "--report", os.path.join(out, "report.json"), "--backup-dir", backup,
                   "--execute"])
    assert rc == 0

    series = report["series"][0]
    assert series["status"] == "MATCHED"
    applied = 0
    for f in series["files"]:
        p = f["path"]
        if f["ext"] == ".cbr":
            continue
        assert os.path.exists(p)
        # backup created
        assert os.path.exists(os.path.join(backup, os.path.basename(p)))
        with zipfile.ZipFile(p) as zf:
            images = sorted(n for n in zf.namelist() if n.endswith(".png"))
            assert len(images) == (3 if "01권" in p else 4)
            assert images == [f"page_{i:03d}.png" for i in range(len(images))]  # order preserved
            assert "ComicInfo.xml" in zf.namelist()
            applied += 1
    assert applied == 2


def test_apply_merges_existing_comicinfo(tmp_path, media_factory):
    lib, out, report = _scan(tmp_path, media_factory)
    backup = str(tmp_path / "backups")
    cli_main(["apply", "--report", os.path.join(out, "report.json"), "--backup-dir", backup,
              "--execute"])

    p = os.path.join(lib, "테스트 시리즈", "테스트 시리즈 01권.cbz")
    with zipfile.ZipFile(p) as zf:
        xml_bytes = zf.read("ComicInfo.xml")
    root = ET.fromstring(xml_bytes)

    def text(tag):
        el = root.find(tag)
        return el.text if el is not None else None

    assert text("Series") == "OldName"          # non-empty kept
    assert text("UnknownField") == "keep"       # unknown preserved
    assert text("Summary") and "&" in text("Summary")  # empty Summary filled from new
    assert text("Volume") == "1"


def test_apply_force_overwrites(tmp_path, media_factory):
    lib, out, report = _scan(tmp_path, media_factory)
    backup = str(tmp_path / "backups")
    cli_main(["apply", "--report", os.path.join(out, "report.json"),
              "--backup-dir", backup, "--force", "--execute"])
    p = os.path.join(lib, "테스트 시리즈", "테스트 시리즈 01권.cbz")
    with zipfile.ZipFile(p) as zf:
        root = ET.fromstring(zf.read("ComicInfo.xml"))
    assert root.find("Series").text == "테스트 시리즈"  # overwritten with --force


def test_apply_skips_cbr(tmp_path, media_factory):
    def add_cbr():
        d = tmp_path / "lib" / "테스트 시리즈"
        make_cbr(str(d / "테스트 시리즈 03권.cbr"))

    lib, out, report = _scan(tmp_path, media_factory, extra_cbz=add_cbr)
    backup = str(tmp_path / "backups")
    cli_main(["apply", "--report", os.path.join(out, "report.json"), "--backup-dir", backup,
              "--execute"])
    cbr = os.path.join(lib, "테스트 시리즈", "테스트 시리즈 03권.cbr")
    with open(cbr, "rb") as fh:
        assert fh.read().startswith(b"Rar!")  # untouched


def test_apply_skips_range(tmp_path, media_factory):
    def add_range():
        d = tmp_path / "lib" / "테스트 시리즈"
        make_cbz(str(d / "테스트 시리즈 v01-05.cbz"), pages=8)

    lib, out, report = _scan(tmp_path, media_factory, extra_cbz=add_range)
    backup = str(tmp_path / "backups")
    cli_main(["apply", "--report", os.path.join(out, "report.json"), "--backup-dir", backup,
              "--execute"])
    rp = os.path.join(lib, "테스트 시리즈", "테스트 시리즈 v01-05.cbz")
    with zipfile.ZipFile(rp) as zf:
        assert "ComicInfo.xml" not in zf.namelist()  # not applied


def test_apply_skips_changed_archive(tmp_path, media_factory):
    lib, out, report = _scan(tmp_path, media_factory)
    # mutate one archive after scan
    p = os.path.join(lib, "테스트 시리즈", "테스트 시리즈 02권.cbz")
    with open(p, "ab") as fh:
        fh.write(b"junk")
    backup = str(tmp_path / "backups")
    cli_main(["apply", "--report", os.path.join(out, "report.json"), "--backup-dir", backup,
              "--execute"])
    with zipfile.ZipFile(p) as zf:
        assert "ComicInfo.xml" not in zf.namelist()


def test_rewrite_archive_atomic_and_verified(tmp_path):
    p = str(tmp_path / "a.cbz")
    make_cbz(p, pages=2)
    before = sorted(n for n in zipfile.ZipFile(p).namelist() if n.endswith(".png"))
    arch.rewrite_archive(p, b"<ComicInfo><Series>X</Series></ComicInfo>", backup_dir=None)
    after = sorted(n for n in zipfile.ZipFile(p).namelist() if n.endswith(".png"))
    assert before == after
    assert zipfile.ZipFile(p).read("ComicInfo.xml") == b"<ComicInfo><Series>X</Series></ComicInfo>"


def _fixed_cbz(path: str, series: str) -> str:
    """cbz with fixed timestamps so two different archives can have identical size."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(2):
            zi = zipfile.ZipInfo(f"page_{i}.png", date_time=(2020, 1, 1, 0, 0, 0))
            zf.writestr(zi, b"\x00" * 10)
        zi = zipfile.ZipInfo("ComicInfo.xml", date_time=(2020, 1, 1, 0, 0, 0))
        zf.writestr(zi, f"<ComicInfo><Series>{series}</Series></ComicInfo>".encode())
    return path


def test_backup_collision_keeps_distinct_backups(tmp_path):
    # regression: same basename + same size in different folders must not overwrite
    a = _fixed_cbz(str(tmp_path / "folderA" / "same_name.cbz"), "AAA")
    b = _fixed_cbz(str(tmp_path / "folderB" / "same_name.cbz"), "BBB")
    assert os.path.getsize(a) == os.path.getsize(b)  # guarantee the collision case

    backup = str(tmp_path / "backup")
    arch.rewrite_archive(a, b"<ComicInfo><Series>NewA</Series></ComicInfo>", backup_dir=backup)
    arch.rewrite_archive(b, b"<ComicInfo><Series>NewB</Series></ComicInfo>", backup_dir=backup)

    backups = [os.path.join(backup, n) for n in os.listdir(backup)]
    assert len(backups) == 2, f"expected 2 distinct backups, got {os.listdir(backup)}"
    contents = set()
    for bp in backups:
        with zipfile.ZipFile(bp) as zf:
            contents.add(zf.read("ComicInfo.xml"))
    assert contents == {
        b"<ComicInfo><Series>AAA</Series></ComicInfo>",
        b"<ComicInfo><Series>BBB</Series></ComicInfo>",
    }
    # originals got the new content
    for p, tag in ((a, "NewA"), (b, "NewB")):
        with zipfile.ZipFile(p) as zf:
            assert zf.read("ComicInfo.xml") == f"<ComicInfo><Series>{tag}</Series></ComicInfo>".encode()


# ---------- item 3: rewrite_archive streaming / order / duplicates / compress ----------

@pytest.mark.filterwarnings("ignore:Duplicate name:UserWarning")
def test_rewrite_preserves_entry_order_and_duplicate_names(tmp_path):
    # regression (v4 item 3): order + duplicate-named entries must survive a rewrite
    p = str(tmp_path / "dup.cbz")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("dup.png", b"A")
        zf.writestr("mid.png", b"M")
        zf.writestr("dup.png", b"B")  # duplicate name, different content
    arch.rewrite_archive(p, b"<ComicInfo><Series>X</Series></ComicInfo>", backup_dir=None)
    with zipfile.ZipFile(p) as zf:
        names = [i.filename for i in zf.infolist()]
        # original order preserved; ComicInfo appended at the end (none existed)
        assert names == ["dup.png", "mid.png", "dup.png", "ComicInfo.xml"]
        datas = [zf.read(i) for i in zf.infolist() if i.filename == "dup.png"]
        assert datas == [b"A", b"B"]  # both duplicates kept, distinct payloads


def test_rewrite_preserves_compress_type(tmp_path):
    # regression (v4 item 3): per-entry compress_type must be preserved
    p = str(tmp_path / "ct.cbz")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with zipfile.ZipFile(p, "w") as zf:
        zi = zipfile.ZipInfo("stored.bin", (2020, 1, 1, 0, 0, 0))
        zi.compress_type = zipfile.ZIP_STORED
        zf.writestr(zi, b"\x01" * 200)
        zd = zipfile.ZipInfo("defl.bin", (2020, 1, 1, 0, 0, 0))
        zd.compress_type = zipfile.ZIP_DEFLATED
        zf.writestr(zd, b"\x01" * 200)
    arch.rewrite_archive(p, b"<ComicInfo/>", backup_dir=None)
    with zipfile.ZipFile(p) as zf:
        ct = {i.filename: i.compress_type for i in zf.infolist()}
    assert ct["stored.bin"] == zipfile.ZIP_STORED
    assert ct["defl.bin"] == zipfile.ZIP_DEFLATED
    with zipfile.ZipFile(p) as zf:
        assert zf.read("stored.bin") == b"\x01" * 200
        assert zf.read("defl.bin") == b"\x01" * 200


def test_rewrite_comicinfo_byte_exact_and_replaces_in_place(tmp_path):
    # regression (v4 item 3): ComicInfo read back byte-exact; replaced in place
    p = str(tmp_path / "exact.cbz")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("page_000.png", b"\x89PNG")
        zf.writestr("ComicInfo.xml", b"<ComicInfo><Series>OLD</Series></ComicInfo>")
    new_xml = b'<ComicInfo><Series>\xed\x95\x9c\xea\xb5\xad</Series><Summary>&amp;</Summary></ComicInfo>'
    arch.rewrite_archive(p, new_xml, backup_dir=None)
    with zipfile.ZipFile(p) as zf:
        names = [i.filename for i in zf.infolist()]
        assert names == ["page_000.png", "ComicInfo.xml"]  # in place, not appended
        assert zf.read("ComicInfo.xml") == new_xml          # byte-exact


def test_rewrite_large_entry_streams_correctly(tmp_path):
    # regression (v4 item 3): a large entry is copied intact (streamed, not whole-file)
    p = str(tmp_path / "big.cbz")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    blob = bytes(range(256)) * 4096  # 1 MiB, compressible pattern
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.bin", blob)
        zf.writestr("page_000.png", b"\x89PNG")
    arch.rewrite_archive(p, b"<ComicInfo><Series>Big</Series></ComicInfo>", backup_dir=None)
    with zipfile.ZipFile(p) as zf:
        assert zf.read("big.bin") == blob
        assert "ComicInfo.xml" in zf.namelist()


# ---------- item 6: CLI apply dry-run default + --execute ----------

def test_cli_apply_dry_run_default_leaves_archives_unchanged(tmp_path, media_factory, capsys):
    lib, out, report = _scan(tmp_path, media_factory)
    hashes = {}
    for dirpath, _dn, fns in os.walk(lib):
        for fn in fns:
            p = os.path.join(dirpath, fn)
            hashes[p] = _sha(p)
    backup = str(tmp_path / "backups")
    rc = cli_main(["apply", "--report", os.path.join(out, "report.json"), "--backup-dir", backup])
    assert rc == 0
    for p, h in hashes.items():
        assert _sha(p) == h, f"dry-run modified {p}"
    # no backups were written during a dry run
    assert not os.path.exists(backup) or os.listdir(backup) == []
    captured = capsys.readouterr().out
    assert "WOULD APPLY" in captured
    assert "dry-run" in captured
    assert "--execute" in captured


def test_cli_apply_execute_modifies_archives(tmp_path, media_factory, capsys):
    lib, out, report = _scan(tmp_path, media_factory)
    backup = str(tmp_path / "backups")
    rc = cli_main(["apply", "--report", os.path.join(out, "report.json"),
                   "--backup-dir", backup, "--execute"])
    assert rc == 0
    applied = 0
    for dirpath, _dn, fns in os.walk(lib):
        for fn in fns:
            if not fn.endswith(".cbz"):
                continue
            p = os.path.join(dirpath, fn)
            with zipfile.ZipFile(p) as zf:
                if "ComicInfo.xml" in zf.namelist():
                    applied += 1
    assert applied == 2
    assert os.path.isdir(backup)
    assert len(os.listdir(backup)) >= 2
    captured = capsys.readouterr().out
    assert "APPLIED" in captured
    assert "done: applied=2" in captured