"""Settings store tests: env fallback, atomic save, secret masking, legacy purge."""
from __future__ import annotations

import json
import os

import pytest

from src import settings as st


def test_defaults_without_file(tmp_path):
    s = st.load_settings(str(tmp_path / "missing.json"))
    assert s["library_dirs"] == []
    assert s["backup_dir"] == "output/backups"
    assert s["provider_priority"] == ["nl", "anilist"]
    assert s["llm_url"] == "http://127.0.0.1:1234/v1"


def test_env_fallback_for_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("NL_CERT_KEY", "env-cert")
    s = st.load_settings(str(tmp_path / "missing.json"))
    assert s["nl_cert_key"] == "env-cert"


def test_file_overrides_env(tmp_path, monkeypatch):
    monkeypatch.setenv("NL_CERT_KEY", "env-cert")
    p = str(tmp_path / "settings.json")
    st.save_settings({"nl_cert_key": "file-cert"}, p)
    s = st.load_settings(p)
    assert s["nl_cert_key"] == "file-cert"


def test_save_roundtrip_and_permissions(tmp_path):
    p = str(tmp_path / "cfg" / "settings.json")
    st.save_settings({"library_dirs": ["/a", "/b"], "llm_model": "qwen"}, p)
    assert os.path.exists(p)
    mode = os.stat(p).st_mode & 0o777
    assert mode == 0o600, oct(mode)
    s = st.load_settings(p)
    assert s["library_dirs"] == ["/a", "/b"]
    assert s["llm_model"] == "qwen"


def test_mask_secret():
    assert st.mask_secret("") == ""
    assert st.mask_secret("abcd") == "****"
    assert st.mask_secret("secret1234") == "****1234"
    assert st.mask_secret("abc") == "***"


def test_public_settings_never_leaks_raw_secrets(tmp_path):
    p = str(tmp_path / "settings.json")
    st.save_settings({"nl_cert_key": "mycert"}, p)
    pub = st.public_settings(st.load_settings(p))
    dumped = json.dumps(pub)
    assert "mycert" not in dumped
    assert pub["nl_cert_key_masked"] == "****cert"
    assert pub["nl_configured"] is True
    # no naver fields at all (provider removed)
    assert "naver" not in dumped.lower()


def test_masked_value_does_not_overwrite_secret(tmp_path):
    p = str(tmp_path / "settings.json")
    st.save_settings({"nl_cert_key": "real-cert-key"}, p)
    # UI echoes back the masked placeholder -> must be ignored
    st.save_settings({"nl_cert_key": st.mask_secret("real-cert-key")}, p)
    assert st.load_settings(p)["nl_cert_key"] == "real-cert-key"
    # empty value -> also ignored
    st.save_settings({"nl_cert_key": ""}, p)
    assert st.load_settings(p)["nl_cert_key"] == "real-cert-key"


def test_clear_secrets_explicit(tmp_path):
    p = str(tmp_path / "settings.json")
    st.save_settings({"nl_cert_key": "cert"}, p)
    st.save_settings({}, p, clear_secrets=["nl_cert_key"])
    assert st.load_settings(p)["nl_cert_key"] == ""


def test_unknown_keys_ignored(tmp_path):
    p = str(tmp_path / "settings.json")
    st.save_settings({"evil_key": "x", "library_dirs": ["/ok"]}, p)
    s = st.load_settings(p)
    assert "evil_key" not in s
    assert s["library_dirs"] == ["/ok"]


def test_corrupt_file_falls_back_to_defaults(tmp_path):
    p = str(tmp_path / "settings.json")
    with open(p, "w") as fh:
        fh.write("{not json")
    s = st.load_settings(p)
    assert s["library_dirs"] == []


def test_env_secret_never_persisted_to_file(tmp_path, monkeypatch):
    # regression (v4 item 4): secret values sourced from env must not be written
    # into settings.json, even across repeated saves.
    monkeypatch.setenv("NL_CERT_KEY", "env-cert")
    p = str(tmp_path / "settings.json")
    st.save_settings({"library_dirs": ["/lib"]}, p)   # creates the file
    st.save_settings({"llm_model": "m"}, p)           # unrelated change
    with open(p) as fh:
        raw = json.load(fh)
    assert raw["nl_cert_key"] == ""
    # the file value stays empty, so env still wins on load
    assert st.load_settings(p)["nl_cert_key"] == "env-cert"


def test_explicit_secret_update_is_persisted_despite_env(tmp_path, monkeypatch):
    monkeypatch.setenv("NL_CERT_KEY", "env-cert")
    p = str(tmp_path / "settings.json")
    st.save_settings({"nl_cert_key": "file-cert"}, p)
    with open(p) as fh:
        assert json.load(fh)["nl_cert_key"] == "file-cert"


def test_clear_dict_falsy_value_keeps_secret(tmp_path):
    # regression (v4 item 4): clear dict clears only keys whose value is truthy
    p = str(tmp_path / "settings.json")
    st.save_settings({"nl_cert_key": "realsecret"}, p)
    st.save_settings({}, p, clear_secrets={"nl_cert_key": False})
    with open(p) as fh:
        assert json.load(fh)["nl_cert_key"] == "realsecret"  # kept
    st.save_settings({}, p, clear_secrets={"nl_cert_key": True})
    with open(p) as fh:
        assert json.load(fh)["nl_cert_key"] == ""  # cleared


def test_clear_dict_falsy_and_truthy_same_call(tmp_path):
    # a falsy entry never clears, a truthy one does (only one secret key left)
    p = str(tmp_path / "settings.json")
    st.save_settings({"nl_cert_key": "keepme"}, p)
    st.save_settings({}, p, clear_secrets={"nl_cert_key": 0})
    with open(p) as fh:
        assert json.load(fh)["nl_cert_key"] == "keepme"


# ---------- legacy Naver migration (v4 item 7) ----------

def test_legacy_naver_settings_migrated_on_load(tmp_path):
    # a config written before the Naver shutdown must load without crashing
    p = str(tmp_path / "settings.json")
    with open(p, "w") as fh:
        json.dump({
            "naver_client_id": "old-id",
            "naver_client_secret": "old-sec",
            "nl_cert_key": "cert",
            "provider_priority": ["naver", "nl", "anilist"],
            "library_dirs": ["/lib"],
        }, fh)
    s = st.load_settings(p)
    assert "naver_client_id" not in s
    assert "naver_client_secret" not in s
    assert s["nl_cert_key"] == "cert"
    assert s["provider_priority"] == ["nl", "anilist"]


def test_legacy_save_purges_naver_keys_from_file(tmp_path):
    p = str(tmp_path / "settings.json")
    with open(p, "w") as fh:
        json.dump({"naver_client_id": "old-id", "naver_client_secret": "old-sec",
                   "nl_cert_key": "cert",
                   "provider_priority": ["naver", "nl", "anilist"]}, fh)
    st.save_settings({"llm_model": "m"}, p)  # any unrelated save triggers purge
    with open(p) as fh:
        raw = json.load(fh)
    assert "naver_client_id" not in raw
    assert "naver_client_secret" not in raw
    assert raw["nl_cert_key"] == "cert"
    assert raw["provider_priority"] == ["nl", "anilist"]
    assert raw["llm_model"] == "m"


def test_legacy_priority_dropped_and_deduped():
    assert st.normalize_provider_priority(["naver", "nl", "anilist", "naver"]) == \
        ["nl", "anilist"]
    assert st.normalize_provider_priority(["anilist", "nl"]) == ["anilist", "nl"]
    # unknown providers dropped; empty result falls back to the default
    assert st.normalize_provider_priority(["naver", "foo"]) == ["nl", "anilist"]
    assert st.normalize_provider_priority(["naver"]) == ["nl", "anilist"]
    assert st.normalize_provider_priority(None) == ["nl", "anilist"]
    assert st.normalize_provider_priority("not a list") == ["nl", "anilist"]


def test_clear_legacy_naver_key_ignored_not_error(tmp_path):
    # a clear entry naming a removed legacy key is ignored, not an error
    p = str(tmp_path / "settings.json")
    st.save_settings({"nl_cert_key": "cert"}, p)
    st.save_settings({}, p, clear_secrets={"naver_client_id": 1,
                                            "naver_client_secret": 1})
    with open(p) as fh:
        raw = json.load(fh)
    assert raw["nl_cert_key"] == "cert"  # untouched