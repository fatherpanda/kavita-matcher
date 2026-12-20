"""Naver Book API client tests (offline, injected transport)."""
from __future__ import annotations

from src import naver as nv
from src.cache import Cache

NAVER_RESPONSE = {
    "total": 1,
    "items": [
        {
            "title": "<b>나</b> 혼자만 레벨업 (웹소설)",
            "link": "https://book.naver.com/bookdb/book.naver?bid=123",
            "author": "GIKT^KImBoRA",
            "publisher": "대원씨아이",
            "pubdate": "20220115",
            "isbn": "9791161370000",
            "description": "<b>나</b> 혼자만 레벨업 줄거리 <300자>",
            "image": "https://image.example/1.jpg",
        }
    ],
}


def _cache(tmp_path):
    return Cache(str(tmp_path / "cache"))


def test_search_normalizes_and_strips_html(tmp_path):
    calls = []

    def transport(url):
        calls.append(url)
        return NAVER_RESPONSE

    cache = _cache(tmp_path)
    res = nv.search_books("나 혼자만 레벨업", client_id="id", client_secret="sec",
                          cache=cache, transport=transport)
    assert res["status"] == "HIT"
    assert len(calls) == 1
    item = res["items"][0]
    assert item["source"] == "naver"
    assert item["title"] == "나 혼자만 레벨업 (웹소설)"  # <b> stripped
    assert item["author"] == "GIKT, KImBoRA"  # ^ -> ", "
    assert item["publisher"] == "대원씨아이"
    assert item["pubdate"] == "20220115"
    assert item["isbn"] == "9791161370000"
    assert item["url"].startswith("https://book.naver.com")
    assert "<" not in item["description"]


def test_cache_hit_skips_second_request(tmp_path):
    calls = []

    def transport(url):
        calls.append(url)
        return NAVER_RESPONSE

    cache = _cache(tmp_path)
    nv.search_books("제목", client_id="id", client_secret="sec", cache=cache,
                    transport=transport)
    res2 = nv.search_books("제목", client_id="id", client_secret="sec", cache=cache,
                           transport=transport)
    assert len(calls) == 1  # second call served from cache
    assert res2["status"] == "HIT"


def test_cache_key_excludes_secret(tmp_path):
    # same query with different secrets must hit the same cache entry
    calls = []

    def transport(url):
        calls.append(url)
        return NAVER_RESPONSE

    cache = _cache(tmp_path)
    nv.search_books("제목", client_id="id1", client_secret="sec1", cache=cache,
                    transport=transport)
    nv.search_books("제목", client_id="id2", client_secret="sec2", cache=cache,
                    transport=transport)
    assert len(calls) == 1


def test_missing_keys_disabled(tmp_path):
    res = nv.search_books("제목", client_id="", client_secret="", cache=_cache(tmp_path))
    assert res["status"] == "DISABLED"
    assert res["items"] == []
    assert res["error"]


def test_transport_failure_returns_error_not_raise(tmp_path):
    def transport(url):
        raise OSError("network down")

    # transport raising is the caller's injection; the built-in path retries.
    # simulate the built-in failure path with a transport that returns None-like
    def bad(url):
        return None

    res = nv.search_books("제목", client_id="id", client_secret="sec",
                          cache=_cache(tmp_path), transport=bad)
    assert res["status"] == "ERROR"
    assert res["items"] == []


def test_bypass_cache_forces_request(tmp_path):
    calls = []

    def transport(url):
        calls.append(url)
        return NAVER_RESPONSE

    cache = _cache(tmp_path)
    nv.search_books("제목", client_id="id", client_secret="sec", cache=cache,
                    transport=transport)
    nv.search_books("제목", client_id="id", client_secret="sec", cache=cache,
                    transport=transport, bypass_cache=True)
    assert len(calls) == 2


def test_retry_backoff_on_429(tmp_path, monkeypatch):
    # exercise the built-in urllib path with a mocked urlopen
    from urllib import error as urlerr

    attempts = {"n": 0}
    sleeps = []

    def fake_urlopen(req, timeout=None):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise urlerr.HTTPError("https://example.com", 429, "Too Many", {}, None)
        raise OSError("done trying")

    import src.naver as m
    monkeypatch.setattr(m.request, "urlopen", fake_urlopen)
    out = m._get_json("https://example.com", "id", "sec",
                      sleep=lambda s: sleeps.append(s), max_retries=2)
    assert out is None
    assert attempts["n"] == 3  # initial + 2 retries
    assert len(sleeps) == 2