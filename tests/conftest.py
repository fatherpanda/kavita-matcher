"""Shared offline fixtures for tests."""
from __future__ import annotations

import os
import zipfile

import pytest


def make_cbz(path: str, pages: int = 3, comicinfo: str = None) -> str:
    """Create a fixture .cbz with N image pages (tiny valid PNGs)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # 1x1 transparent PNG
    png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xfc\xcf"
        b"\xc0\x00\x00\x00\x03\x00\x01h\xa3Z\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(pages):
            zf.writestr(f"page_{i:03d}.png", png)
        if comicinfo is not None:
            zf.writestr("ComicInfo.xml", comicinfo.encode("utf-8"))
    return path


def make_cbr(path: str) -> str:
    """Create a fake .cbr (not a real RAR; apply must refuse it)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"Rar!\x1a\x07\x00fake")
    return path


@pytest.fixture
def media_factory():
    """Factory for AniList-like media dicts."""

    def _make(
        id=1,
        romaji="Test Manga",
        english=None,
        native=None,
        synonyms=None,
        description="A test synopsis.",
        status="RELEASING",
        year=2020,
        chapters=100,
        volumes=10,
        country="JP",
        format="MANGA",
        genres=None,
        tags=None,
        staff=None,
        site_url=None,
    ):
        return {
            "id": id,
            "title": {"romaji": romaji, "english": english, "native": native},
            "synonyms": synonyms or [],
            "description": description,
            "status": status,
            "startDate": {"year": year, "month": 1, "day": 15},
            "chapters": chapters,
            "volumes": volumes,
            "countryOfOrigin": country,
            "format": format,
            "genres": genres or ["Action"],
            "tags": tags if tags is not None else [
                {"name": "GoodTag", "rank": 80, "isMediaSpoiler": False},
                {"name": "SpoilTag", "rank": 90, "isMediaSpoiler": True},
                {"name": "LowTag", "rank": 30, "isMediaSpoiler": False},
            ],
            "staff": staff or {"edges": []},
            "siteUrl": site_url or f"https://anilist.co/manga/{id}",
        }

    return _make


@pytest.fixture
def staff_factory():
    def _make(*roles):
        return {
            "edges": [
                {"role": r, "node": {"name": {"full": f"Person {r}", "native": None}}}
                for r in roles
            ]
        }

    return _make