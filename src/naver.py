"""Naver Book search API client (stdlib only, cached, offline-testable)."""
from __future__ import annotations

import json
import time
from typing import Callable, Optional
from urllib import error, parse, request

from .cache import Cache
from .comicinfo import strip_html

API_URL = "https://openapi.naver.com/v1/search/book.json"
USER_AGENT = "kavita-matcher/2.0"


class ProviderError(Exception):
    pass


def _norm_item(item: dict) -> dict:
    """Normalize a Naver book item to the common book dict schema."""
    return {
        "source": "naver",
        "source_id": item.get("isbn", "") or "",
        "title": strip_html(item.get("title", "") or ""),
        "author": (item.get("author", "") or "").replace("^", ", "),
        "publisher": item.get("publisher", "") or "",
        "pubdate": item.get("pubdate", "") or "",  # YYYYMMDD
        "description": strip_html(item.get("description", "") or ""),
        "isbn": item.get("isbn", "") or "",
        "image": item.get("image", "") or "",
        "url": item.get("link", "") or "",
    }


def search_books(
    query: str,
    client_id: str = "",
    client_secret: str = "",
    cache: Optional[Cache] = None,
    transport: Optional[Callable[[str], dict]] = None,
    display: int = 10,
    sleep: Callable[[float], None] = time.sleep,
    bypass_cache: bool = False,
    max_retries: int = 2,
) -> dict:
    """Search Naver books. Returns {"items": [...], "status": ..., "error": ...}.

    status: HIT | MISS | DISABLED | ERROR. Never raises for missing keys or
    API failures — the caller must be able to continue the scan.
    """
    result = {"items": [], "status": "MISS", "error": None}
    if not client_id or not client_secret:
        result["status"] = "DISABLED"
        result["error"] = "naver keys not configured"
        return result

    cache = cache or Cache()
    # cache key intentionally excludes the secret
    key = Cache.key("naver_book", query, display)
    if not bypass_cache:
        cached = cache.get(key)
        if cached is not None:
            result.update(cached)
            return result

    url = API_URL + "?" + parse.urlencode({"query": query, "display": display})
    data = _get_json(url, client_id, client_secret, transport=transport,
                      sleep=sleep, max_retries=max_retries)
    if data is None:
        result["status"] = "ERROR"
        result["error"] = "request failed"
        return result
    items = [_norm_item(it) for it in (data.get("items") or [])]
    result["items"] = items
    result["status"] = "HIT" if items else "MISS"
    cache.set(key, result)
    return result


def _get_json(url: str, client_id: str, client_secret: str,
              transport: Optional[Callable[[str], dict]] = None,
              sleep: Callable[[float], None] = time.sleep,
              max_retries: int = 2) -> Optional[dict]:
    if transport is not None:
        return transport(url)
    for attempt in range(max_retries + 1):
        req = request.Request(url, headers={
            "X-Naver-Client-Id": client_id,
            "X-Naver-Client-Secret": client_secret,
            "User-Agent": USER_AGENT,
        })
        try:
            with request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and attempt < max_retries:
                sleep(1.0 * (attempt + 1))
                continue
            return None
        except (error.URLError, OSError, json.JSONDecodeError):
            if attempt < max_retries:
                sleep(1.0 * (attempt + 1))
                continue
            return None
    return None