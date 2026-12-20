"""ComicInfo.xml generation (Kavita-compatible) + synopsis translation validation."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Optional

# ComicInfo element order per the schema (subset we care about).
_FIELD_ORDER = [
    "Series", "SeriesSort", "Summary", "Number", "Count", "Volume", "AlternateSeries",
    "AlternateScan", "Year", "Month", "Day", "Writer", "Penciller", "CoverArtist",
    "Inker", "Colorist", "Letterer", "Editor", "Publisher", "Imprint", "Genre",
    "Web", "PageCount", "LanguageISO", "Manga", "Characters", "Tags",
    "LocalizedSeries", "Notes",
]

_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_HANJA_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")


def fmt_number(value: Optional[float]) -> Optional[str]:
    """10.0 -> '10', 10.5 -> '10.5'."""
    if value is None:
        return None
    f = float(value)
    if f == int(f):
        return str(int(f))
    return repr(f)


def strip_html(text: str) -> str:
    """Remove HTML tags and entities from AniList descriptions."""
    if not text:
        return ""
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    for ent, ch in (
        ("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"),
        ("&quot;", '"'), ("&#39;", "'"), ("&nbsp;", " "),
    ):
        text = text.replace(ent, ch)
    text = re.sub(r"&#(\d+);", lambda m: chr(int(m.group(1))), text)
    return text.strip()


def is_hanja_or_kana_contaminated(text: str) -> bool:
    """True if translation contains Hanja or kana characters."""
    return bool(_KANA_RE.search(text) or _HANJA_RE.search(text))


def validate_translation(text: str) -> bool:
    return bool(text) and not is_hanja_or_kana_contaminated(text)


def staff_roles(media: dict) -> tuple:
    """Return (writers, pencillers) from AniList staff edges."""
    writers, pencillers = [], []
    for edge in (media.get("staff") or {}).get("edges") or []:
        role = (edge.get("role") or "").lower()
        node = (edge.get("node") or {}).get("name") or {}
        name = node.get("full") or node.get("native")
        if not name:
            continue
        if "story" in role and "art" in role:
            writers.append(name)
            pencillers.append(name)
        elif "story" in role or "writer" in role or "script" in role:
            writers.append(name)
        elif "art" in role or "pencil" in role or "illustr" in role:
            pencillers.append(name)
    return writers, pencillers


def select_tags(media: dict) -> list:
    """AniList tags with rank >= 60 and not spoiler."""
    return [
        t["name"] for t in (media.get("tags") or [])
        if t.get("rank", 0) >= 60 and not t.get("isMediaSpoiler")
    ]


def comicinfo_element(
    media: dict,
    series_title: str,
    title: str,
    number: Optional[str] = None,
    volume: Optional[str] = None,
    summary: str = "",
    page_count: Optional[int] = None,
    language: str = "ko",
    notes: str = "",
    count: Optional[str] = None,
    volume_as_number: bool = False,
    publisher: Optional[str] = None,
    web: Optional[str] = None,
    date: Optional[tuple] = None,
    writer_fallback: Optional[str] = None,
    penciller_fallback: Optional[str] = None,
) -> ET.Element:
    """Build a ComicInfo element for one archive.

    Multi-source overrides (v3): `publisher`, `web`, `date` (y, m, d) and
    `writer_fallback`/`penciller_fallback` come from Korean book sources and
    take precedence over / fill in AniList-derived values.
    """
    root = ET.Element("ComicInfo")
    t = media.get("title") or {}
    romaji = t.get("romaji") or ""
    start = media.get("startDate") or {}

    fields: dict = {}
    fields["Series"] = series_title
    fields["LocalizedSeries"] = series_title
    if romaji:
        fields["SeriesSort"] = romaji
    fields["Title"] = title
    if number:
        fields["Number"] = number
    if volume:
        fields["Volume"] = volume
    if volume_as_number and volume and not number:
        fields["Number"] = volume
    if count:
        fields["Count"] = count
    fields["Summary"] = summary
    writers, pencillers = staff_roles(media)
    if writers:
        fields["Writer"] = ", ".join(dict.fromkeys(writers))
    elif writer_fallback:
        fields["Writer"] = writer_fallback
    if pencillers:
        fields["Penciller"] = ", ".join(dict.fromkeys(pencillers))
    elif penciller_fallback:
        fields["Penciller"] = penciller_fallback
    if publisher:
        fields["Publisher"] = publisher
    genres = media.get("genres") or []
    if genres:
        fields["Genre"] = ", ".join(genres)
    tags = select_tags(media)
    if tags:
        fields["Tags"] = ", ".join(tags)
    if date:
        y, m, d = date
        if y:
            fields["Year"] = str(y)
        if m:
            fields["Month"] = str(m)
        if d:
            fields["Day"] = str(d)
    else:
        if start.get("year"):
            fields["Year"] = str(start["year"])
            if start.get("month"):
                fields["Month"] = str(start["month"])
            if start.get("day"):
                fields["Day"] = str(start["day"])
    web_url = web or media.get("siteUrl")
    if web_url:
        fields["Web"] = web_url
    fields["LanguageISO"] = language or "ko"
    origin = (media.get("countryOfOrigin") or "").upper()
    if origin == "JP":
        fields["Manga"] = "YesAndRightToLeft"
    elif origin in ("KR", "CN"):
        fields["Manga"] = "Yes"
    if page_count is not None:
        fields["PageCount"] = str(page_count)
    if notes:
        fields["Notes"] = notes

    for name in _FIELD_ORDER:
        if name in fields:
            el = ET.SubElement(root, name)
            el.text = fields[name]
    # any leftover fields not in the known order (future-proofing)
    for name, val in fields.items():
        if name not in _FIELD_ORDER:
            el = ET.SubElement(root, name)
            el.text = val
    return root


def merge_existing(existing: ET.Element, new: ET.Element, force: bool = False) -> ET.Element:
    """Merge new ComicInfo into an existing one.

    - Unknown elements in `existing` are preserved.
    - Non-empty existing fields are kept unless force=True.
    """
    result = ET.Element("ComicInfo")
    existing_tags = {child.tag: child for child in existing}
    new_tags = {child.tag: child for child in new}

    for name in _FIELD_ORDER:
        if name in existing_tags:
            el = existing_tags[name]
            if not force and (el.text or "").strip():
                result.append(_copy(el))
            elif name in new_tags:
                result.append(_copy(new_tags[name]))
            else:
                result.append(_copy(el))
        elif name in new_tags:
            result.append(_copy(new_tags[name]))
    # preserve unknown elements from existing
    for tag, el in existing_tags.items():
        if tag not in _FIELD_ORDER and tag != "ComicInfo":
            result.append(_copy(el))
    return result


def _copy(el: ET.Element) -> ET.Element:
    new = ET.Element(el.tag, el.attrib)
    new.text = el.text
    return new


def serialize(root: ET.Element) -> bytes:
    return b'<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(root, encoding="utf-8")