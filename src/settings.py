"""Settings store: config/settings.json with secret masking + env fallback."""
from __future__ import annotations

import json
import os
import tempfile
from typing import Optional

DEFAULT_PATH = os.path.join("config", "settings.json")

SECRET_KEYS = ("nl_cert_key",)

ENV_FALLBACK = {
    "nl_cert_key": "NL_CERT_KEY",
}

# Naver Book API shut down (2026-07-31) -> NL is the only Korean book source.
KNOWN_PROVIDERS = ("nl", "anilist")

DEFAULTS = {
    "library_dirs": [],
    "backup_dir": "output/backups",
    "nl_cert_key": "",
    "provider_priority": ["nl", "anilist"],
    "llm_url": "http://127.0.0.1:1234/v1",
    "llm_model": "",
}


def normalize_provider_priority(value) -> list:
    """Drop unknown providers (incl. legacy 'naver'), keep order, dedupe."""
    out: list = []
    if isinstance(value, list):
        for p in value:
            if isinstance(p, str) and p in KNOWN_PROVIDERS and p not in out:
                out.append(p)
    return out or list(DEFAULTS["provider_priority"])


def mask_secret(value: str) -> str:
    """Mask everything but the last 4 chars; short values become all '*'."""
    if not value:
        return ""
    if len(value) > 4:
        return "****" + value[-4:]
    return "*" * len(value)


def load_settings(path: str = DEFAULT_PATH) -> dict:
    """Defaults, overlaid with the file, then env vars for empty secret keys."""
    settings = dict(DEFAULTS)
    settings["library_dirs"] = list(settings["library_dirs"])
    settings["provider_priority"] = list(settings["provider_priority"])
    if path and os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                for k, v in data.items():
                    if k in DEFAULTS:
                        settings[k] = v
        except (json.JSONDecodeError, OSError):
            pass  # corrupt file -> defaults
    # env fallback only when the file does not define a value
    for key, env_name in ENV_FALLBACK.items():
        if not settings.get(key):
            settings[key] = os.environ.get(env_name, "")
    # migration: legacy files may carry dropped providers in the priority list
    settings["provider_priority"] = normalize_provider_priority(
        settings.get("provider_priority"))
    return settings


def _is_meaningless_secret_update(key: str, new_value) -> bool:
    """Masked values ('****abcd') or empty strings must not overwrite real keys."""
    if new_value is None:
        return True
    if not isinstance(new_value, str):
        return True
    if new_value == "":
        return True
    if new_value.startswith("****"):
        return True  # masked placeholder echoed back from the UI
    if set(new_value) <= {"*"}:
        return True
    return False


def _read_file(path: str) -> dict:
    """Raw settings.json content only (no env fallback, no defaults)."""
    data: dict = {}
    if path and os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                data = loaded
        except (json.JSONDecodeError, OSError):
            pass
    return data


def save_settings(updates: dict, path: str = DEFAULT_PATH, clear_secrets=False) -> dict:
    """Atomic save (temp file -> os.replace, 0600). Returns the stored settings.

    Secret keys are protected: masked/empty values are ignored unless the key
    is explicitly cleared. clear_secrets may be:
      - True            -> clear every secret key
      - a dict {k: v}   -> clear only keys whose value is truthy
      - an iterable     -> clear the named keys
    Environment-sourced secret values are NEVER written to the file: only
    values already present in the file or explicitly provided in this update
    are persisted.
    """
    if isinstance(clear_secrets, bool):
        clear_set = set(SECRET_KEYS) if clear_secrets else set()
    elif isinstance(clear_secrets, dict):
        # dict form: only keys with a truthy value are cleared
        clear_set = {k for k, v in clear_secrets.items() if v}
    else:
        clear_set = set(clear_secrets or ())
    file_data = _read_file(path)
    current = load_settings(path)  # includes env fallback (for the return value)
    explicit: set = set()  # secret keys explicitly set/cleared by this update
    for key, value in (updates or {}).items():
        if key not in DEFAULTS:
            continue
        if key in SECRET_KEYS:
            if key in clear_set:
                current[key] = ""
                explicit.add(key)
            elif _is_meaningless_secret_update(key, value):
                continue  # keep existing secret
            else:
                current[key] = value
                explicit.add(key)
        else:
            current[key] = value
    # keys cleared without appearing in updates
    for key in clear_set:
        if key in DEFAULTS and key in SECRET_KEYS:
            current[key] = ""

    to_write = {k: v for k, v in current.items() if k in DEFAULTS}
    # never persist secrets that only exist via environment variables: for any
    # secret not explicitly set/cleared by THIS update, write the file's own
    # value ("" when the file never had one), never the env fallback that
    # load_settings() folded into `current`.
    for key in SECRET_KEYS:
        if key not in explicit and key not in clear_set:
            to_write[key] = file_data.get(key, "")
    to_write["library_dirs"] = [str(d) for d in (to_write.get("library_dirs") or [])]
    to_write["provider_priority"] = normalize_provider_priority(
        to_write.get("provider_priority"))

    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".json.tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(to_write, fh, ensure_ascii=False, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return current


def public_settings(settings: dict) -> dict:
    """API-safe view: never includes raw secrets."""
    out = {k: v for k, v in settings.items() if k not in SECRET_KEYS}
    out["nl_cert_key_masked"] = mask_secret(settings.get("nl_cert_key", ""))
    out["nl_configured"] = bool(settings.get("nl_cert_key"))
    return out


def provider_available(settings: dict, provider: str) -> bool:
    if provider == "nl":
        return bool(settings.get("nl_cert_key"))
    if provider == "anilist":
        return True  # public API, no key
    return False