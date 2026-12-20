"""AniList client tests: 429/Retry-After handling + cache (fully offline)."""
from src import anilist as al
from src.cache import Cache


def _ok(media_list):
    return {"data": {"Page": {"media": media_list}}}


def test_cache_hit_avoids_second_request(tmp_path):
    calls = {"n": 0}

    def transport(body):
        calls["n"] += 1
        return _ok([{"id": 1, "title": {"romaji": "X"}}])

    cache = Cache(str(tmp_path / "cache"))
    client = al.AniListClient(cache=cache, transport=transport, pace=0)
    r1 = client.search("solo leveling")
    r2 = client.search("solo leveling")
    assert calls["n"] == 1
    assert r1 == r2


def test_429_retry_after_then_success(tmp_path):
    calls = {"n": 0}
    slept = []

    def transport(body):
        calls["n"] += 1
        if calls["n"] == 1:
            raise al.RetryAfter(7.5)
        return _ok([{"id": 2, "title": {"romaji": "Y"}}])

    cache = Cache(str(tmp_path / "cache"))
    client = al.AniListClient(cache=cache, transport=transport, pace=0, sleep=slept.append)
    # make backoff observable without real sleeping
    client.limiter.backoff = lambda s: slept.append(s)
    result = client.search("query")
    assert result[0]["id"] == 2
    assert calls["n"] == 2
    assert 7.5 in slept


def test_429_gives_up_after_max_retries(tmp_path):
    def transport(body):
        raise al.RetryAfter(0.001)

    cache = Cache(str(tmp_path / "cache"))
    client = al.AniListClient(cache=cache, transport=transport, pace=0, sleep=lambda s: None)
    try:
        client.search("query")
        assert False, "should raise"
    except al.RetryAfter:
        pass


def test_retry_after_header_parsing():
    assert al.AniListClient._retry_after_seconds("30") == 30.0
    assert al.AniListClient._retry_after_seconds(None) == 60.0
    assert al.AniListClient._retry_after_seconds("garbage") == 60.0


def test_default_pace_is_25_per_minute():
    # regression: was 25/60 (~144 req/min); must be 60/25 = 2.4s between requests
    assert al.DEFAULT_PACE == 2.4
    limiter = al.RateLimiter()
    assert limiter.min_interval == 2.4