"""Settings store tests: env fallback, atomic save, secret masking."""
from __future__ import annotations

import json
import os

import pytest

from src import settings as st


def test_defaults_without_file(tmp_path):
    s = st.load_settings(str(tmp_path / "missing.json"))
    assert s["library_dirs"] == []
    assert s["backup_dir"] == "output/backups"
    assert s["provider_priority"] == ["naver", "nl", "anilist"]
    assert s["llm_url"] == "http://127.0.0.1:1234/v1"


def test_env_fallback_for_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("NAVER_CLIENT_ID", "env-id")
    monkeypatch.setenv("NAVER_CLIENT_SECRET", "env-secret")
    monkeypatch.setenv("NL_CERT_KEY", "env-cert")
    s = st.load_settings(str(tmp_path / "missing.json"))
    assert s["naver_client_id"] == "env-id"
    assert s["naver_client_secret"] == "env-secret"
    assert s["nl_cert_key"] == "env-cert"


def test_file_overrides_env(tmp_path, monkeypatch):
    monkeypatch.setenv("NAVER_CLIENT_ID", "env-id")
    p = str(tmp_path / "settings.json")
    st.save_settings({"naver_client_id": "file-id"}, p)
    s = st.load_settings(p)
    assert s["naver_client_id"] == "file-id"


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
    st.save_settings({"naver_client_id": "myid", "naver_client_secret": "mysecret",
                      "nl_cert_key": "mycert"}, p)
    pub = st.public_settings(st.load_settings(p))
    dumped = json.dumps(pub)
    assert "myid" not in dumped
    assert "mysecret" not in dumped
    assert "mycert" not in dumped
    assert pub["naver_client_id_masked"] == "****"  # len 4 -> all stars
    assert pub["naver_client_secret_masked"] == "****cret"
    assert pub["nl_cert_key_masked"] == "****cert"
    assert pub["naver_configured"] is True
    assert pub["nl_configured"] is True


def test_masked_value_does_not_overwrite_secret(tmp_path):
    p = str(tmp_path / "settings.json")
    st.save_settings({"naver_client_secret": "real-secret"}, p)
    # UI echoes back the masked placeholder -> must be ignored
    st.save_settings({"naver_client_secret": st.mask_secret("real-secret")}, p)
    assert st.load_settings(p)["naver_client_secret"] == "real-secret"
    # empty value -> also ignored
    st.save_settings({"naver_client_secret": ""}, p)
    assert st.load_settings(p)["naver_client_secret"] == "real-secret"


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
    monkeypatch.setenv("NAVER_CLIENT_ID", "env-id")
    monkeypatch.setenv("NAVER_CLIENT_SECRET", "env-sec")
    monkeypatch.setenv("NL_CERT_KEY", "env-cert")
    p = str(tmp_path / "settings.json")
    st.save_settings({"library_dirs": ["/lib"]}, p)   # creates the file
    st.save_settings({"llm_model": "m"}, p)           # unrelated change
    with open(p) as fh:
        raw = json.load(fh)
    assert raw["naver_client_id"] == ""
    assert raw["naver_client_secret"] == ""
    assert raw["nl_cert_key"] == ""
    # the file value stays empty, so env still wins on load
    assert st.load_settings(p)["naver_client_id"] == "env-id"


def test_explicit_secret_update_is_persisted_despite_env(tmp_path, monkeypatch):
    monkeypatch.setenv("NAVER_CLIENT_ID", "env-id")
    p = str(tmp_path / "settings.json")
    st.save_settings({"naver_client_id": "file-id"}, p)
    with open(p) as fh:
        assert json.load(fh)["naver_client_id"] == "file-id"


def test_clear_dict_falsy_value_keeps_secret(tmp_path):
    # regression (v4 item 4): clear dict clears only keys whose value is truthy
    p = str(tmp_path / "settings.json")
    st.save_settings({"naver_client_secret": "realsecret"}, p)
    st.save_settings({}, p, clear_secrets={"naver_client_secret": False})
    with open(p) as fh:
        assert json.load(fh)["naver_client_secret"] == "realsecret"  # kept
    st.save_settings({}, p, clear_secrets={"naver_client_secret": True})
    with open(p) as fh:
        assert json.load(fh)["naver_client_secret"] == ""  # cleared


def test_clear_dict_mixed_truthiness(tmp_path):
    p = str(tmp_path / "settings.json")
    st.save_settings({"naver_client_id": "a", "nl_cert_key": "b"}, p)
    st.save_settings({}, p, clear_secrets={"naver_client_id": 0, "nl_cert_key": 1})
    with open(p) as fh:
        raw = json.load(fh)
    assert raw["naver_client_id"] == "a"   # falsy value -> kept
    assert raw["nl_cert_key"] == ""        # truthy value -> cleared