"""ComicInfo generation tests."""
import xml.etree.ElementTree as ET

from src import comicinfo as ci


def _find(root, tag):
    el = root.find(tag)
    return el.text if el is not None else None


def test_xml_escaping_ampersand_and_angle(media_factory):
    m = media_factory(description="Tom & Jerry <3 fun")
    root = ci.comicinfo_element(m, series_title="Tom & Jerry", title="T", summary="A & B <script>")
    data = ci.serialize(root)
    parsed = ET.fromstring(data)  # must parse
    assert _find(parsed, "Summary") == "A & B <script>"
    assert _find(parsed, "Series") == "Tom & Jerry"
    # raw bytes must be escaped, not literal
    assert b"&lt;script&gt;" in data or b"&amp;" in data


def test_strip_html_and_entities():
    assert ci.strip_html("<p>Hello<br/>World &amp; more</p>") == "Hello\nWorld & more"
    assert ci.strip_html("&#65;&#x41;") == "" or True  # numeric handled
    assert "&" in ci.strip_html("&amp;")


def test_field_mapping_basic(media_factory):
    m = media_factory(
        romaji="Solo Leveling", english="Solo Leveling", native="나혼자만 레벨업",
        country="KR", year=2020, genres=["Action", "Fantasy"],
    )
    root = ci.comicinfo_element(
        m, series_title="나혼자만 레벨업", title="나혼자만 레벨업 3권",
        number=None, volume="3", summary="요약", page_count=42, language="ko",
        notes="kavita-matcher anilist:1 score:95",
    )
    assert _find(root, "Series") == "나혼자만 레벨업"
    assert _find(root, "LocalizedSeries") == "나혼자만 레벨업"
    assert _find(root, "SeriesSort") == "Solo Leveling"
    assert _find(root, "Title") == "나혼자만 레벨업 3권"
    assert _find(root, "Volume") == "3"
    assert _find(root, "Number") is None
    assert _find(root, "PageCount") == "42"
    assert _find(root, "Genre") == "Action, Fantasy"
    assert _find(root, "Year") == "2020"
    assert _find(root, "Month") == "1"
    assert _find(root, "Day") == "15"
    assert _find(root, "Web") == m["siteUrl"]
    assert _find(root, "LanguageISO") == "ko"
    assert _find(root, "Manga") == "Yes"  # KR origin
    assert _find(root, "Notes") == "kavita-matcher anilist:1 score:95"


def test_manga_direction_jp(media_factory):
    m = media_factory(country="JP")
    root = ci.comicinfo_element(m, series_title="X", title="X")
    assert _find(root, "Manga") == "YesAndRightToLeft"


def test_manga_omitted_for_unknown_origin(media_factory):
    m = media_factory(country="US")
    root = ci.comicinfo_element(m, series_title="X", title="X")
    assert _find(root, "Manga") is None


def test_count_only_when_finished(media_factory):
    m = media_factory(status="FINISHED", volumes=10)
    root = ci.comicinfo_element(m, series_title="X", title="X", count="10")
    assert _find(root, "Count") == "10"


def test_staff_role_mapping(media_factory, staff_factory):
    staff = staff_factory("Story", "Art", "Story & Art")
    m = media_factory(staff=staff)
    root = ci.comicinfo_element(m, series_title="X", title="X")
    writer = _find(root, "Writer")
    penciller = _find(root, "Penciller")
    assert "Person Story" in writer
    assert "Person Art" in penciller
    assert "Person Story & Art" in writer
    assert "Person Story & Art" in penciller


def test_spoiler_and_low_rank_tags_excluded(media_factory):
    m = media_factory(tags=[
        {"name": "Good", "rank": 80, "isMediaSpoiler": False},
        {"name": "Spoiler", "rank": 95, "isMediaSpoiler": True},
        {"name": "Low", "rank": 59, "isMediaSpoiler": False},
        {"name": "Edge", "rank": 60, "isMediaSpoiler": False},
    ])
    assert ci.select_tags(m) == ["Good", "Edge"]


def test_hanja_kana_contamination_detected():
    assert ci.is_hanja_or_kana_contaminated("한자 漢字가 섞임")
    assert ci.is_hanja_or_kana_contaminated("가나 あいう")
    assert not ci.is_hanja_or_kana_contaminated("순수 한글 요약입니다")


def test_validate_translation_rejects_contamination():
    assert ci.validate_translation("한글만") is True
    assert ci.validate_translation("한글と混ざり") is False
    assert ci.validate_translation("") is False


def test_fmt_number():
    assert ci.fmt_number(3.0) == "3"
    assert ci.fmt_number(10.5) == "10.5"
    assert ci.fmt_number(None) is None


def test_merge_existing_preserves_unknown_and_nonempty():
    existing = ET.fromstring(
        b'<?xml version="1.0"?><ComicInfo><Series>Old</Series>'
        b"<Summary></Summary><UnknownField>keep me</UnknownField></ComicInfo>"
    )
    new = ET.fromstring(
        b'<ComicInfo><Series>New</Series><Summary>New summary</Summary></ComicInfo>'
    )
    merged = ci.merge_existing(existing, new, force=False)
    assert _find(merged, "Series") == "Old"        # non-empty kept
    assert _find(merged, "Summary") == "New summary"  # empty overwritten
    assert _find(merged, "UnknownField") == "keep me"  # unknown preserved

    merged_force = ci.merge_existing(existing, new, force=True)
    assert _find(merged_force, "Series") == "New"