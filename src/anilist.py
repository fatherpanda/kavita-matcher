"""AniList GraphQL client: rate-limited, cached, offline-testable."""
from __future__ import annotations

import json
import time
from typing import Any, Callable, Optional
from urllib import error, request

from .cache import Cache

ANILIST_URL = "https://graphql.anilist.co"
USER_AGENT = "kavita-matcher/1.0 (local manga matcher)"
DEFAULT_PACE = 60.0 / 25  # max 25 requests per minute -> 2.4s between requests

MEDIA_QUERY = """
query ($search: String) {
  Page(perPage: 20) {
    media(search: $search, type: MANGA, sort: SEARCH_MATCH) {
      id
      title { romaji english native }
      synonyms
      description(asHtml: false)
      status
      startDate { year month day }
      chapters
      volumes
      countryOfOrigin
      format
      genres
      tags { name rank isMediaSpoiler }
      staff(perPage: 8) {
        edges { role node { name { full native } } }
      }
      siteUrl
    }
  }
}
"""


class RateLimiter:
    def __init__(self, min_interval: float = DEFAULT_PACE):
        self.min_interval = min_interval
        self._last = 0.0
        self._until = 0.0  # hard block from Retry-After

    def wait(self) -> None:
        now = time.monotonic()
        target = max(self._last + self.min_interval, self._until)
        if target > now:
            time.sleep(target - now)
        self._last = time.monotonic()

    def backoff(self, seconds: float) -> None:
        self._until = max(self._until, time.monotonic() + seconds)


class RetryAfter(Exception):
    """Raised internally when the server asks us to back off (HTTP 429 / 5xx)."""

    def __init__(self, seconds: float):
        super().__init__(f"retry after {seconds}s")
        self.seconds = seconds


class AniListClient:
    def __init__(
        self,
        cache: Optional[Cache] = None,
        transport: Optional[Callable[[dict], dict]] = None,
        pace: float = DEFAULT_PACE,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.cache = cache or Cache()
        self._transport = transport
        self.limiter = RateLimiter(pace)
        self._sleep = sleep

    def search(self, query: str) -> list[dict]:
        key = Cache.key("anilist_search", query)
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        self.limiter.wait()
        body = {"query": MEDIA_QUERY, "variables": {"search": query}}
        data = self._post(body)
        results = (data.get("data") or {}).get("Page", {}).get("media") or []
        self.cache.set(key, results)
        return results

    def _post(self, body: dict, max_retries: int = 3) -> dict:
        for attempt in range(max_retries + 1):
            try:
                if self._transport is not None:
                    return self._transport(body)
                return self._http_post_raw(body)
            except RetryAfter as exc:
                self.limiter.backoff(exc.seconds)
                continue
        raise RetryAfter("gave up after retries")

    def _http_post_raw(self, body: dict) -> dict:
        req = request.Request(
            ANILIST_URL,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
            },
        )
        try:
            with request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except error.HTTPError as exc:
            if exc.code == 429:
                raise RetryAfter(self._retry_after_seconds(exc.headers.get("Retry-After")))
            if exc.code >= 500:
                raise RetryAfter(5.0)
            raise
        except error.URLError:
            raise RetryAfter(5.0)

    @staticmethod
    def _retry_after_seconds(header: Optional[str]) -> float:
        if header:
            try:
                return float(header)
            except ValueError:
                pass
        return 60.0