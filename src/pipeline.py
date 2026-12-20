"""Orchestrator: scan -> group -> match per series -> ComicInfo per file -> report."""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Optional

from . import anilist as al
from . import archive as arch
from . import comicinfo as ci
from . import matcher as mt
from . import nl as nlm
from . import naver as nv
from . import parser as ps
from .cache import Cache
from .llm import LLMClient, LLMUnavailable

OUTPUT_DIR = "output"
XML_DIR = os.path.join(OUTPUT_DIR, "xml")

SYSTEM_NORMALIZE = (
    "You normalize Korean manga/comic filenames. Reply with ONLY a JSON object: "
    '{"clean_title": string, "author": string, "unit_type": "volume"|"chapter"|"unknown", "number": number|null}. '
    "No markdown, no explanation."
)
SYSTEM_TIEBREAK = (
    "You pick which AniList manga best matches a series. Reply with ONLY JSON: "
    '{"choice_id": number, "reason": string}. No markdown.'
)
SYSTEM_TRANSLATE = "You translate manga synopses into natural Korean. Output only the Korean translation."
STRICT_TRANSLATE = (
    "Translate into natural Korean. HARD RULE: the output must contain ZERO Hanja (Chinese) "
    "characters and ZERO Japanese kana. Hangul only. Output only the translation."
)


@dataclass
class SeriesResult:
    key: str
    folder: str
    clean_title: str = ""
    author: str = ""
    status: str = "UNMATCHED"
    anilist_id: Optional[int] = None
    score: float = 0.0
    margin: float = 0.0
    breakdown: dict = field(default_factory=dict)
    candidates: list = field(default_factory=list)
    tiebreak: Optional[dict] = None
    synopsis_ko: str = ""
    synopsis_flag: str = ""  # "" | "REVIEW" (english kept) | "RETRY"
    normalized_by_llm: bool = False
    needs_review: bool = False
    files: list = field(default_factory=list)
    media: Optional[dict] = None
    # --- v3: multi-source provenance ---
    sources: dict = field(default_factory=dict)          # provider -> {status,id,title,url,error}
    field_sources: dict = field(default_factory=dict)    # xml field -> provider name
    book: Optional[dict] = None                          # merged Korean book info (naver/nl)
    updated_at: str = ""
    source_library: str = ""
    xml_kwargs: dict = field(default_factory=dict)       # ComicInfo overrides from merge


def run_scan(
    target_dir: str,
    llm: Optional[LLMClient] = None,
    use_llm: bool = True,
    resume: bool = False,
    limit: Optional[int] = None,
    only: Optional[str] = None,
    overrides_path: str = "overrides.json",
    output_dir: str = OUTPUT_DIR,
    volume_as_number: bool = False,
    anilist_transport=None,
    anilist_pace: float = al.DEFAULT_PACE,
    settings: Optional[dict] = None,
    naver_transport=None,
    nl_transport=None,
    sleep=time.sleep,
    merge_existing: Optional[dict] = None,
) -> dict:
    xml_dir = os.path.join(output_dir, "xml")
    cache = Cache(os.path.join(output_dir, "cache"))
    anilist = al.AniListClient(cache=cache, transport=anilist_transport, pace=anilist_pace)
    overrides = mt.load_overrides(overrides_path)
    settings = settings or {}
    target_abs = os.path.abspath(target_dir)
    now = time.strftime("%Y-%m-%dT%H:%M:%S")

    files = ps.scan_dir(target_dir, limit=limit, only=only)
    groups = ps.group_series(files)

    report = {
        "generated_at": now,
        "target": target_abs,
        "llm_enabled": use_llm and llm is not None,
        "series": [],
    }

    # series kept from a previous aggregate report (keyed by library+key)
    kept: dict = {}
    if merge_existing:
        for s in merge_existing.get("series", []):
            kept[(s.get("source_library") or s.get("target", ""), s.get("key"))] = s

    for key, group_files in sorted(groups.items()):
        sr = _process_series(
            key, group_files, llm=llm if use_llm else None, anilist=anilist,
            overrides=overrides, cache=cache, resume=resume,
            settings=settings, naver_transport=naver_transport, nl_transport=nl_transport,
            sleep=sleep,
        )
        _write_xml_files(sr, xml_dir, volume_as_number=volume_as_number,
                         kwargs=sr.xml_kwargs)
        entry = _series_to_dict(sr)
        entry["source_library"] = target_abs
        entry["updated_at"] = now
        report["series"].append(entry)
        kept.pop((target_abs, key), None)

    if merge_existing:
        report["series"].extend(kept.values())

    os.makedirs(output_dir, exist_ok=True)
    _write_json(report, os.path.join(output_dir, "report.json"))
    _write_md(report, os.path.join(output_dir, "report.md"))
    return report


# ---- refresh / apply helpers (used by the web server and CLI) ----

def load_report(output_dir: str = OUTPUT_DIR) -> Optional[dict]:
    path = os.path.join(output_dir, "report.json")
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _save_report(report: dict, output_dir: str = OUTPUT_DIR) -> None:
    os.makedirs(output_dir, exist_ok=True)
    _write_json(report, os.path.join(output_dir, "report.json"))
    _write_md(report, os.path.join(output_dir, "report.md"))


def refresh_series(key: str, output_dir: str = OUTPUT_DIR, settings: Optional[dict] = None,
                   overrides_path: str = "overrides.json", llm: Optional[LLMClient] = None,
                   anilist_transport=None, naver_transport=None, nl_transport=None,
                   anilist_pace: float = al.DEFAULT_PACE, sleep=time.sleep,
                   bypass_cache: bool = False, providers: Optional[list] = None,
                   volume_as_number: bool = False) -> Optional[dict]:
    """Re-query one series by key and update report.json + xml in place."""
    report = load_report(output_dir)
    if report is None:
        return None
    entry = next((s for s in report["series"] if s.get("key") == key), None)
    if entry is None:
        return None
    target = entry.get("source_library") or report.get("target") or "."
    settings = dict(settings or {})
    if providers:
        settings["provider_priority"] = list(providers)

    cache = Cache(os.path.join(output_dir, "cache"))
    anilist = al.AniListClient(cache=cache, transport=anilist_transport, pace=anilist_pace)
    overrides = mt.load_overrides(overrides_path)

    files = ps.scan_dir(target)
    groups = ps.group_series(files)
    group_files = groups.get(key)
    if not group_files:
        return None

    sr = _process_series(
        key, group_files, llm=llm, anilist=anilist, overrides=overrides, cache=cache,
        resume=False, settings=settings, naver_transport=naver_transport,
        nl_transport=nl_transport, sleep=sleep, bypass_cache=bypass_cache,
    )
    _write_xml_files(sr, os.path.join(output_dir, "xml"),
                     volume_as_number=volume_as_number, kwargs=sr.xml_kwargs)
    updated = _series_to_dict(sr)
    updated["source_library"] = entry.get("source_library", target)
    updated["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    report["series"] = [updated if s.get("key") == key else s for s in report["series"]]
    report["generated_at"] = updated["updated_at"]
    _save_report(report, output_dir)
    return updated


def refresh_all(output_dir: str = OUTPUT_DIR, settings: Optional[dict] = None, **kwargs) -> list:
    """Refresh every series in the current report (bypass_cache via kwargs)."""
    report = load_report(output_dir)
    if report is None:
        return []
    out = []
    for s in list(report.get("series", [])):
        entry = refresh_series(s["key"], output_dir=output_dir, settings=settings, **kwargs)
        if entry:
            out.append(entry)
    return out


def is_within(path: str, dirs: list) -> bool:
    """True when realpath(path) is inside one of dirs (web path-traversal guard)."""
    try:
        real = os.path.realpath(path)
    except OSError:
        return False
    for d in dirs or []:
        try:
            rd = os.path.realpath(d)
        except OSError:
            continue
        if real == rd or real.startswith(rd + os.sep):
            return True
    return False


def apply_series(report: dict, keys: Optional[list] = None, backup_dir: str = "",
                 force: bool = False, dry_run: bool = False,
                 allowed_dirs: Optional[list] = None) -> dict:
    """Apply MATCHED series from a report. Returns {applied, skipped, reasons}."""
    applied = skipped = 0
    reasons: list = []
    for s in report.get("series", []):
        if keys is not None and s.get("key") not in keys:
            continue
        if s.get("status") != "MATCHED":
            skipped += len(s.get("files", []))
            continue
        for f in s.get("files", []):
            path = f["path"]
            if allowed_dirs is not None and not is_within(path, allowed_dirs):
                reasons.append(f"path outside libraries: {path}")
                skipped += 1
                continue
            if not os.path.exists(path):
                reasons.append(f"missing: {path}")
                skipped += 1
                continue
            if f.get("ext", "").lower() == ".cbr":
                reasons.append(f"cbr (report only): {path}")
                skipped += 1
                continue
            if f.get("is_range"):
                reasons.append(f"range archive: {path}")
                skipped += 1
                continue
            if not arch.snapshot_matches(path, f.get("snapshot") or {}):
                reasons.append(f"changed since scan: {path}")
                skipped += 1
                continue
            xml_path = f.get("xml_path")
            if not xml_path or not os.path.exists(xml_path):
                reasons.append(f"no generated xml: {path}")
                skipped += 1
                continue
            if dry_run:
                applied += 1
                reasons.append(f"dry-run would apply: {path}")
                continue
            _apply_xml(path, xml_path, backup_dir, force=force)
            applied += 1
            reasons.append(f"applied: {path}")
    return {"applied": applied, "skipped": skipped, "reasons": reasons}


def _apply_xml(archive_path: str, xml_path: str, backup_dir: str, force: bool = False) -> None:
    import xml.etree.ElementTree as ET

    with open(xml_path, "rb") as fh:
        new_bytes = fh.read()
    new_root = ET.fromstring(new_bytes)
    existing_bytes = arch.read_comicinfo(archive_path)
    if existing_bytes is not None:
        existing_root = ET.fromstring(existing_bytes)
        merged = ci.merge_existing(existing_root, new_root, force=force)
        new_bytes = ci.serialize(merged)
    arch.rewrite_archive(archive_path, new_bytes, backup_dir=backup_dir or None)


def _process_series(key, group_files, llm, anilist, overrides, cache, resume,
                    settings=None, naver_transport=None, nl_transport=None,
                    sleep=time.sleep, bypass_cache=False) -> SeriesResult:
    sr = SeriesResult(key=key, folder=group_files[0].folder_title)

    # representative title: most common non-empty clean title
    titles = [f.clean_title for f in group_files if f.clean_title]
    if titles:
        sr.clean_title = max(set(titles), key=titles.count)
    else:
        sr.clean_title = key
    authors = [f.author for f in group_files if f.author]
    if authors:
        sr.author = max(set(authors), key=authors.count)
    sr.files = group_files

    # country consistency hint from language tags (e.g. [JP] -> countryOfOrigin JP)
    hints = [f.language_hint for f in group_files if f.language_hint]
    country = mt.country_from_hint(hints[0]) if hints else None

    # ---- 1. LLM normalization when ambiguous ----
    if llm is not None and any(f.ambiguous for f in group_files):
        _llm_normalize(sr, llm, cache)

    if not sr.clean_title:
        sr.status = "UNMATCHED"
        sr.needs_review = True
        sr.sources["anilist"] = _anilist_source("MISS")
        return sr

    # ---- 2. manual override always wins ----
    ov_id = mt.check_override(overrides, sr.key, sr.clean_title)
    if ov_id is not None:
        # fetch the media for override (cached)
        found = _fetch_by_id(anilist, ov_id, cache)
        if found is not None:
            sr.media = found
            sr.anilist_id = found["id"]
            sr.status = "MATCHED"
            sr.score = 100.0
            sr.margin = 100.0
            sr.breakdown = {"override": 100}
            sr.sources["anilist"] = _anilist_source("OVERRIDE", found)
            _fill_summary(sr, llm, cache)
            sr.xml_kwargs = _merge_kwargs(sr)
            return sr

    # ---- 2.5 Korean book sources (only configured providers) ----
    sr.sources, sr.book = _query_korean_books(
        sr, settings or {}, cache, naver_transport, nl_transport, sleep, bypass_cache)

    # ---- 3. search strategy ----
    queries = mt.build_queries(sr.clean_title, sr.author)
    candidates: dict = {}
    for q in queries:
        for media in anilist.search(q):
            candidates.setdefault(media["id"], media)
        if not candidates:
            continue
        status, ranked, margin = mt.rank(list(candidates.values()), sr.clean_title, sr.author,
                                         country=country)
        top = ranked[0]
        if top.score >= mt.MATCHED_THRESHOLD and margin >= mt.MATCHED_MARGIN:
            break  # confident match found
        if len(candidates) >= 60:
            break

    if not candidates:
        sr.sources["anilist"] = _anilist_source("MISS")
        # no AniList match: a trusted Korean book match still produces data (REVIEW)
        if sr.book:
            sr.status = "REVIEW"
            sr.needs_review = True
            _fill_summary(sr, llm, cache)
            sr.xml_kwargs = _merge_kwargs(sr)
            return sr
        sr.status = "UNMATCHED"
        sr.needs_review = True
        return sr

    status, ranked, margin = mt.rank(list(candidates.values()), sr.clean_title, sr.author,
                                     country=country)
    sr.candidates = ranked[:5]

    # ---- 4. LLM tie-break when top two are within the window ----
    if status != "MATCHED" and len(ranked) >= 2 and margin < mt.TIEBREAK_WINDOW:
        tb = _llm_tiebreak(sr, ranked, llm, cache)
        if tb is not None:
            chosen = next((c for c in ranked if c.id == tb["choice_id"]), None)
            if chosen:
                sr.tiebreak = tb
                ranked = [chosen] + [c for c in ranked if c.id != chosen.id]
                status = "MATCHED" if chosen.score >= mt.MATCHED_THRESHOLD else "REVIEW"
        elif status == "REVIEW":
            sr.needs_review = True

    if ranked:
        top = ranked[0]
        sr.status = status
        sr.anilist_id = top.id
        sr.media = top.media
        sr.score = top.score
        sr.margin = margin
        sr.breakdown = top.breakdown
        if status == "REVIEW":
            sr.needs_review = True
    else:
        sr.status = status
    _fill_summary(sr, llm, cache)
    sr.xml_kwargs = _merge_kwargs(sr)
    return sr


# ---- Korean book sources (naver / NL) ----

def _query_korean_books(sr: SeriesResult, settings: dict, cache: Cache,
                        naver_transport, nl_transport, sleep, bypass_cache):
    """Query configured Korean book providers in priority order.

    Returns (sources_dict, best_book_or_None). Never raises.
    """
    sources: dict = {}
    volume_hint = any(f.unit_type == "volume" for f in sr.files)
    book = None

    priority = settings.get("provider_priority") or ["naver", "nl", "anilist"]
    for provider in [p for p in priority if p in ("naver", "nl")]:
        if book is not None:
            break  # first HIT in priority order wins
        if provider == "naver":
            res = nv.search_books(
                sr.clean_title,
                client_id=settings.get("naver_client_id", ""),
                client_secret=settings.get("naver_client_secret", ""),
                cache=cache, transport=naver_transport, sleep=sleep,
                bypass_cache=bypass_cache,
            )
        else:
            res = nlm.search_seoji(
                sr.clean_title,
                cert_key=settings.get("nl_cert_key", ""),
                cache=cache, transport=nl_transport, sleep=sleep,
                bypass_cache=bypass_cache,
            )
        picked = mt.pick_book_candidate(res.get("items") or [], sr.clean_title,
                                        sr.author, volume_hint=volume_hint)
        if picked:
            item, score = picked
            sources[provider] = {"status": "HIT", "id": item.get("source_id", ""),
                                 "title": item.get("title", ""), "url": item.get("url", ""),
                                 "score": score.get("total"), "error": None}
            if book is None:
                book = item
        else:
            sources[provider] = {"status": res.get("status", "MISS"),
                                 "id": None, "title": None, "url": None,
                                 "error": res.get("error")}

    # enrich the winning book with the other provider (bibliographic details)
    if book is not None:
        other = "nl" if sources.get("naver", {}).get("status") == "HIT" else "naver"
        isbn = book.get("isbn") or ""
        filled: dict = {}

        def _fill(target: dict, src_name: str):
            for field in ("publisher", "pubdate", "isbn"):
                if not target.get(field) and src_name.get(field):
                    target[field] = src_name[field]
                    filled[field] = other

        if other == "nl" and settings.get("nl_cert_key"):
            res = nlm.search_seoji(sr.clean_title, isbn=isbn or None,
                                   cert_key=settings["nl_cert_key"],
                                   cache=cache, transport=nl_transport, sleep=sleep,
                                   bypass_cache=bypass_cache)
            if res.get("items"):
                nl_item = res["items"][0]
                _fill(book, nl_item)
                sources["nl"] = {"status": "HIT", "id": nl_item.get("source_id", ""),
                                 "title": nl_item.get("title", ""),
                                 "url": nl_item.get("url", ""), "error": None}
            else:
                sources.setdefault("nl", {"status": res.get("status", "MISS"),
                                          "id": None, "title": None, "url": None,
                                          "error": res.get("error")})
        elif other == "naver" and settings.get("naver_client_id"):
            res = nv.search_books(
                sr.clean_title,
                client_id=settings["naver_client_id"],
                client_secret=settings["naver_client_secret"],
                cache=cache, transport=naver_transport, sleep=sleep,
                bypass_cache=bypass_cache)
            picked = mt.pick_book_candidate(res.get("items") or [], sr.clean_title,
                                            sr.author, volume_hint=volume_hint)
            if picked:
                item, score = picked
                _fill(book, item)
                sources["naver"] = {"status": "HIT", "id": item.get("source_id", ""),
                                    "title": item.get("title", ""),
                                    "url": item.get("url", ""),
                                    "score": score.get("total"), "error": None}
            else:
                sources.setdefault("naver", {"status": res.get("status", "MISS"),
                                             "id": None, "title": None, "url": None,
                                             "error": res.get("error")})
        if filled:
            book["_field_sources"] = filled

    # providers that were never queried (no key / lower priority) -> DISABLED
    for provider in ("naver", "nl"):
        sources.setdefault(provider, {"status": "DISABLED", "id": None, "title": None,
                                      "url": None, "error": "not queried"})
    return sources, book


_DATE_RE = re.compile(r"(\d{4})\D*(\d{1,2})?\D*(\d{1,2})?")


def _parse_pubdate(pubdate: str) -> Optional[tuple]:
    """'20200315' or '2020-03-15' -> (2020, 3, 15) or None."""
    if not pubdate:
        return None
    m = _DATE_RE.search(str(pubdate))
    if not m:
        return None
    y = int(m.group(1))
    mo = int(m.group(2)) if m.group(2) else None
    d = int(m.group(3)) if m.group(3) else None
    return (y, mo, d)


def _anilist_source(status: str, media: Optional[dict] = None) -> dict:
    if media is None:
        return {"status": status, "id": None, "title": None, "url": None, "error": None}
    t = media.get("title") or {}
    return {
        "status": status,
        "id": media.get("id"),
        "title": t.get("romaji") or t.get("native") or t.get("english") or "",
        "url": media.get("siteUrl"),
        "error": None,
    }


def _merge_kwargs(sr: SeriesResult) -> dict:
    """Build ComicInfo overrides from the merged Korean book info + provenance."""
    kwargs: dict = {}
    fs: dict = dict(sr.field_sources)  # keep Summary recorded by _fill_summary
    book = sr.book or {}
    bsrc = book.get("source")

    # record the AniList provenance (HIT when media was matched)
    if sr.media:
        sr.sources["anilist"] = _anilist_source("HIT", sr.media)
    else:
        sr.sources.setdefault("anilist", _anilist_source("MISS"))

    if sr.media:
        fs["Genre"] = fs["Tags"] = fs["SeriesSort"] = fs["Count"] = "anilist"
        writers, pencillers = ci.staff_roles(sr.media)
        fs["Writer"] = "anilist" if writers else (bsrc or "anilist")
        fs["Penciller"] = "anilist" if pencillers else (bsrc or "anilist")
        if sr.media.get("siteUrl"):
            fs["Web"] = "anilist"
        else:
            fs["Web"] = bsrc or "anilist"
            if book.get("url"):
                kwargs["web"] = book["url"]
    else:
        fs["Web"] = bsrc or "local"
        fs["Writer"] = bsrc or "local"

    # Year/Month/Day: Korean pubdate wins, else AniList startDate
    field_src = book.get("_field_sources") or {}
    date = _parse_pubdate(book.get("pubdate", ""))
    if date:
        kwargs["date"] = date
        ysrc = field_src.get("pubdate", bsrc)
        fs["Year"] = fs["Month"] = fs["Day"] = ysrc or "anilist"
    elif sr.media and (sr.media.get("startDate") or {}).get("year"):
        fs["Year"] = "anilist"
    elif bsrc:
        fs["Year"] = bsrc

    if book.get("publisher"):
        kwargs["publisher"] = book["publisher"]
        fs["Publisher"] = field_src.get("publisher", bsrc)
    if book.get("author"):
        kwargs["writer_fallback"] = book["author"]
        kwargs["penciller_fallback"] = book["author"]

    fs["Series"] = bsrc if book else "local"
    sr.field_sources = fs

    # Notes: used-source summary per spec 4.1
    parts = [f"anilist:{sr.anilist_id or 'NA'}"]
    for name in ("naver", "nl"):
        info = sr.sources.get(name) or {}
        sid = info.get("id") if info.get("status") == "HIT" else "-"
        parts.append(f"{name}:{sid or '-'}")
    parts.append(f"score:{int(sr.score)}")
    kwargs["notes"] = "kavita-matcher " + " ".join(parts)
    return kwargs


def _fill_summary(sr: SeriesResult, llm: Optional[LLMClient], cache: Cache) -> None:
    """Summary priority: Korean book description -> LLM-translated AniList -> AniList english."""
    book_desc = (sr.book or {}).get("description", "") or ""
    if book_desc.strip():
        sr.synopsis_ko = book_desc
        sr.field_sources["Summary"] = (sr.book or {}).get("source", "local")
        return
    _translate_series(sr, llm, cache)


def _llm_normalize(sr: SeriesResult, llm: LLMClient, cache: Cache) -> None:
    sample = sr.files[0]
    prompt = (
        f"folder: {sr.folder or '(none)'}\nfilename: {sample.filename}\n"
        f"regex result: title={sr.clean_title!r} author={sr.author!r} "
        f"unit={sample.unit_type} number={sample.number}"
    )
    key = Cache.key("llm_normalize", llm.model or "auto", prompt)
    out = cache.get(key)
    if out is None:
        out = llm.chat_json(SYSTEM_NORMALIZE, prompt)
        if out is not None:
            cache.set(key, out)
    if not isinstance(out, dict):
        sr.needs_review = True  # invalid JSON -> keep regex, flag REVIEW
        return
    try:
        if out.get("clean_title"):
            sr.clean_title = str(out["clean_title"]).strip()
        if out.get("author"):
            sr.author = str(out["author"]).strip()
        ut = out.get("unit_type")
        if ut in ("volume", "chapter", "unknown"):
            for f in sr.files:
                f.unit_type = ut
        if out.get("number") is not None:
            num = float(out["number"])
            for f in sr.files:
                if f.number is None:
                    f.number = num
        sr.normalized_by_llm = True
    except (TypeError, ValueError):
        sr.needs_review = True


def _llm_tiebreak(sr: SeriesResult, ranked: list, llm: Optional[LLMClient], cache: Cache) -> Optional[dict]:
    if llm is None:
        return None
    top, second = ranked[0], ranked[1]

    def summarize(c):
        t = c.media.get("title") or {}
        return {
            "id": c.id,
            "title": {k: t.get(k) for k in ("romaji", "english", "native")},
            "year": (c.media.get("startDate") or {}).get("year"),
            "score": c.score,
        }

    prompt = (
        f"series title: {sr.clean_title!r}, author: {sr.author!r}\n"
        f"candidates:\nA: {summarize(top)}\nB: {summarize(second)}\n"
        "Which one is the same work? Reply JSON only."
    )
    key = Cache.key("llm_tiebreak", llm.model or "auto", prompt)
    out = cache.get(key)
    if out is None:
        out = llm.chat_json(SYSTEM_TIEBREAK, prompt)
        if out is not None:
            cache.set(key, out)
    if not isinstance(out, dict) or out.get("choice_id") is None:
        return None  # unavailable/invalid -> keep REVIEW
    choice = out["choice_id"]
    for c in ranked:
        if c.id == choice:
            return {"choice_id": choice, "reason": out.get("reason", "")}
    return None


def _fetch_by_id(anilist: al.AniListClient, media_id: int, cache: Cache) -> Optional[dict]:
    """Fetch one media by id via the search cache or direct query (best-effort)."""
    key = Cache.key("anilist_by_id", media_id)
    cached = cache.get(key)
    if cached is not None:
        return cached
    body = {
        "query": "query ($id: Int) { Media(id: $id, type: MANGA) { id title { romaji english native } "
                 "synonyms description(asHtml: false) status startDate { year month day } chapters volumes "
                 "countryOfOrigin format genres tags { name rank isMediaSpoiler } "
                 "staff(perPage: 8) { edges { role node { name { full native } } } } siteUrl } }",
        "variables": {"id": media_id},
    }
    try:
        data = anilist._post(body)
        media = (data.get("data") or {}).get("Media")
        if media:
            cache.set(key, media)
            return media
    except Exception:  # noqa: BLE001
        pass
    return None


def _translate_series(sr: SeriesResult, llm: Optional[LLMClient], cache: Cache) -> None:
    if sr.media is None:
        return
    src = ci.strip_html(sr.media.get("description") or "")
    if not src:
        sr.synopsis_ko = ""
        return
    if llm is None:
        sr.synopsis_ko = src  # keep english when LLM disabled
        sr.field_sources["Summary"] = "anilist"
        return

    prompt = f"Translate this synopsis to Korean:\n\n{src[:4000]}"
    key = Cache.key("llm_translate", llm.model or "auto", prompt)
    out = cache.get(key)
    if out is None:
        out = llm.chat_text(SYSTEM_TRANSLATE, prompt)
        if out:
            cache.set(key, out)

    text = (out or "").strip()
    if ci.validate_translation(text):
        sr.synopsis_ko = text
        sr.field_sources["Summary"] = "llm"
        return
    # retry once with stricter prompt
    key2 = Cache.key("llm_translate_strict", llm.model or "auto", prompt)
    out2 = cache.get(key2)
    if out2 is None:
        out2 = llm.chat_text(STRICT_TRANSLATE, prompt)
        if out2:
            cache.set(key2, out2)
    text2 = (out2 or "").strip()
    if ci.validate_translation(text2):
        sr.synopsis_ko = text2
        sr.synopsis_flag = "RETRY_OK"
        sr.field_sources["Summary"] = "llm"
        return
    # still contaminated -> keep english, flag REVIEW
    sr.synopsis_ko = src
    sr.synopsis_flag = "REVIEW"
    sr.needs_review = True
    sr.field_sources["Summary"] = "anilist"


# ---- XML generation ----

def _file_title(sr: SeriesResult, f: ps.ParsedFile, volume_as_number: bool = False) -> tuple:
    """Return (title, number_str, volume_str) for one archive."""
    series = sr.clean_title
    if f.is_range:
        start = ci.fmt_number(f.number_start)
        end = ci.fmt_number(f.number_end)
        return f"{series} {start}-{end}권", start, start
    if f.number is not None:
        num = ci.fmt_number(f.number)
        if f.unit_type == "volume":
            if volume_as_number:
                return f"{series} {num}권", num, num
            return f"{series} {num}권", None, num
        return f"{series} {num}화", num, None
    return series, None, None


def _write_xml_files(sr: SeriesResult, xml_dir: str, volume_as_number: bool = False,
                     kwargs: Optional[dict] = None) -> None:
    kwargs = kwargs or {}
    for f in sr.files:
        title, number, volume = _file_title(sr, f, volume_as_number)
        page_count = arch.count_pages(f.path) if f.ext in (".cbz", ".zip") else None
        notes = kwargs.get("notes") or _default_notes(sr)
        count = None
        if sr.media and (sr.media.get("status") == "FINISHED"):
            if f.unit_type == "volume" and sr.media.get("volumes"):
                count = str(sr.media["volumes"])
            elif sr.media.get("chapters"):
                count = str(sr.media["chapters"])
        lang = f.language_hint or "ko"
        root = ci.comicinfo_element(
            sr.media or {},
            series_title=series_display(sr),
            title=title,
            number=number,
            volume=volume,
            summary=sr.synopsis_ko,
            page_count=page_count,
            language=lang,
            notes=notes,
            count=count,
            publisher=kwargs.get("publisher"),
            web=kwargs.get("web"),
            date=kwargs.get("date"),
            writer_fallback=kwargs.get("writer_fallback"),
            penciller_fallback=kwargs.get("penciller_fallback"),
        )
        out_dir = os.path.join(xml_dir, _safe_dir(sr.key or series_display(sr)), f.stem)
        os.makedirs(out_dir, exist_ok=True)
        with open(os.path.join(out_dir, "ComicInfo.xml"), "wb") as fh:
            fh.write(ci.serialize(root))
        f.xml_path = os.path.join(out_dir, "ComicInfo.xml")
        if f.is_range:
            f.needs_review = True


def _default_notes(sr: SeriesResult) -> str:
    return f"kavita-matcher anilist:{sr.anilist_id or 'NA'} score:{int(sr.score)}"


def series_display(sr: SeriesResult) -> str:
    return sr.clean_title or sr.key


def _safe_dir(name: str) -> str:
    return "".join(c for c in name if c not in '\\/:*?"<>|').strip() or "series"


# ---- report ----

def _series_to_dict(sr: SeriesResult) -> dict:
    return {
        "key": sr.key,
        "folder": sr.folder,
        "clean_title": sr.clean_title,
        "author": sr.author,
        "status": sr.status,
        "anilist_id": sr.anilist_id,
        "score": sr.score,
        "margin": sr.margin,
        "breakdown": sr.breakdown,
        "tiebreak": sr.tiebreak,
        "synopsis_flag": sr.synopsis_flag,
        "normalized_by_llm": sr.normalized_by_llm,
        "needs_review": sr.needs_review,
        "sources": sr.sources,
        "field_sources": sr.field_sources,
        "book": sr.book,
        "updated_at": sr.updated_at,
        "source_library": sr.source_library,
        "media": {
            "title": (sr.media or {}).get("title"),
            "status": (sr.media or {}).get("status"),
            "siteUrl": (sr.media or {}).get("siteUrl"),
        } if sr.media else None,
        "files": [
            {
                "path": f.path,
                "stem": f.stem,
                "ext": f.ext,
                "is_range": f.is_range,
                "needs_review": f.needs_review,
                "xml_path": getattr(f, "xml_path", None),
                "snapshot": arch.file_snapshot(f.path),
            }
            for f in sr.files
        ],
    }


def _write_json(report: dict, path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    import json

    with open(path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)


def _write_md(report: dict, path: str) -> None:
    lines = ["# kavita-matcher scan report", ""]
    lines.append(f"- generated: {report['generated_at']}")
    lines.append(f"- target: {report['target']}")
    lines.append(f"- LLM enabled: {report['llm_enabled']}")
    counts = {}
    for s in report["series"]:
        counts[s["status"]] = counts.get(s["status"], 0) + 1
    lines.append(f"- series: {len(report['series'])} ({', '.join(f'{k}: {v}' for k, v in sorted(counts.items()))})")
    lines.append("")
    for s in report["series"]:
        flag = " ⚠REVIEW" if s["needs_review"] else ""
        lines.append(f"## [{s['status']}] {s['clean_title']}{flag}")
        lines.append(f"- key: `{s['key']}`")
        if s["anilist_id"]:
            lines.append(f"- AniList: {s['anilist_id']} score={s['score']} margin={s['margin']}")
            if s.get("media", {}).get("siteUrl"):
                lines.append(f"- url: {s['media']['siteUrl']}")
        if s["breakdown"]:
            lines.append(f"- breakdown: {s['breakdown']}")
        if s["tiebreak"]:
            lines.append(f"- tiebreak: chose {s['tiebreak'].get('choice_id')} ({s['tiebreak'].get('reason', '')})")
        if s["synopsis_flag"]:
            lines.append(f"- synopsis: {s['synopsis_flag']}")
        srcs = s.get("sources") or {}
        if srcs:
            parts = [f"{name}:{info.get('status', '?')}" for name, info in sorted(srcs.items())]
            lines.append(f"- sources: {', '.join(parts)}")
        fs = s.get("field_sources") or {}
        if fs:
            lines.append(f"- field_sources: {fs}")
        for f in s["files"]:
            mark = " ⚠" if f["needs_review"] else ""
            lines.append(f"  - {os.path.basename(f['path'])}{mark}")
        lines.append("")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))