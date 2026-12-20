"""Multi-source merge tests: naver + NL + AniList provenance (offline)."""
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


def _naver_transport(items):
    """Returns raw Naver book.json shape (with <b> tags)."""
    def transport(url):
        return {"total": len(items), "items": items}

    return transport


def _naver_item(title="나 혼자만 레벨업 1", author="GIKT", publisher="대원씨아이",
                pubdate="20220115", isbn="9791161370000"):
    return {
        "title": f"<b>{title}</b>",
        "link": "https://book.naver.com/bookdb/x",
        "author": author,
        "publisher": publisher,
        "pubdate": pubdate,
        "isbn": isbn,
        "description": "<b>나</b> 혼자만 레벨업 — 한국 도서 줄거리입니다.",
        "image": "",
    }


def _nl_doc(publisher="대원씨아이", pubdate="20220120", isbn="9791161370001"):
    return {
        "TITLE": "나 혼자만 레벨업 1",
        "AUTHOR": "GIKT",
        "PUBLISHER": publisher,
        "EA_ISBN": isbn,
        "REAL_PUBLISH_DATE": pubdate,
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


def test_full_merge_naver_anilist(tmp_path, media_factory):
    lib = _library(tmp_path)
    out = str(tmp_path / "out")
    settings = {"naver_client_id": "id", "naver_client_secret": "sec"}

    report = pipeline.run_scan(
        lib, use_llm=False, settings=settings, anilist_pace=0, output_dir=out,
        anilist_transport=_anilist_transport([_media(media_factory)]),
        naver_transport=_naver_transport([_naver_item()]),
    )
    s = report["series"][0]
    assert s["status"] == "MATCHED"
    assert s["sources"]["naver"]["status"] == "HIT"
    assert s["sources"]["anilist"]["status"] == "HIT"
    assert s["sources"]["nl"]["status"] == "DISABLED"  # no key -> not queried

    root = _xml_for(out)
    f = {c.tag: (c.text or "") for c in root}
    assert f["Publisher"] == "대원씨아이"          # naver
    assert f["Year"] == "2022" and f["Month"] == "1" and f["Day"] == "15"  # naver pubdate
    assert f["Summary"] == "나 혼자만 레벨업 — 한국 도서 줄거리입니다."  # naver korean
    assert f["Genre"] == "Action, Fantasy"          # anilist
    assert f["SeriesSort"] == "Test Series"         # anilist romaji

    fs = s["field_sources"]
    assert fs["Publisher"] == "naver"
    assert fs["Summary"] == "naver"
    assert fs["Year"] == "naver"
    assert fs["Genre"] == "anilist"
    assert fs["SeriesSort"] == "anilist"

    notes = f["Notes"]
    assert "anilist:53390" in notes and "naver:9791161370000" in notes


def test_nl_enriches_missing_fields(tmp_path, media_factory):
    lib = _library(tmp_path)
    out = str(tmp_path / "out")
    settings = {"naver_client_id": "id", "naver_client_secret": "sec",
                "nl_cert_key": "cert"}

    report = pipeline.run_scan(
        lib, use_llm=False, settings=settings, anilist_pace=0, output_dir=out,
        anilist_transport=_anilist_transport([_media(media_factory)]),
        naver_transport=_naver_transport([_naver_item(publisher="", pubdate="",
                                                      isbn="")]),
        nl_transport=lambda url: {"docs": [_nl_doc()]},
    )
    s = report["series"][0]
    root = _xml_for(out)
    f = {c.tag: (c.text or "") for c in root}
    # naver HIT but empty pub fields -> NL fills publisher/date/isbn
    assert f["Publisher"] == "대원씨아이"
    assert f["Year"] == "2022" and f["Day"] == "20"
    assert s["sources"]["nl"]["status"] == "HIT"
    assert s["field_sources"]["Publisher"] == "nl"


def test_naver_miss_falls_back_to_anilist_english(tmp_path, media_factory):
    lib = _library(tmp_path)
    out = str(tmp_path / "out")
    # no naver keys -> DISABLED; no LLM -> english synopsis kept

    report = pipeline.run_scan(
        lib, use_llm=False, anilist_pace=0, output_dir=out,
        anilist_transport=_anilist_transport([_media(media_factory)]),
    )
    s = report["series"][0]
    assert s["status"] == "MATCHED"
    assert s["sources"]["naver"]["status"] == "DISABLED"
    root = _xml_for(out)
    f = {c.tag: (c.text or "") for c in root}
    assert f["Summary"] == "English synopsis here."
    assert s["field_sources"]["Summary"] == "anilist"
    assert "Publisher" not in f


def test_book_only_without_anilist_is_review(tmp_path, media_factory):
    lib = _library(tmp_path)
    out = str(tmp_path / "out")
    settings = {"naver_client_id": "id", "naver_client_secret": "sec"}

    report = pipeline.run_scan(
        lib, use_llm=False, settings=settings, anilist_pace=0, output_dir=out,
        anilist_transport=_anilist_transport([]),
        naver_transport=_naver_transport([_naver_item()]),
    )
    s = report["series"][0]
    assert s["status"] == "REVIEW"
    assert s["needs_review"] is True
    assert s["anilist_id"] is None
    root = _xml_for(out)
    f = {c.tag: (c.text or "") for c in root}
    assert f["Publisher"] == "대원씨아이"
    assert f["Summary"].startswith("나 혼자만 레벨업")
    assert "Writer" in f  # book author fallback
    assert s["field_sources"]["Writer"] == "naver"


def test_no_secrets_in_report_xml_or_cache(tmp_path, media_factory):
    lib = _library(tmp_path)
    out = str(tmp_path / "out")
    settings = {"naver_client_id": "SECRET_ID_123", "naver_client_secret": "SECRET_SEC_456",
                "nl_cert_key": "SECRET_CERT_789"}

    pipeline.run_scan(
        lib, use_llm=False, settings=settings, anilist_pace=0, output_dir=out,
        anilist_transport=_anilist_transport([_media(media_factory)]),
        naver_transport=_naver_transport([_naver_item()]),
        nl_transport=lambda url: {"docs": [_nl_doc()]},
    )
    blobs = []
    for dirpath, _dn, fns in os.walk(out):
        for fn in fns:
            with open(os.path.join(dirpath, fn), "rb") as fh:
                blobs.append(fh.read())
    joined = b"\n".join(blobs)
    for secret in (b"SECRET_ID_123", b"SECRET_SEC_456", b"SECRET_CERT_789"):
        assert secret not in joined, f"secret leaked into output: {secret}"