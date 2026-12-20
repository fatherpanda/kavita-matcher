"""Filename parsing + series grouping tests."""
import os

from src import parser as ps


def _pf(stem, folder=""):
    pf = ps.ParsedFile(
        path=f"/fake/{folder}/{stem}.cbz",
        filename=f"{stem}.cbz",
        stem=stem,
        ext=".cbz",
        size=1,
        mtime=1.0,
        folder_title=folder,
    )
    ps.parse_filename(pf)
    return pf


def test_korean_title_volume():
    pf = _pf("나혼자만 레벨업 03권")
    assert pf.clean_title == "나혼자만 레벨업"
    assert pf.unit_type == "volume"
    assert pf.number == 3.0
    assert not pf.is_range


def test_author_in_brackets():
    pf = _pf("[고화질] 제목 03권")
    # bracket without author-ish content is a tag -> stripped, no author
    assert pf.author == ""
    pf2 = _pf("[서진우] 전지적 독자 시점 12화")
    assert pf2.author == "서진우"
    assert pf2.clean_title == "전지적 독자 시점"
    assert pf2.unit_type == "chapter"
    assert pf2.number == 12.0


def test_completed_marker_stripped():
    pf = _pf("던전과 마스터 (완결) 05권")
    assert "완결" not in pf.clean_title
    assert pf.clean_title == "던전과 마스터"
    assert pf.number == 5.0


def test_range_v01_05():
    pf = _pf("원피스 v01-05")
    assert pf.is_range
    assert pf.number_start == 1.0
    assert pf.number_end == 5.0
    assert pf.unit_type == "volume"


def test_decimal_chapter():
    pf = _pf("한 페이지가 될 수 있게 10.5화")
    assert pf.number == 10.5
    assert pf.unit_type == "chapter"
    assert pf.clean_title == "한 페이지가 될 수 있게"


def test_scanlator_tag_stripped():
    pf = _pf("[무협스캔들] 천하오패 02권")
    assert "무협스캔들" not in pf.clean_title
    assert pf.clean_title == "천하오패"
    assert pf.number == 2.0


def test_language_hint():
    pf = _pf("[KR] titlesome 01권")
    assert pf.language_hint == "KR"


def test_language_hint_korean_word():
    # regression: " Korean" (leading space) never matched [Korean]
    pf = _pf("[Korean] 제목 01권")
    assert pf.language_hint == "KR"
    assert pf.clean_title == "제목"


def test_folder_only_series_ambiguous():
    pf = _pf("001", folder="나혼자만 레벨업")
    assert pf.ambiguous  # no title in filename -> LLM normalizer needed
    assert pf.folder_title == "나혼자만 레벨업"


def test_group_series_by_folder():
    files = [
        _pf("나혼자만 레벨업 01권", folder="나혼자만 레벨업"),
        _pf("나혼자만 레벨업 02권", folder="나혼자만 레벨업"),
        _pf("나혼자만 레벨업 03권", folder="나혼자만 레벨업"),
    ]
    groups = ps.group_series(files)
    assert len(groups) == 1
    assert len(next(iter(groups.values()))) == 3


def test_group_series_separate_folders():
    files = [
        _pf("시리즈A 01권", folder="시리즈A"),
        _pf("시리즈B 01권", folder="시리즈B"),
    ]
    groups = ps.group_series(files)
    assert len(groups) == 2


def test_normalize_title_text():
    assert ps.normalize_title_text("나 혼자 만 레벨업!") == ps.normalize_title_text("나혼자만레벨업")


def test_only_filter_applied_before_limit(tmp_path):
    # regression: non-matching file sorts first; --only + --limit 1 must still find it
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "aaa_nomatch.cbz").write_bytes(b"")
    (lib / "zzz-target.cbz").write_bytes(b"")
    out = ps.scan_dir(str(lib), limit=1, only="target")
    assert len(out) == 1
    assert out[0].stem == "zzz-target"


def test_nested_folders_group_separately(tmp_path):
    # regression: immediate parent folder must be the grouping key, not top-level dir
    lib = tmp_path / "lib"
    (lib / "category" / "series_a").mkdir(parents=True)
    (lib / "category" / "series_b").mkdir(parents=True)
    (lib / "category" / "series_a" / "01.cbz").write_bytes(b"")
    (lib / "category" / "series_b" / "01.cbz").write_bytes(b"")
    files = ps.scan_dir(str(lib))
    groups = ps.group_series(files)
    assert len(groups) == 2
    assert set(groups.keys()) == {"series_a", "series_b"}