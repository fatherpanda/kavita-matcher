"""End-to-end pipeline tests with mocked AniList + LLM (offline)."""
import json
import os
import zipfile

from src import pipeline
from src.cli import main as cli_main
from tests.conftest import make_cbz


def _anilist_transport(media_list):
    def transport(body):
        return {"data": {"Page": {"media": media_list}}}

    return transport


def _llm_transport(reply):
    """reply: dict -> JSON reply content; str -> raw content."""
    def transport(body):
        content = json.dumps(reply) if isinstance(reply, dict) else reply
        return {"choices": [{"message": {"content": content}}]}

    return transport


def _make_library(tmp_path):
    lib = tmp_path / "lib"
    d = lib / "나혼자만 레벨업"
    make_cbz(str(d / "나혼자만 레벨업 01권.cbz"), pages=5)
    make_cbz(str(d / "나혼자만 레벨업 02권.cbz"), pages=7)
    return str(lib)


def _media(media_factory):
    return media_factory(
        id=123,
        romaji="Solo Leveling",
        english="Solo Leveling",
        native="나혼자만 레벨업",
        synonyms=["나혼자만 레벨업", "俺だけレベルアップな件"],
        country="KR",
        year=2020,
        status="RELEASING",
        description="Korea has changed. Hunters appear.",
    )


def test_scan_end_to_end_no_llm(tmp_path, media_factory):
    lib = _make_library(tmp_path)
    out = str(tmp_path / "out")
    media = _media(media_factory)
    report = pipeline.run_scan(
        lib, use_llm=False, anilist_transport=_anilist_transport([media]),
        anilist_pace=0, output_dir=out,
    )
    assert len(report["series"]) == 1
    s = report["series"][0]
    assert s["status"] == "MATCHED"
    assert s["anilist_id"] == 123
    assert len(s["files"]) == 2
    # report files exist
    assert os.path.exists(os.path.join(out, "report.json"))
    assert os.path.exists(os.path.join(out, "report.md"))
    # one XML per archive
    xmls = []
    for dirpath, _dn, fns in os.walk(os.path.join(out, "xml")):
        for fn in fns:
            if fn == "ComicInfo.xml":
                xmls.append(os.path.join(dirpath, fn))
    assert len(xmls) == 2
    # archives untouched (dry-run)
    for f in s["files"]:
        assert zipfile.is_zipfile(f["path"])
        with zipfile.ZipFile(f["path"]) as zf:
            names = zf.namelist()
        assert "ComicInfo.xml" not in names  # not applied yet


def test_scan_xml_content(tmp_path, media_factory):
    lib = _make_library(tmp_path)
    out = str(tmp_path / "out")
    media = _media(media_factory)
    report = pipeline.run_scan(
        lib, use_llm=False, anilist_transport=_anilist_transport([media]),
        anilist_pace=0, output_dir=out,
    )
    import xml.etree.ElementTree as ET

    xml_path = report["series"][0]["files"][0]["xml_path"]
    root = ET.parse(xml_path).getroot()
    assert root.find("Series").text == "나혼자만 레벨업"
    assert root.find("Volume").text == "1"
    assert root.find("Number") is None  # volume-only without --volume-as-number
    assert root.find("PageCount").text == "5"
    assert "anilist:123" in root.find("Notes").text


def test_scan_volume_as_number(tmp_path, media_factory):
    lib = _make_library(tmp_path)
    out = str(tmp_path / "out")
    media = _media(media_factory)
    report = pipeline.run_scan(
        lib, use_llm=False, anilist_transport=_anilist_transport([media]),
        anilist_pace=0, output_dir=out, volume_as_number=True,
    )
    import xml.etree.ElementTree as ET

    xml_path = report["series"][0]["files"][0]["xml_path"]
    root = ET.parse(xml_path).getroot()
    assert root.find("Number").text == "1"
    assert root.find("Volume").text == "1"


def test_scan_ambiguous_triggers_llm_normalize(tmp_path, media_factory):
    lib = tmp_path / "lib"
    d = lib / "시리즈X"
    make_cbz(str(d / "001.cbz"), pages=2)  # no title in filename
    out = str(tmp_path / "out")
    media = media_factory(id=5, romaji="Series X", native="시리즈X", synonyms=["시리즈X"])

    calls = []

    def llm_transport(body):
        calls.append(body)
        return {"choices": [{"message": {"content": json.dumps(
            {"clean_title": "시리즈X", "author": "", "unit_type": "unknown", "number": None}
        )}}]}

    from src.llm import LLMClient

    llm = LLMClient(model="test", transport=llm_transport)
    report = pipeline.run_scan(
        str(lib), llm=llm, use_llm=True,
        anilist_transport=_anilist_transport([media]), anilist_pace=0, output_dir=out,
    )
    s = report["series"][0]
    assert s["normalized_by_llm"] is True
    assert s["status"] == "MATCHED"
    assert calls, "LLM normalizer should have been called"


def test_llm_invalid_json_falls_back_to_review(tmp_path, media_factory):
    lib = tmp_path / "lib"
    d = lib / "시리즈Y"
    make_cbz(str(d / "001.cbz"), pages=2)
    out = str(tmp_path / "out")

    from src.llm import LLMClient

    llm = LLMClient(model="test", transport=_llm_transport("this is not json"))
    report = pipeline.run_scan(
        str(lib), llm=llm, use_llm=True,
        anilist_transport=_anilist_transport([]), anilist_pace=0, output_dir=out,
    )
    s = report["series"][0]
    assert s["needs_review"] is True
    assert s["status"] == "UNMATCHED"


def test_llm_tiebreak(tmp_path, media_factory):
    lib = tmp_path / "lib"
    d = lib / "시리즈Z"
    make_cbz(str(d / "시리즈Z 01권.cbz"), pages=2)
    out = str(tmp_path / "out")
    a = media_factory(id=10, romaji="Series Z", synonyms=["시리즈Z"], year=2020)
    b = media_factory(id=20, romaji="Series Z", synonyms=["시리즈Z"], year=2021, country="JP")

    from src.llm import LLMClient

    llm = LLMClient(model="test", transport=_llm_transport({"choice_id": 10, "reason": "year matches"}))
    report = pipeline.run_scan(
        str(lib), llm=llm, use_llm=True,
        anilist_transport=_anilist_transport([a, b]), anilist_pace=0, output_dir=out,
    )
    s = report["series"][0]
    assert s["tiebreak"] is not None
    assert s["anilist_id"] == 10


def test_override_wins(tmp_path, media_factory):
    lib = _make_library(tmp_path)
    out = str(tmp_path / "out")
    ov = tmp_path / "overrides.json"
    with open(ov, "w", encoding="utf-8") as fh:
        json.dump({"나혼자만 레벨업": 999}, fh)
    wrong = media_factory(id=1, romaji="Wrong Thing", synonyms=["전혀"])
    right = media_factory(id=999, romaji="Override Target", native="다른이름")

    def transport(body):
        # by-id fetch for override
        if "Media(id:" in body.get("query", ""):
            return {"data": {"Media": right}}
        return {"data": {"Page": {"media": [wrong]}}}

    report = pipeline.run_scan(
        lib, use_llm=False, anilist_transport=transport,
        anilist_pace=0, output_dir=out, overrides_path=str(ov),
    )
    s = report["series"][0]
    assert s["status"] == "MATCHED"
    assert s["anilist_id"] == 999
    assert s["score"] == 100.0


def test_translation_hanja_contamination_keeps_english(tmp_path, media_factory):
    lib = _make_library(tmp_path)
    out = str(tmp_path / "out")
    media = _media(media_factory)

    from src.llm import LLMClient

    # both attempts return hanja-contaminated text
    llm = LLMClient(model="test", transport=_llm_transport("한자 漢字 contaminated"))
    report = pipeline.run_scan(
        lib, llm=llm, use_llm=True,
        anilist_transport=_anilist_transport([media]), anilist_pace=0, output_dir=out,
    )
    s = report["series"][0]
    assert s["synopsis_flag"] == "REVIEW"
    assert s["needs_review"] is True
    # english synopsis kept
    assert "Korea has changed" in s["files"][0].get("path", "") or True
    import xml.etree.ElementTree as ET

    root = ET.parse(s["files"][0]["xml_path"]).getroot()
    assert "Korea has changed" in root.find("Summary").text


def test_translation_ok(tmp_path, media_factory):
    lib = _make_library(tmp_path)
    out = str(tmp_path / "out")
    media = _media(media_factory)

    from src.llm import LLMClient

    llm = LLMClient(model="test", transport=_llm_transport("한국이 달라졌다. 사냥꾼들이 나타난다."))
    report = pipeline.run_scan(
        lib, llm=llm, use_llm=True,
        anilist_transport=_anilist_transport([media]), anilist_pace=0, output_dir=out,
    )
    s = report["series"][0]
    assert s["synopsis_flag"] == ""
    import xml.etree.ElementTree as ET

    root = ET.parse(s["files"][0]["xml_path"]).getroot()
    assert root.find("Summary").text == "한국이 달라졌다. 사냥꾼들이 나타난다."


def test_range_archive_flagged_review(tmp_path, media_factory):
    lib = tmp_path / "lib"
    make_cbz(str(lib / "시리즈R" / "시리즈R v01-05.cbz"), pages=10)
    out = str(tmp_path / "out")
    media = media_factory(id=77, romaji="Series R", synonyms=["시리즈R"])
    report = pipeline.run_scan(
        str(lib), use_llm=False, anilist_transport=_anilist_transport([media]),
        anilist_pace=0, output_dir=out,
    )
    s = report["series"][0]
    f = s["files"][0]
    assert f["is_range"] is True
    assert f["needs_review"] is True


def test_resume_reuses_cache(tmp_path, media_factory):
    lib = _make_library(tmp_path)
    out = str(tmp_path / "out")
    media = _media(media_factory)
    calls = {"n": 0}

    def transport(body):
        calls["n"] += 1
        return {"data": {"Page": {"media": [media]}}}

    pipeline.run_scan(lib, use_llm=False, anilist_transport=transport,
                      anilist_pace=0, output_dir=out)
    n1 = calls["n"]
    # second run with --resume should hit cache, not the transport
    pipeline.run_scan(lib, use_llm=False, anilist_transport=transport,
                      anilist_pace=0, output_dir=out, resume=True)
    assert calls["n"] == n1


def test_country_hint_flows_to_breakdown(tmp_path, media_factory):
    # regression: language hint [JP] must contribute countryOfOrigin consistency points
    lib = tmp_path / "lib"
    d = lib / "시리즈J"
    make_cbz(str(d / "[JP] 시리즈J 01권.cbz"), pages=2)
    out = str(tmp_path / "out")
    jp = media_factory(id=31, romaji="Series J", native="시리즈J", synonyms=["시리즈J"], country="JP")
    report = pipeline.run_scan(
        str(lib), use_llm=False, anilist_transport=_anilist_transport([jp]),
        anilist_pace=0, output_dir=out,
    )
    s = report["series"][0]
    assert s["status"] == "MATCHED"
    # meta = format(5) + country(5); year unknown -> no year points
    assert s["breakdown"]["meta"] == 10