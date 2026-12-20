"""National Library of Korea (국립중앙도서관) Open API client.

Stdlib only, cached, offline-testable. Never raises for missing keys or
API failures — returns a status dict so scans can continue.
"""
from __future__ import annotations

import json
import time
from typing import Callable, Optional
from urllib import error, parse, request

from .cache import Cache

API_URL = "https://www.nl.go.kr/seoji/SearchApi.do"
USER_AGENT = "kavita-matcher/2.0"

# fields that may carry a short synopsis (excluding BOOK_INTRODUCTION_URL)
_SUMMARY_FIELDS = ("OVERVIEW", "CONTENTS", "DESCRIPTION", "BOOK_INTRODUCTION", "SUMMARY")


def _extract_docs(data: dict) -> list:
    """Tolerate the various shapes the API wraps its list in."""
    if not isinstance(data, dict):
        return []
    for path in (("docs",), ("records",), ("data",), ("response", "docs"),
                 ("result", "docs"), ("response", "records")):
        node = data
        ok = True
        for p in path:
            if isinstance(node, dict) and p in node:
                node = node[p]
            else:
                ok = False
                break
        if ok and isinstance(node, list):
            return node
    return []


def _norm_doc(doc: dict) -> dict:
    source_id = (
        doc.get("EA_ISBN") or doc.get("SET_ISBN") or doc.get("TITLE_URL") or ""
    )
    summary = ""
    for field in _SUMMARY_FIELDS:
        value = doc.get(field)
        if value and "URL" not in field.upper():
            summary = str(value)
            break
    return {
        "source": "nl",
        "source_id": str(source_id),
        "title": doc.get("TITLE", "") or "",
        "author": doc.get("AUTHOR", "") or "",
        "publisher": doc.get("PUBLISHER", "") or "",
        "pubdate": doc.get("REAL_PUBLISH_DATE") or doc.get("PUBLISH_PREDATE") or "",
        "description": summary,
        "isbn": doc.get("EA_ISBN") or doc.get("SET_ISBN") or "",
        "image": "",
        "url": doc.get("TITLE_URL", "") or "",
    }


def search_seoji(
    query: str,
    cert_key: str = "",
    cache: Optional[Cache] = None,
    transport: Optional[Callable[[str], dict]] = None,
    page_no: int = 1,
    page_size: int = 10,
    isbn: Optional[str] = None,
    sleep: Callable[[float], None] = time.sleep,
    bypass_cache: bool = False,
    max_retries: int = 2,
) -> dict:
    """Search the NL open API by title or ISBN.

    Returns {"items": [...], "status": HIT|MISS|DISABLED|ERROR, "error": ...}.
    """
    result = {"items": [], "status": "MISS", "error": None}
    if not cert_key:
        result["status"] = "DISABLED"
        result["error"] = "nl cert key not configured"
        return result

    cache = cache or Cache()
    # cache key intentionally excludes cert_key
    key = Cache.key("nl_seoji", isbn or query, page_no, page_size)
    if not bypass_cache:
        cached = cache.get(key)
        if cached is not None:
            result.update(cached)
            return result

    params = {
        "cert_key": cert_key,
        "result_style": "json",
        "page_no": str(page_no),
        "page_size": str(page_size),
    }
    if isbn:
        params["isbn"] = isbn
    else:
        params["title"] = query
    url = API_URL + "?" + parse.urlencode(params)

    data = _get_json(url, transport=transport, sleep=sleep, max_retries=max_retries)
    if data is None:
        result["status"] = "ERROR"
        result["error"] = "request failed"
        return result
    docs = _extract_docs(data)
    items = [_norm_doc(d) for d in docs if isinstance(d, dict)]
    result["items"] = items
    result["status"] = "HIT" if items else "MISS"
    cache.set(key, result)
    return result


def _get_json(url: str, transport: Optional[Callable[[str], dict]] = None,
              sleep: Callable[[float], None] = time.sleep,
              max_retries: int = 2) -> Optional[dict]:
    if transport is not None:
        return transport(url)
    for attempt in range(max_retries + 1):
        req = request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with request.urlopen(req, timeout=20) as resp:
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