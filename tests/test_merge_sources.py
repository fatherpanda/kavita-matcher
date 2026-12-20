"""Multi-source merge tests: NL (국립중앙도서관) + AniList provenance (offline).

The Naver Book API was shut down (2026-07-31) and removed; the National
Library of Korea is now the only Korean book source, with AniList + local
LLM translation as the fallback for summaries.
"""
from __future__ import annotations

import json
import os
import zipfile

import xml.etree.ElementTree as ET

from src import pipeline
from src.cache import Cache
from tests.conftest import make_cbz


def _anilist_transport(media_list):
    def transport(body):
        return {"data": {"Page": {"media": media_list}}}

    return transport


def _nl_transport(docs):
    def transport(url):
        return {"docs": docs}

    return transport


def _nl_doc(title="나 혼자만 레벨업 1", author="GIKT", publisher="대원씨아이",
            pubdate="20220120", isbn="9791161370001",
            overview="나 혼자만 레벨업 — 한국 도서 줄거리입니다."):
    return {
        "TITLE": title,
        "AUTHOR": author,
        "PUBLISHER": publisher,
        "EA_ISBN": isbn,
        "REAL_PUBLISH_DATE": pubdate,
        "OVERVIEW": overview,
        "TITLE_URL": "https://www.nl.go.kr/book/1",
    }


def _media(media_factory):
    return media_factory(
        id=53390, romaji="Test Series", native="나혼자만 레벨업",
        synonyms=["나혼자만 레벨업"], country="KR", year=2021,
        description="English synopsis here.", genres=["Action", "Fantasy"],
    )


def _library(tmp_path):
    lib = tmp_path / "lib"
    d = lib / "나혼자만 레벨업"
    make_cbz(str(d / "나혼자만 레벨업 01권.cbz"), pages=3)
    return str(lib)


def _xml_for(out_dir):
    base = os.path.join(out_dir, "xml")
    for dirpath, _dn, fns in os.walk(base):
        if "ComicInfo.xml" in fns:
            with open(os.path.join(dirpath, "ComicInfo.xml"), "rb") as fh:
                return ET.fromstring(fh.read())
    raise AssertionError("no ComicInfo.xml written")


def test_full_merge_nl_anilist(tmp_path, media_factory):
    lib = _library(tmp_path)
    out = str(tmp_path / "out")
    settings = {"nl_cert_key": "cert"}

    report = pipeline.run_scan(
        lib, use_llm=False, settings=settings, anilist_pace=0, output_dir=out,
        anilist_transport=_anilist_transport([_media(media_factory)]),
        nl_transport=_nl_transport([_nl_doc()]),
    )
    s = report["series"][0]
    assert s["status"] == "MATCHED"
    # sources contain ONLY nl + anilist (naver removed)
    assert set(s["sources"].keys()) == {"nl", "anilist"}
    assert s["sources"]["nl"]["status"] == "HIT"
    assert s["sources"]["anilist"]["status"] == "HIT"

    root = _xml_for(out)
    f = {c.tag: (c.text or "") for c in root}
    assert f["Publisher"] == "대원씨아이"          # nl
    assert f["Year"] == "2022" and f["Month"] == "1" and f["Day"] == "20"  # nl pubdate
    assert f["Summary"] == "나 혼자만 레벨업 — 한국 도서 줄거리입니다."  # nl korean
    assert f["Genre"] == "Action, Fantasy"          # anilist
    assert f["SeriesSort"] == "Test Series"         # anilist romaji

    fs = s["field_sources"]
    assert fs["Publisher"] == "nl"
    assert fs["Summary"] == "nl"
    assert fs["Year"] == "nl"
    assert fs["Genre"] == "anilist"
    assert fs["SeriesSort"] == "anilist"
    # no field source may ever name naver
    assert all(v != "naver" for v in fs.values())

    notes = f["Notes"]
    assert "anilist:53390" in notes and "nl:9791161370001" in notes
    assert "naver" not in notes
    # the whole report must be free of any naver reference
    assert "naver" not in json.dumps(report, ensure_ascii=False)


def test_nl_description_wins_summary_without_llm(tmp_path):
    # regression: _fill_summary takes the Korean book description first and
    # never touches the LLM when it exists.
    sr = pipeline.SeriesResult(key="k", folder="")
    sr.book = {"description": "한국어 줄거리입니다.", "source": "nl"}

    class _BoomLLM:
        model = "boom"

        def chat_text(self, *a, **k):
            raise AssertionError("LLM must not be called")

        def chat_json(self, *a, **k):
            raise AssertionError("LLM must not be called")

    pipeline._fill_summary(sr, _BoomLLM(), Cache(str(tmp_path / "cache")))
    assert sr.synopsis_ko == "한국어 줄거리입니다."
    assert sr.field_sources["Summary"] == "nl"


def test_nl_miss_falls_back_to_anilist_english(tmp_path, media_factory):
    lib = _library(tmp_path)
    out = str(tmp_path / "out")

    report = pipeline.run_scan(
        lib, use_llm=False, settings={"nl_cert_key": "cert"}, anilist_pace=0,
        output_dir=out,
        anilist_transport=_anilist_transport([_media(media_factory)]),
        nl_transport=_nl_transport([]),  # NL finds nothing -> MISS
    )
    s = report["series"][0]
    assert s["status"] == "MATCHED"
    assert s["sources"]["nl"]["status"] == "MISS"
    assert s["book"] is None
    root = _xml_for(out)
    f = {c.tag: (c.text or "") for c in root}
    assert f["Summary"] == "English synopsis here."
    assert s["field_sources"]["Summary"] == "anilist"
    assert "Publisher" not in f
    assert "naver" not in json.dumps(report, ensure_ascii=False)


def test_nl_without_key_is_disabled(tmp_path, media_factory):
    lib = _library(tmp_path)
    out = str(tmp_path / "out")

    report = pipeline.run_scan(
        lib, use_llm=False, anilist_pace=0, output_dir=out,
        anilist_transport=_anilist_transport([_media(media_factory)]),
    )
    s = report["series"][0]
    assert s["status"] == "MATCHED"
    assert s["sources"]["nl"]["status"] == "DISABLED"
    root = _xml_for(out)
    f = {c.tag: (c.text or "") for c in root}
    assert f["Summary"] == "English synopsis here."
    assert s["field_sources"]["Summary"] == "anilist"


def test_book_only_without_anilist_is_review(tmp_path, media_factory):
    lib = _library(tmp_path)
    out = str(tmp_path / "out")
    settings = {"nl_cert_key": "cert"}

    report = pipeline.run_scan(
        lib, use_llm=False, settings=settings, anilist_pace=0, output_dir=out,
        anilist_transport=_anilist_transport([]),  # no AniList match at all
        nl_transport=_nl_transport([_nl_doc()]),
    )
    s = report["series"][0]
    assert s["status"] == "REVIEW"          # never MATCHED without AniList
    assert s["needs_review"] is True
    assert s["anilist_id"] is None
    root = _xml_for(out)
    f = {c.tag: (c.text or "") for c in root}
    assert f["Publisher"] == "대원씨아이"
    assert f["Summary"].startswith("나 혼자만 레벨업")
    assert "Writer" in f  # book author fallback
    assert s["field_sources"]["Writer"] == "nl"

    # a book-only match is never auto-applied
    result = pipeline.apply_series(report)
    assert result["applied"] == 0
    assert result["skipped"] >= 1


def test_no_secrets_in_report_xml_or_cache(tmp_path, media_factory):
    lib = _library(tmp_path)
    out = str(tmp_path / "out")
    settings = {"nl_cert_key": "SECRET_CERT_789"}

    pipeline.run_scan(
        lib, use_llm=False, settings=settings, anilist_pace=0, output_dir=out,
        anilist_transport=_anilist_transport([_media(media_factory)]),
        nl_transport=_nl_transport([_nl_doc()]),
    )
    blobs = []
    for dirpath, _dn, fns in os.walk(out):
        for fn in fns:
            with open(os.path.join(dirpath, fn), "rb") as fh:
                blobs.append(fh.read())
    joined = b"\n".join(blobs)
    assert b"SECRET_CERT_789" not in joined, "secret leaked into output"