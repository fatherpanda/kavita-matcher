"""Recursive scanner + regex filename/folder parser."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Optional

ARCHIVE_EXTS = (".cbz", ".cbr", ".zip")

# Common scanlator / quality / status tag patterns (case-insensitive).
_TAG_PATTERNS = [
    r"\[.*?(?:완결|연재|종료).*?\]",          # [완결] etc inside brackets
    r"\(.*?(?:완결|연재|종료).*?\)",          # (완결)
    r"\[.*?(?:고화질|저화질|완본|무삭제|디지털|컬러).*?\]",  # quality tags
    r"\[.*?(?:scan|scanlator|정리|번역|group|팀).*?\]",
    r"\(.*?(?:scan|scanlator|정리|번역|group|팀).*?\)",
    r"\[.*?\d{3,4}x?\d{3,4}.*?\]",           # resolution tags like [1920x1080]
    r"\[.*?(?:digital|colored|colorized|uncensored|uncut).*?\]",
    r"\{.*?\}",
]
_TAG_RE = re.compile("|".join(f"(?:{p})" for p in _TAG_PATTERNS), re.IGNORECASE)

# [Author] 제목 — author in first brackets followed by a title
_AUTHOR_RE = re.compile(r"^\s*\[([^\]]{1,60})\]\s*(?P<rest>.*)$")

# number at end: 03권 / 12화 / 007 / v01-05 / vol.12 / ch.34
_NUM_RE = re.compile(
    r"(?P<unit>v|vol|volume|ch|chap|chapter|episode|권|화|부|"
    r"[Vv]\.?|[Cc]\.?|Episode\s*)?\s*"
    r"(?P<num>\d+(?:\.\d+)?)"
    r"\s*(?:-\s*(?P<num_end>\d+(?:\.\d+)?))?"
    r"\s*(?P<unit_suffix>권|화|부|권수|화수)?\s*$"
)

_LANG_HINT_RE = re.compile(
    r"[\[({]\s*(?P<lang>KR|JP|EN|CN|TW|HK|US|JA|Korean|Japanese)\s*[\])}]",
    re.IGNORECASE,
)

_KNOWN_LANGS = {"KR", "JP", "EN", "CN", "TW", "HK", "US", "JA"}


@dataclass
class ParsedFile:
    path: str
    filename: str
    stem: str
    ext: str
    size: int
    mtime: float
    # parsed metadata
    clean_title: str = ""
    author: str = ""
    unit_type: str = "unknown"   # volume | chapter | unknown
    number: Optional[float] = None
    number_start: Optional[float] = None
    number_end: Optional[float] = None
    is_range: bool = False
    language_hint: str = ""
    folder_title: str = ""       # series folder when file is the only clue
    ambiguous: bool = False      # True -> LLM normalizer should run
    needs_review: bool = False


def scan_dir(root: str, limit: Optional[int] = None, only: Optional[str] = None):
    """Yield ParsedFile for every archive under root (regex-parsed)."""
    root = os.path.abspath(root)
    needle = only.lower() if only else None
    out = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in sorted(filenames):
            ext = os.path.splitext(fn)[1].lower()
            if ext not in ARCHIVE_EXTS:
                continue
            path = os.path.join(dirpath, fn)
            stem = os.path.splitext(fn)[0]
            # filter BEFORE enforcing limit, so --only never loses matches
            if needle and needle not in path.lower() and needle not in stem.lower():
                continue
            st = os.stat(path)
            rel_parent = os.path.relpath(dirpath, root)
            # group by the immediate parent folder, not the top-level directory
            folder_title = "" if rel_parent == "." else os.path.basename(rel_parent)
            pf = ParsedFile(
                path=path,
                filename=fn,
                stem=stem,
                ext=ext,
                size=st.st_size,
                mtime=st.st_mtime,
                folder_title=folder_title,
            )
            parse_filename(pf)
            out.append(pf)
            if limit and len(out) >= limit:
                break
        if limit and len(out) >= limit:
            break
    return out


def parse_filename(pf: ParsedFile) -> None:
    """Fill regex-parsed fields on pf; set ambiguous when LLM is needed."""
    name = pf.stem

    # language hint
    m = _LANG_HINT_RE.search(name)
    if m:
        lang = m.group("lang").upper()
        lang = {"KOREAN": "KR", "JAPANESE": "JP"}.get(lang, lang)
        pf.language_hint = lang if lang in _KNOWN_LANGS else lang[:2].upper()
        name = _LANG_HINT_RE.sub("", name)

    # author in brackets
    m = _AUTHOR_RE.match(name)
    if m:
        candidate = m.group(1).strip()
        rest = m.group("rest").strip()
        # treat bracket as author only if it doesn't look like a status/scan/quality tag
        if not _TAG_RE.search(f"[{candidate}]") and rest:
            pf.author = candidate
            name = rest

    # strip remaining tags
    name = _TAG_RE.sub(" ", name)

    # trailing number
    unit_type = "unknown"
    m = _NUM_RE.search(name)
    if m:
        num_str = m.group("num")
        end_str = m.group("num_end")
        unit_word = (m.group("unit") or "").lower()
        suffix = (m.group("unit_suffix") or "")
        pf.number_start = float(num_str)
        if end_str:
            pf.number_end = float(end_str)
            pf.is_range = True
            unit_type = "volume" if unit_word in ("v", "vol", "volume", "권") else "chapter"
        else:
            pf.number = float(num_str)
            if suffix == "권" or unit_word in ("v", "vol", "volume"):
                unit_type = "volume"
            elif suffix == "화" or unit_word in ("ch", "chap", "chapter", "episode"):
                unit_type = "chapter"
        pf.unit_type = unit_type
        name = name[: m.start()].strip()

    # clean title
    name = re.sub(r"\s+", " ", name).strip(" -_–—")
    pf.clean_title = name

    # ambiguity -> LLM normalizer needed
    if not pf.clean_title and not pf.folder_title:
        pf.ambiguous = True
    if _TAG_RE.search(pf.clean_title):
        pf.ambiguous = True
    if not pf.clean_title:
        pf.ambiguous = True


def group_series(files) -> dict:
    """Group ParsedFile objects into series: by parent folder, then normalized title."""
    groups: dict[str, list[ParsedFile]] = {}
    for pf in files:
        key = pf.folder_title or normalize_title_text(pf.clean_title) or pf.stem
        groups.setdefault(key, []).append(pf)
    return groups


def normalize_title_text(title: str) -> str:
    """Normalize for grouping/matching: lowercase, strip punctuation/spaces."""
    t = title.lower()
    t = re.sub(r"[^\w가-힣ㄱ-ㅎㅏ-ㅣ]+", "", t, flags=re.UNICODE)
    return t