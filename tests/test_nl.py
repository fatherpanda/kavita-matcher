"""National Library of Korea API client tests (offline, injected transport)."""
from __future__ import annotations

from src import nl as nlm
from src.cache import Cache

NL_RESPONSE = {
    "docs": [
        {
            "TITLE": "나 혼자만 레벨업 1",
            "AUTHOR": "GIKT",
            "PUBLISHER": "대원씨아이",
            "EA_ISBN": "9791161370001",
            "SET_ISBN": "",
            "REAL_PUBLISH_DATE": "20220120",
            "TITLE_URL": "https://www.nl.go.kr/book/1",
            "BOOK_INTRODUCTION_URL": "https://www.nl.go.kr/intro/1",
            "OVERVIEW": "국립중앙도서관 요약",
        }
    ]
}


def _cache(tmp_path):
    return Cache(str(tmp_path / "cache"))


def test_search_parses_docs(tmp_path):
    calls = []

    def transport(url):
        calls.append(url)
        return NL_RESPONSE

    res = nlm.search_seoji("나 혼자만 레벨업", cert_key="cert", cache=_cache(tmp_path),
                           transport=transport)
    assert res["status"] == "HIT"
    assert len(calls) == 1
    item = res["items"][0]
    assert item["source"] == "nl"
    assert item["title"] == "나 혼자만 레벨업 1"
    assert item["author"] == "GIKT"
    assert item["publisher"] == "대원씨아이"
    assert item["isbn"] == "9791161370001"
    assert item["pubdate"] == "20220120"
    assert item["url"] == "https://www.nl.go.kr/book/1"
    assert item["description"] == "국립중앙도서관 요약"  # OVERVIEW, not the URL field
    # cert key must be in the request URL, never in the cache key
    assert "cert_key=cert" in calls[0]


def test_cache_hit_and_key_excludes_cert(tmp_path):
    calls = []

    def transport(url):
        calls.append(url)
        return NL_RESPONSE

    cache = _cache(tmp_path)
    nlm.search_seoji("제목", cert_key="cert1", cache=cache, transport=transport)
    res2 = nlm.search_seoji("제목", cert_key="cert2", cache=cache, transport=transport)
    assert len(calls) == 1  # cache hit even with a different cert key
    assert res2["status"] == "HIT"


def test_isbn_query(tmp_path):
    captured = {}

    def transport(url):
        captured["url"] = url
        return NL_RESPONSE

    nlm.search_seoji("", cert_key="cert", isbn="9791161370001",
                     cache=_cache(tmp_path), transport=transport)
    assert "isbn=9791161370001" in captured["url"]


def test_missing_key_disabled(tmp_path):
    res = nlm.search_seoji("제목", cert_key="", cache=_cache(tmp_path))
    assert res["status"] == "DISABLED"
    assert res["items"] == []


def test_error_response_graceful(tmp_path):
    def transport(url):
        return {"error": "bad cert"}  # no docs

    res = nlm.search_seoji("제목", cert_key="cert", cache=_cache(tmp_path),
                           transport=transport)
    assert res["status"] == "MISS"
    assert res["items"] == []


def test_tolerates_wrapped_shapes(tmp_path):
    assert nlm._extract_docs({"records": [1]}) == [1]
    assert nlm._extract_docs({"response": {"docs": [2]}}) == [2]
    assert nlm._extract_docs({"junk": True}) == []
    assert nlm._extract_docs(None) == []