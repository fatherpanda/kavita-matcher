"""Settings store: config/settings.json with secret masking + env fallback."""
from __future__ import annotations

import json
import os
import tempfile
from typing import Optional

DEFAULT_PATH = os.path.join("config", "settings.json")

SECRET_KEYS = ("naver_client_id", "naver_client_secret", "nl_cert_key")

ENV_FALLBACK = {
    "naver_client_id": "NAVER_CLIENT_ID",
    "naver_client_secret": "NAVER_CLIENT_SECRET",
    "nl_cert_key": "NL_CERT_KEY",
}

DEFAULTS = {
    "library_dirs": [],
    "backup_dir": "output/backups",
    "naver_client_id": "",
    "naver_client_secret": "",
    "nl_cert_key": "",
    "provider_priority": ["naver", "nl", "anilist"],
    "llm_url": "http://127.0.0.1:1234/v1",
    "llm_model": "",
}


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


def save_settings(updates: dict, path: str = DEFAULT_PATH, clear_secrets=False) -> dict:
    """Atomic save (temp file -> os.replace, 0600). Returns the stored settings.

    Secret keys are protected: masked/empty values are ignored unless the key
    is explicitly cleared. clear_secrets: True clears all secret keys, or pass
    an iterable of specific secret key names to clear.
    """
    if isinstance(clear_secrets, bool):
        clear_set = set(SECRET_KEYS) if clear_secrets else set()
    else:
        clear_set = set(clear_secrets or ())
    current = load_settings(path)
    for key, value in (updates or {}).items():
        if key not in DEFAULTS:
            continue
        if key in SECRET_KEYS:
            if key in clear_set:
                current[key] = ""
            elif _is_meaningless_secret_update(key, value):
                continue  # keep existing secret
            else:
                current[key] = value
        else:
            current[key] = value
    # keys cleared without appearing in updates
    for key in clear_set:
        if key in DEFAULTS and key in SECRET_KEYS:
            current[key] = ""
    current["library_dirs"] = [str(d) for d in (current.get("library_dirs") or [])]
    current["provider_priority"] = list(current.get("provider_priority") or DEFAULTS["provider_priority"])

    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".json.tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(current, fh, ensure_ascii=False, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return current


def public_settings(settings: dict) -> dict:
    """API-safe view: never includes raw secrets."""
    out = {k: v for k, v in settings.items() if k not in SECRET_KEYS}
    out["naver_client_id_masked"] = mask_secret(settings.get("naver_client_id", ""))
    out["naver_client_secret_masked"] = mask_secret(settings.get("naver_client_secret", ""))
    out["nl_cert_key_masked"] = mask_secret(settings.get("nl_cert_key", ""))
    out["naver_configured"] = bool(
        settings.get("naver_client_id") and settings.get("naver_client_secret")
    )
    out["nl_configured"] = bool(settings.get("nl_cert_key"))
    return out


def provider_available(settings: dict, provider: str) -> bool:
    if provider == "naver":
        return bool(settings.get("naver_client_id") and settings.get("naver_client_secret"))
    if provider == "nl":
        return bool(settings.get("nl_cert_key"))
    if provider == "anilist":
        return True  # public API, no key
    return False