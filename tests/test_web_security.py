"""v4 security & safety regression tests (offline, ephemeral port).

Covers: host/origin allowlist, POST header + content-type guards, static path
traversal, scan scope restriction, use_llm pass-through, override id validation.
"""
from __future__ import annotations

import http.client
import json
import os
import threading
import time
from http.server import ThreadingHTTPServer

import pytest

from src import pipeline, web
from src.cli import build_parser, main as cli_main
from tests.conftest import make_cbz


def _media():
    return {
        "id": 777,
        "title": {"romaji": "Series A", "english": None, "native": "시리즈A"},
        "synonyms": ["시리즈A"],
        "description": "desc",
        "status": "RELEASING",
        "startDate": {"year": 2021, "month": 5, "day": 1},
        "chapters": 50, "volumes": 5,
        "countryOfOrigin": "KR", "format": "MANGA",
        "genres": ["Action"], "tags": [], "staff": {"edges": []},
        "siteUrl": "https://anilist.co/manga/777",
    }


def _request(method, port, path, body=None, headers=None):
    """Raw request with full control over headers/path (http.client, no normalize)."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    data = json.dumps(body).encode() if body is not None else None
    conn.request(method, path, body=data, headers=headers or {})
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    try:
        parsed = json.loads(raw.decode()) if raw else {}
    except (json.JSONDecodeError, UnicodeDecodeError):
        parsed = {}
    return resp.status, parsed


def _post_headers(**over):
    h = {"Content-Type": "application/json", "X-Kavita-Matcher": "1"}
    h.update(over)
    return h


@pytest.fixture
def server(tmp_path):
    lib = tmp_path / "lib"
    d = lib / "시리즈A"
    make_cbz(str(d / "시리즈A 01권.cbz"), pages=2)

    settings_path = str(tmp_path / "settings.json")
    output_dir = str(tmp_path / "out")
    from src import settings as st
    st.save_settings({"library_dirs": [str(lib)], "backup_dir": str(tmp_path / "backups")},
                     settings_path)

    state = web.WebState(
        settings_path=settings_path,
        output_dir=output_dir,
        overrides_path=str(tmp_path / "overrides.json"),
        anilist_transport=lambda body: {"data": {"Page": {"media": [_media()]}}},
        naver_transport=lambda url: {"items": []},
        nl_transport=lambda url: {"docs": []},
        sleep=lambda s: None,
        anilist_pace=0,
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(state))
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield {"state": state, "port": port, "lib": str(lib), "tmp": tmp_path,
               "settings_path": settings_path, "output_dir": output_dir}
    finally:
        httpd.shutdown()
        httpd.server_close()


def _wait_job(server, job_id, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        code, job = _request("GET", server["port"], f"/api/jobs/{job_id}")
        if job.get("state") in ("done", "error"):
            return job
        time.sleep(0.05)
    return job


# ---------- item 1: host / origin / POST guards ----------

def test_get_with_external_host_rejected(server):
    code, _ = _request("GET", server["port"], "/api/settings",
                       headers={"Host": "evil.com"})
    assert code == 403


def test_post_with_external_host_rejected(server):
    code, _ = _request("POST", server["port"], "/api/scan", body={},
                       headers=_post_headers(Host="evil.com"))
    assert code == 403


def test_post_missing_matcher_header_rejected(server):
    code, _ = _request("POST", server["port"], "/api/scan", body={},
                       headers={"Content-Type": "application/json"})
    assert code == 403


def test_post_wrong_content_type_rejected(server):
    code, _ = _request("POST", server["port"], "/api/scan", body={},
                       headers={"Content-Type": "text/plain",
                                "X-Kavita-Matcher": "1"})
    assert code == 415


def test_post_external_origin_rejected(server):
    code, _ = _request("POST", server["port"], "/api/scan", body={},
                       headers=_post_headers(Origin="http://evil.com"))
    assert code == 403


def test_post_same_origin_allowed(server):
    code, data = _request("POST", server["port"], "/api/scan", body={},
                          headers=_post_headers(Origin=f"http://127.0.0.1:{server['port']}"))
    assert code == 202
    assert data.get("job_id")


def test_get_with_localhost_host_allowed(server):
    code, _ = _request("GET", server["port"], "/api/settings",
                       headers={"Host": f"localhost:{server['port']}"})
    assert code == 200


# ---------- item 1: static path traversal ----------

def test_static_traversal_and_sibling_prefix_blocked(server, tmp_path, monkeypatch):
    static_dir = tmp_path / "static"
    static_dir.mkdir()
    (static_dir / "index.html").write_text("<html>ok</html>")
    # sibling directory whose name is a prefix of the static dir name
    sibling = tmp_path / "staticsecret"
    sibling.mkdir()
    (sibling / "secret.txt").write_text("TOPSECRET")
    monkeypatch.setattr(web, "STATIC_DIR", str(static_dir))

    # baseline: real static file serves
    code, _ = _request("GET", server["port"], "/static/index.html")
    assert code == 200

    # ../ traversal out of the static dir -> blocked
    for path in ("/static/../staticsecret/secret.txt",
                 "/static/../../etc/passwd",
                 "/static/..%2fstaticsecret/secret.txt"):
        code, _ = _request("GET", server["port"], path)
        assert code == 404, f"{path} should be blocked, got {code}"

    # the secret file itself is never served
    code, body = _request("GET", server["port"], "/static/../staticsecret/secret.txt")
    assert b"TOPSECRET" not in json.dumps(body).encode()


# ---------- item 2: scan scope + use_llm ----------

def test_scan_outside_library_dirs_rejected(server, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    code, data = _request("POST", server["port"], "/api/scan",
                          body={"dirs": [str(outside)]}, headers=_post_headers())
    assert code == 400
    assert "outside" in json.dumps(data).lower() or "library" in json.dumps(data).lower()


def test_scan_inside_library_dirs_allowed(server):
    code, data = _request("POST", server["port"], "/api/scan",
                          body={"dirs": [server["lib"]]}, headers=_post_headers())
    assert code == 202
    assert data.get("job_id")


def test_scan_missing_dirs_scans_all(server):
    code, data = _request("POST", server["port"], "/api/scan", body={},
                          headers=_post_headers())
    assert code == 202
    job = _wait_job(server, data["job_id"])
    assert job["state"] == "done"


def test_scan_use_llm_reaches_run_scan(server, monkeypatch):
    captured = {}

    def fake_run_scan(*args, **kwargs):
        captured["use_llm"] = kwargs.get("use_llm")
        return {"series": []}

    monkeypatch.setattr(pipeline, "run_scan", fake_run_scan)
    code, data = _request("POST", server["port"], "/api/scan",
                          body={"use_llm": True}, headers=_post_headers())
    assert code == 202
    job = _wait_job(server, data["job_id"])
    assert job["state"] == "done"
    assert captured["use_llm"] is True


def test_scan_use_llm_defaults_false(server, monkeypatch):
    captured = {}

    def fake_run_scan(*args, **kwargs):
        captured["use_llm"] = kwargs.get("use_llm")
        return {"series": []}

    monkeypatch.setattr(pipeline, "run_scan", fake_run_scan)
    code, data = _request("POST", server["port"], "/api/scan", body={},
                          headers=_post_headers())
    assert code == 202
    _wait_job(server, data["job_id"])
    assert captured["use_llm"] is False


# ---------- item 5: override anilist_id validation ----------

def test_override_string_anilist_id_rejected(server):
    for bad in ("123", "abc", "12.5", True):
        code, _ = _request("POST", server["port"], "/api/series/override",
                           body={"key": "시리즈A", "anilist_id": bad},
                           headers=_post_headers())
        assert code == 400, f"anilist_id={bad!r} should be 400, got {code}"


def test_override_int_anilist_id_accepted(server):
    code, _ = _request("POST", server["port"], "/api/series/override",
                       body={"key": "시리즈A", "anilist_id": 999},
                       headers=_post_headers())
    assert code == 200
    with open(server["state"].overrides_path) as fh:
        assert json.load(fh) == {"시리즈A": 999}


# ---------- item 1: serve --host gate (CLI) ----------

def test_serve_non_loopback_refused_without_allow_remote():
    # must return non-zero and NOT bind (cmd_serve returns before web.serve)
    rc = cli_main(["serve", "--host", "0.0.0.0", "--no-browser"])
    assert rc != 0


def test_serve_parser_has_allow_remote_flag():
    args = build_parser().parse_args(["serve", "--host", "0.0.0.0", "--allow-remote"])
    assert args.allow_remote is True
    assert args.host == "0.0.0.0"


def test_serve_loopback_host_does_not_need_allow_remote():
    # loopback hosts are allowed; we can't actually start the server here, so we
    # only assert the parser default and the loopback predicate used by the gate.
    from src.cli import _is_loopback
    assert _is_loopback("127.0.0.1") is True
    assert _is_loopback("localhost") is True
    assert _is_loopback("::1") is True
    assert _is_loopback("0.0.0.0") is False
    assert _is_loopback("192.168.1.10") is False