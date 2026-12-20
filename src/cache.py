"""On-disk response cache (JSON files under output/cache/)."""
from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any, Optional


class Cache:
    def __init__(self, cache_dir: str = "output/cache"):
        self.cache_dir = cache_dir
        os.makedirs(cache_dir, exist_ok=True)

    @staticmethod
    def key(namespace: str, *parts: Any) -> str:
        raw = namespace + "|" + "|".join(str(p) for p in parts)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]

    def _path(self, key: str) -> str:
        return os.path.join(self.cache_dir, key + ".json")

    def get(self, key: str) -> Optional[Any]:
        path = self._path(key)
        if not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as fh:
                entry = json.load(fh)
            return entry.get("value")
        except Exception:  # noqa: BLE001 - corrupt cache -> miss
            return None

    def set(self, key: str, value: Any, ttl: Optional[float] = None) -> None:
        entry = {"value": value, "ts": time.time(), "ttl": ttl}
        tmp = self._path(key) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(entry, fh, ensure_ascii=False)
        os.replace(tmp, self._path(key))

    def get_fresh(self, key: str, ttl: float) -> Optional[Any]:
        val = self.get(key)
        if val is None:
            return None
        path = self._path(key)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                entry = json.load(fh)
            if time.time() - entry.get("ts", 0) > entry.get("ttl", ttl):
                return None
        except Exception:  # noqa: BLE001
            return None
        return val