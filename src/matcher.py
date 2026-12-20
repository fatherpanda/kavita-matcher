"""Deterministic candidate ranking + search strategy (no LLM scoring)."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Optional

from .parser import normalize_title_text

# ---- scoring weights (spec section 2) ----
W_EXACT = 60
W_FUZZY = 40
W_AUTHOR = 25
W_META = 15
MATCHED_THRESHOLD = 90
MATCHED_MARGIN = 15
REVIEW_THRESHOLD = 50
TIEBREAK_WINDOW = 15

# suffixes to strip when building query variants
_EDITION_SUFFIX_RE = re.compile(
    r"(?:\(.*?\)|\[.*?\]|新装版|complete|완결|전편|epilogue|afterword|외전|시리즈|시리즈화|\d+(?:st|nd|rd|th)\s*(?:edition|판))",
    re.IGNORECASE,
)


@dataclass
class Candidate:
    media: dict
    title_variants: list  # normalized
    score: float = 0.0
    breakdown: dict = field(default_factory=dict)

    @property
    def id(self):
        return self.media["id"]

    def display_title(self) -> str:
        t = self.media.get("title") or {}
        return t.get("romaji") or t.get("english") or t.get("native") or str(self.id)


def normalize(s: Optional[str]) -> str:
    return normalize_title_text(s or "")


def _title_variants(media: dict) -> list:
    t = media.get("title") or {}
    variants = [t.get(k) for k in ("romaji", "english", "native")]
    variants += media.get("synonyms") or []
    return [v for v in variants if v]


def _fuzzy(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def _match_exact(query_norm: str, media: dict) -> float:
    """Up to W_EXACT for exact title/synonym match."""
    if not query_norm:
        return 0.0
    best = 0.0
    for v in _title_variants(media):
        vn = normalize(v)
        if not vn:
            continue
        if vn == query_norm:
            best = W_EXACT
            break
        # containment of the full query in a longer variant counts partial
        if query_norm in vn or vn in query_norm:
            best = max(best, W_EXACT * 0.75)
    return best


def _match_fuzzy(query_norm: str, media: dict) -> float:
    best = 0.0
    for v in _title_variants(media):
        vn = normalize(v)
        if not vn:
            continue
        best = max(best, _fuzzy(query_norm, vn))
    return W_FUZZY * best


def _staff_names(media: dict) -> list:
    names = []
    for edge in (media.get("staff") or {}).get("edges") or []:
        node = edge.get("node") or {}
        name = node.get("name") or {}
        for k in ("full", "native"):
            if name.get(k):
                names.append(name[k])
    return names


def _match_author(query_author_norm: str, media: dict) -> float:
    if not query_author_norm:
        return 0.0
    for name in _staff_names(media):
        nn = normalize(name)
        if not nn:
            continue
        if query_author_norm == nn or query_author_norm in nn or nn in query_author_norm:
            return W_AUTHOR
        if _fuzzy(query_author_norm, nn) >= 0.85:
            return W_AUTHOR * 0.7
    return 0.0


def _match_meta(media: dict, year: Optional[int] = None, country: Optional[str] = None) -> float:
    score = 0.0
    if year and (media.get("startDate") or {}).get("year"):
        if abs(int(media["startDate"]["year"]) - year) <= 1:
            score += W_META / 3
    if media.get("format") in ("MANGA", "NOVEL", "ONE_SHOT", "ONESHOT"):
        score += W_META / 3
    if country and (media.get("countryOfOrigin") or "").upper() == country:
        score += W_META / 3
    return score


# language hint -> expected countryOfOrigin (EN is ambiguous: US/GB/... -> no bonus)
_COUNTRY_HINT_MAP = {
    "KR": "KR", "JP": "JP", "JA": "JP", "CN": "CN", "TW": "TW", "HK": "HK",
}


def country_from_hint(hint: str) -> Optional[str]:
    h = (hint or "").strip().upper()
    return _COUNTRY_HINT_MAP.get(h)


# ---- Korean book candidate scoring (naver / NL items) ----
BOOK_W_TITLE = 50
BOOK_W_AUTHOR = 25
BOOK_W_VOLUME = 15
BOOK_ACCEPT_SCORE = 50  # below this a book candidate is not trusted -> MISS

_VOLUME_MARKER_RE = re.compile(r"\d+\s*[권화]|v\d+|vol\.?\s*\d+|[제]\s*\d+\s*[권화]", re.IGNORECASE)


def strip_volume_suffix(title: str) -> str:
    """'나 혼자만 레벨업 3권' -> '나 혼자만 레벨업' (for title comparison).

    Handles 'N권', 'vN', and a bare trailing volume number ('... 1').
    """
    t = re.sub(r"[\s\-_(\[]*\d+\s*[권화]\s*[)\]]*\s*$", "", title or "")
    t = re.sub(r"[\s\-_(\[]*v\d+\s*[)\]]*\s*$", "", t, flags=re.IGNORECASE)
    t = re.sub(r"[\s\-_(\[]*\d+\s*[)\]]*\s*$", "", t)  # bare trailing number
    return re.sub(r"\s+", " ", t).strip()


def score_book_candidate(book: dict, clean_title: str, author: str = "",
                         volume_hint: bool = False) -> dict:
    """Deterministic score for a Korean book candidate.

    title similarity (up to 50) + author match (up to 25) + comic/volume
    marker bonus (up to 15). Returns {"total": ..., ...breakdown}.
    """
    qt = normalize(clean_title)
    bt_raw = book.get("title", "") or ""
    bt = normalize(strip_volume_suffix(bt_raw))
    title_score = 0.0
    if qt and bt:
        if qt == bt:
            title_score = 1.0
        else:
            title_score = _fuzzy(qt, bt)
            if qt in bt or bt in qt:
                title_score = max(title_score, 0.9)
    breakdown = {
        "title": round(BOOK_W_TITLE * title_score, 1),
        "author": 0.0,
        "volume": 0.0,
    }
    qa = normalize(author)
    if qa:
        ba = normalize(book.get("author", "") or "")
        if ba and (qa == ba or qa in ba or ba in qa or _fuzzy(qa, ba) >= 0.8):
            breakdown["author"] = BOOK_W_AUTHOR
    if volume_hint and _VOLUME_MARKER_RE.search(bt_raw):
        breakdown["volume"] = BOOK_W_VOLUME
    breakdown["total"] = round(sum(breakdown.values()), 1)
    return breakdown


def pick_book_candidate(items: list, clean_title: str, author: str = "",
                        volume_hint: bool = False) -> Optional[tuple]:
    """Best accepted candidate for a Korean book source.

    Returns (book_dict, score_breakdown) or None when nothing is trustworthy.
    """
    best = None
    best_total = -1.0
    for item in items or []:
        sc = score_book_candidate(item, clean_title, author, volume_hint)
        if sc["total"] > best_total:
            best_total = sc["total"]
            best = (item, sc)
    if best is None or best[1]["total"] < BOOK_ACCEPT_SCORE:
        return None
    return best


def score_candidate(media: dict, clean_title: str, author: str = "", year: Optional[int] = None,
                    country: Optional[str] = None) -> Candidate:
    qt = normalize(clean_title)
    qa = normalize(author)
    breakdown = {
        "exact": _match_exact(qt, media),
        "fuzzy": _match_fuzzy(qt, media),
        "author": _match_author(qa, media),
        "meta": _match_meta(media, year, country),
    }
    cand = Candidate(media=media, title_variants=_title_variants(media))
    cand.breakdown = breakdown
    cand.score = round(sum(breakdown.values()), 1)
    return cand


def rank(candidates: list, clean_title: str, author: str = "", year: Optional[int] = None,
         country: Optional[str] = None):
    """Accepts raw media dicts or Candidate objects. Returns (status, ranked, margin)."""
    best: dict = {}
    for c in candidates:
        media = c.media if isinstance(c, Candidate) else c
        cand = score_candidate(media, clean_title, author, year, country)
        if cand.id not in best or cand.score > best[cand.id].score:
            best[cand.id] = cand
    ranked = sorted(best.values(), key=lambda c: (-c.score, c.id))
    margin = 0.0
    if len(ranked) >= 2:
        margin = ranked[0].score - ranked[1].score
    elif ranked:
        margin = ranked[0].score  # nothing competing

    top = ranked[0] if ranked else None
    if top is None:
        return "UNMATCHED", ranked, 0.0
    if top.score >= MATCHED_THRESHOLD and margin >= MATCHED_MARGIN:
        status = "MATCHED"
    elif top.score >= REVIEW_THRESHOLD:
        status = "REVIEW"
    else:
        status = "UNMATCHED"
    return status, ranked, margin


# ---- search strategy ----

def build_queries(clean_title: str, author: str = "") -> list:
    """Ordered search queries; caller stops at first confident match."""
    queries = []
    if clean_title:
        queries.append(clean_title)
        stripped = _EDITION_SUFFIX_RE.sub("", clean_title)
        stripped = re.sub(r"\s+", " ", stripped).strip()
        if stripped and stripped != clean_title:
            queries.append(stripped)
    if author and clean_title:
        queries.append(f"{author} {clean_title}")
    return queries


def load_overrides(path: str = "overrides.json") -> dict:
    """folder/title -> anilist id mapping; always wins."""
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def check_override(overrides: dict, series_key: str, clean_title: str) -> Optional[int]:
    for key in (series_key, clean_title):
        if key in overrides:
            try:
                return int(overrides[key])
            except (ValueError, TypeError):
                continue
    return None