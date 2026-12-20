"""Web server API tests (offline, ephemeral port, injected transports)."""
from __future__ import annotations

import json
import os
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from src import pipeline, web
from tests.conftest import make_cbz


def _anilist_transport(media_list):
    def transport(body):
        return {"data": {"Page": {"media": media_list}}}

    return transport


def _request(method, url, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    if headers is None:
        # default: satisfy the v4 POST guards (JSON content-type + custom header)
        headers = {"Content-Type": "application/json", "X-Kavita-Matcher": "1"}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode() or "{}")


@pytest.fixture
def server(tmp_path):
    lib = tmp_path / "lib"
    d = lib / "시리즈A"
    make_cbz(str(d / "시리즈A 01권.cbz"), pages=2)

    settings_path = str(tmp_path / "settings.json")
    output_dir = str(tmp_path / "out")
    from src import settings as st
    st.save_settings({"library_dirs": [str(lib)], "backup_dir": str(tmp_path / "backups"),
                      "nl_cert_key": "my-secret-cert"}, settings_path)

    media = {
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

    state = web.WebState(
        settings_path=settings_path,
        output_dir=output_dir,
        overrides_path=str(tmp_path / "overrides.json"),
        anilist_transport=_anilist_transport([media]),
        nl_transport=lambda url: {"docs": []},
        sleep=lambda s: None,
        anilist_pace=0,
    )

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(state))
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield {"state": state, "base": f"http://127.0.0.1:{port}",
               "lib": str(lib), "tmp": tmp_path, "settings_path": settings_path,
               "output_dir": output_dir}
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_get_settings_masks_secrets(server):
    code, data = _request("GET", server["base"] + "/api/settings")
    assert code == 200
    assert "my-secret-cert" not in json.dumps(data)
    assert data["nl_cert_key_masked"] == "****cert"
    assert data["nl_configured"] is True


def test_get_settings_has_no_legacy_provider_fields(server):
    # regression (v4 item 7): the Naver provider was removed entirely
    code, data = _request("GET", server["base"] + "/api/settings")
    assert code == 200
    dumped = json.dumps(data).lower()
    assert "naver" not in dumped


def test_post_settings_roundtrip(server):
    code, _ = _request("POST", server["base"] + "/api/settings",
                       {"library_dirs": [server["lib"], "/extra"], "llm_model": "m1"})
    assert code == 200
    code, data = _request("GET", server["base"] + "/api/settings")
    assert data["library_dirs"] == [server["lib"], "/extra"]
    assert data["llm_model"] == "m1"
    # secret preserved (not echoed back as masked)
    assert data["nl_cert_key_masked"] == "****cert"


def test_post_settings_masked_keeps_secret(server):
    _request("POST", server["base"] + "/api/settings",
             {"nl_cert_key": "****cert"})
    with open(server["settings_path"]) as fh:
        stored = json.load(fh)
    assert stored["nl_cert_key"] == "my-secret-cert"


def test_clear_secrets_via_api(server):
    _request("POST", server["base"] + "/api/settings",
             {"clear": {"nl_cert_key": 1}})
    with open(server["settings_path"]) as fh:
        stored = json.load(fh)
    assert stored["nl_cert_key"] == ""


def test_libraries_endpoint(server):
    code, data = _request("GET", server["base"] + "/api/libraries")
    assert code == 200
    assert data[0]["exists"] is True
    assert data[0]["archive_count"] == 1


def test_report_filters(server):
    # seed a report with two series
    out = server["output_dir"]
    os.makedirs(out, exist_ok=True)
    report = {"generated_at": "now", "target": server["lib"], "llm_enabled": False,
              "series": [
                  {"key": "aaa", "clean_title": "Alpha", "status": "MATCHED",
                   "sources": {"nl": {"status": "HIT"}}, "files": []},
                  {"key": "bbb", "clean_title": "Beta", "status": "UNMATCHED",
                   "sources": {}, "files": []},
              ]}
    with open(os.path.join(out, "report.json"), "w") as fh:
        json.dump(report, fh)

    code, data = _request("GET", server["base"] + "/api/report")
    assert code == 200 and len(data["series"]) == 2

    code, data = _request("GET", server["base"] + "/api/report?status=MATCHED")
    assert [s["key"] for s in data["series"]] == ["aaa"]

    code, data = _request("GET", server["base"] + "/api/report?source=nl")
    assert [s["key"] for s in data["series"]] == ["aaa"]

    code, data = _request("GET", server["base"] + "/api/report?q=beta")
    assert [s["key"] for s in data["series"]] == ["bbb"]


def test_scan_job_updates_report(server):
    code, data = _request("POST", server["base"] + "/api/scan", {})
    assert code == 202
    job_id = data["job_id"]

    import time
    for _ in range(50):
        code, job = _request("GET", server["base"] + f"/api/jobs/{job_id}")
        if job["state"] in ("done", "error"):
            break
        time.sleep(0.05)
    assert job["state"] == "done", job

    code, rep = _request("GET", server["base"] + "/api/report")
    assert len(rep["series"]) == 1
    assert rep["series"][0]["status"] == "MATCHED"
    assert rep["series"][0]["anilist_id"] == 777
    # regression (v4 item 7): scan reports are free of any naver source/notes
    assert "naver" not in json.dumps(rep, ensure_ascii=False)


def test_refresh_series_updates_entry(server):
    # first scan to create the report
    _request("POST", server["base"] + "/api/scan", {})
    import time
    for _ in range(50):
        code, rep = _request("GET", server["base"] + "/api/report")
        if rep.get("series"):
            break
        time.sleep(0.05)
    key = rep["series"][0]["key"]

    code, data = _request("POST", server["base"] + "/api/series/refresh",
                          {"key": key, "bypass_cache": True})
    assert code == 202
    job_id = data["job_id"]
    for _ in range(50):
        code, job = _request("GET", server["base"] + f"/api/jobs/{job_id}")
        if job["state"] in ("done", "error"):
            break
        time.sleep(0.05)
    assert job["state"] == "done", job

    code, rep = _request("GET", server["base"] + "/api/report")
    s = rep["series"][0]
    assert s["anilist_id"] == 777
    assert s["updated_at"]
    assert "anilist" in s["sources"]


def test_refresh_unknown_key(server):
    code, _ = _request("POST", server["base"] + "/api/series/refresh", {"key": "nope"})
    assert code == 202  # job starts, then logs not found
    import time
    time.sleep(0.2)


def test_override_endpoint(server):
    code, data = _request("POST", server["base"] + "/api/series/override",
                          {"key": "시리즈A", "anilist_id": 999})
    assert code == 200
    with open(server["state"].overrides_path) as fh:
        assert json.load(fh) == {"시리즈A": 999}


def test_apply_rejects_paths_outside_libraries(server):
    out = server["output_dir"]
    os.makedirs(out, exist_ok=True)
    # report references a file OUTSIDE the registered library dir
    report = {"generated_at": "now", "target": "/elsewhere", "llm_enabled": False,
              "series": [{
                  "key": "evil", "clean_title": "Evil", "status": "MATCHED",
                  "sources": {}, "field_sources": {},
                  "files": [{
                      "path": "/etc/passwd", "stem": "passwd", "ext": ".cbz",
                      "is_range": False, "needs_review": False,
                      "xml_path": None, "snapshot": {},
                  }],
              }]}
    with open(os.path.join(out, "report.json"), "w") as fh:
        json.dump(report, fh)

    code, data = _request("POST", server["base"] + "/api/apply", {"dry_run": True})
    assert code == 200
    assert data["applied"] == 0
    assert data["skipped"] == 1
    assert any("outside libraries" in r for r in data["reasons"])