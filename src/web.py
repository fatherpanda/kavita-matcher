"""Local web server & dashboard (stdlib http.server only).

Endpoints (spec v3 §5.2):
  GET  /                      -> src/static/index.html
  GET  /api/settings          -> masked settings (never raw secrets)
  POST /api/settings          -> save settings (masked/empty values keep secrets)
  GET  /api/libraries         -> registered folders + existence/file-count summary
  GET  /api/report            -> current report.json (filters: status, source, q)
  POST /api/scan              -> start background dry-run scan of registered dirs
  POST /api/series/refresh    -> re-query one series {key, providers, bypass_cache}
  POST /api/refresh-all       -> background refresh of every series in the report
  GET  /api/jobs/<job_id>     -> job progress {state, current, total, message, logs}
  POST /api/series/override   -> write overrides.json entry {key, anilist_id}
  POST /api/apply             -> safe ComicInfo apply {keys, backup_dir, dry_run}

All writes are lock-protected; apply/refresh validate paths inside library_dirs.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional
from urllib.parse import parse_qs, urlparse

from . import pipeline
from . import settings

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

# --- host/origin allowlist (DNS-rebinding + CSRF guard) ---
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _norm_host(value: str) -> str:
    """'Host: 127.0.0.1:8765' / '[::1]:8765' / 'localhost' -> normalized host."""
    h = (value or "").strip().lower()
    if h.startswith("["):
        end = h.find("]")
        if end != -1:
            h = h[1:end]
    elif h.count(":") == 1:
        h = h.rsplit(":", 1)[0]  # host:port
    return h


def host_allowed(host_header: str, allowed) -> bool:
    """True when the Host/Origin host is in the allowlist (port-insensitive)."""
    allow = {_norm_host(a) for a in allowed}
    return _norm_host(host_header) in allow


def path_within(child: str, parent: str) -> bool:
    """True when realpath(child) == realpath(parent) or lies inside it."""
    c = os.path.realpath(child)
    p = os.path.realpath(parent)
    return c == p or c.startswith(p.rstrip(os.sep) + os.sep)


class JobManager:
    """Background job registry: start(fn) runs fn(job) in a thread."""

    def __init__(self):
        self.jobs: dict = {}
        self._lock = threading.Lock()

    def start(self, fn: Callable[["Job"], None]) -> "Job":
        job = Job(id=uuid.uuid4().hex[:12])
        with self._lock:
            self.jobs[job.id] = job

        def run():
            try:
                fn(job)
                job.finish("done")
            except Exception as exc:  # noqa: BLE001
                job.log(f"error: {exc}")
                job.finish("error")

        threading.Thread(target=run, daemon=True).start()
        return job

    def get(self, job_id: str) -> Optional[dict]:
        with self._lock:
            job = self.jobs.get(job_id)
            return job.to_dict() if job else None


class Job:
    def __init__(self, id: str):
        self.id = id
        self.state = "running"
        self.current = 0
        self.total = 0
        self.message = ""
        self.logs: list = []
        self._lock = threading.Lock()

    def log(self, msg: str) -> None:
        with self._lock:
            self.logs.append(msg)
            if len(self.logs) > 200:
                self.logs = self.logs[-200:]

    def progress(self, current: int, total: int, message: str = "") -> None:
        with self._lock:
            self.current, self.total = current, total
            self.message = message

    def finish(self, state: str) -> None:
        with self._lock:
            self.state = state

    def to_dict(self) -> dict:
        with self._lock:
            return {"id": self.id, "state": self.state, "current": self.current,
                    "total": self.total, "message": self.message, "logs": list(self.logs)}


class WebState:
    """Shared state; transports/scan hooks are injectable for offline tests."""

    def __init__(self, settings_path: str = settings.DEFAULT_PATH,
                 output_dir: str = pipeline.OUTPUT_DIR,
                 overrides_path: str = "overrides.json",
                 anilist_transport=None, naver_transport=None, nl_transport=None,
                 sleep: Callable = __import__("time").sleep,
                 anilist_pace: float = 2.4,
                 allowed_hosts=None):
        self.settings_path = settings_path
        self.output_dir = output_dir
        self.overrides_path = overrides_path
        self.anilist_transport = anilist_transport
        self.naver_transport = naver_transport
        self.nl_transport = nl_transport
        self.sleep = sleep
        self.anilist_pace = anilist_pace
        # Host/Origin allowlist; loopback by default. An explicit --host is added.
        self.allowed_hosts = set(LOOPBACK_HOSTS) | set(allowed_hosts or ())
        self.jobs = JobManager()
        self.write_lock = threading.RLock()  # guards settings/report writes

    def load_cfg(self) -> dict:
        return settings.load_settings(self.settings_path)

    def save_cfg(self, updates: dict, clear=None) -> dict:
        with self.write_lock:
            return settings.save_settings(updates, self.settings_path, clear_secrets=clear or False)


def make_handler(state: WebState):
    class Handler(BaseHTTPRequestHandler):
        server_version = "kavita-matcher/2.0"

        def log_message(self, fmt, *args):
            pass

        # ---- security guards ----
        def _host_ok(self) -> bool:
            host = self.headers.get("Host", "")
            if not host_allowed(host, state.allowed_hosts):
                self._json(403, {"error": "forbidden host", "host": host})
                return False
            return True

        def _drain_body(self) -> None:
            """Discard any request body so keep-alive connections stay sane."""
            length = int(self.headers.get("Content-Length") or 0)
            if length > 0:
                try:
                    self.rfile.read(length)
                except OSError:
                    pass

        def _post_ok(self) -> bool:
            """Validate every POST: host, JSON content-type, custom header, origin."""
            if not self._host_ok():
                self._drain_body()
                return False
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                self._drain_body()
                self._json(415, {"error": "Content-Type must be application/json"})
                return False
            if self.headers.get("X-Kavita-Matcher") != "1":
                self._drain_body()
                self._json(403, {"error": "missing X-Kavita-Matcher header"})
                return False
            origin = self.headers.get("Origin")
            if origin:
                # compare the Origin's host against the allowlist
                from urllib.parse import urlsplit
                ohost = urlsplit(origin).netloc
                if not host_allowed(ohost, state.allowed_hosts):
                    self._drain_body()
                    self._json(403, {"error": "forbidden origin", "origin": origin})
                    return False
            return True

        # ---- helpers ----
        def _send(self, code: int, body: bytes, ctype: str = "application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if not length:
                return {}
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                return data if isinstance(data, dict) else {}
            except (json.JSONDecodeError, UnicodeDecodeError):
                return {}

        def _library_dirs(self) -> list:
            return state.load_cfg().get("library_dirs") or []

        # ---- GET ----
        def do_GET(self):
            if not self._host_ok():
                return
            parsed = urlparse(self.path)
            path = parsed.path
            if path == "/" or path == "/index.html":
                self._serve_static("index.html")
            elif path.startswith("/static/"):
                self._serve_static(path[len("/static/"):])
            elif path == "/api/settings":
                self._json(200, settings.public_settings(state.load_cfg()))
            elif path == "/api/libraries":
                self._json(200, self._libraries())
            elif path == "/api/report":
                self._json(200, self._report(parse_qs(parsed.query)))
            elif path.startswith("/api/jobs/"):
                job = state.jobs.get(path[len("/api/jobs/"):])
                self._json(200 if job else 404, job or {"error": "job not found"})
            else:
                self._json(404, {"error": "not found"})

        def _serve_static(self, name: str) -> None:
            # resolve both sides to real paths, then require the static dir to be
            # a commonpath ancestor (blocks ../ traversal and sibling-prefix bypass)
            base = os.path.realpath(STATIC_DIR)
            full = os.path.realpath(os.path.join(STATIC_DIR, name))
            try:
                common = os.path.commonpath([base, full])
            except ValueError:
                common = ""
            if common != base or not os.path.isfile(full):
                self._json(404, {"error": "not found"})
                return
            ctype = {"html": "text/html; charset=utf-8", "js": "application/javascript",
                     "css": "text/css"}.get(os.path.splitext(full)[1].lstrip("."),
                                            "application/octet-stream")
            with open(full, "rb") as fh:
                self._send(200, fh.read(), ctype)

        def _libraries(self) -> list:
            out = []
            for d in self._library_dirs():
                exists = os.path.isdir(d)
                count = 0
                if exists:
                    for _dp, _dn, fns in os.walk(d):
                        count += sum(1 for fn in fns
                                     if os.path.splitext(fn)[1].lower() in ps_exts())
                out.append({"path": d, "exists": exists, "archive_count": count})
            return out

        def _report(self, query: dict) -> dict:
            report = pipeline.load_report(state.output_dir) or {"series": []}
            series = report.get("series", [])
            status = (query.get("status") or [""])[0]
            source = (query.get("source") or [""])[0]
            q = (query.get("q") or [""])[0].lower()
            if status:
                series = [s for s in series if s.get("status") == status]
            if source:
                series = [s for s in series
                          if (s.get("sources") or {}).get(source, {}).get("status") == "HIT"]
            if q:
                series = [s for s in series
                          if q in (s.get("clean_title") or "").lower()
                          or q in (s.get("key") or "").lower()]
            return {"generated_at": report.get("generated_at"), "series": series}

        # ---- POST ----
        def do_POST(self):
            if not self._post_ok():
                return
            path = urlparse(self.path).path
            body = self._read_json()
            if path == "/api/settings":
                self._save_settings(body)
            elif path == "/api/scan":
                self._start_scan(body)
            elif path == "/api/series/refresh":
                self._start_refresh(body)
            elif path == "/api/refresh-all":
                self._start_refresh_all(body)
            elif path == "/api/series/override":
                self._override(body)
            elif path == "/api/apply":
                self._apply(body)
            else:
                self._json(404, {"error": "not found"})

        def _save_settings(self, body: dict) -> None:
            # pass `clear` through untouched so save_settings can apply the
            # dict truthy rule ({key: falsy} must NOT clear the key)
            clear = body.get("clear")
            updates = {k: v for k, v in body.items() if k != "clear"}
            with state.write_lock:
                saved = state.save_cfg(updates, clear=clear)
            self._json(200, {"ok": True, "settings": settings.public_settings(saved)})

        def _start_scan(self, body: dict) -> None:
            lib_dirs = [os.path.realpath(d) for d in self._library_dirs()]
            req = body.get("dirs")
            if req is None:
                dirs = lib_dirs  # absent -> scan all registered library dirs
            else:
                if not isinstance(req, list) or not req or not all(
                        isinstance(d, str) and d for d in req):
                    self._json(400, {"error": "dirs must be a non-empty list of paths"})
                    return
                for d in req:
                    if not any(path_within(d, lib) for lib in lib_dirs):
                        self._json(400, {"error": f"path outside library_dirs: {d}"})
                        return
                dirs = list(req)
            if not dirs:
                self._json(400, {"error": "no library dirs configured"})
                return
            use_llm = bool(body.get("use_llm", False))

            def job(j: Job):
                j.progress(0, len(dirs), "scanning")
                for i, d in enumerate(dirs):
                    j.log(f"scan {d}")
                    with state.write_lock:
                        pipeline.run_scan(
                            d, use_llm=use_llm,
                            settings=state.load_cfg(),
                            output_dir=state.output_dir,
                            anilist_transport=state.anilist_transport,
                            naver_transport=state.naver_transport,
                            nl_transport=state.nl_transport,
                            sleep=state.sleep,
                            merge_existing=pipeline.load_report(state.output_dir),
                        )
                    j.progress(i + 1, len(dirs), f"done {d}")

            j = state.jobs.start(job)
            self._json(202, {"job_id": j.id})

        def _start_refresh(self, body: dict) -> None:
            key = body.get("key")
            if not key:
                self._json(400, {"error": "key required"})
                return

            def job(j: Job):
                j.progress(0, 1, f"refresh {key}")
                with state.write_lock:
                    entry = pipeline.refresh_series(
                        key, output_dir=state.output_dir, settings=state.load_cfg(),
                        overrides_path=state.overrides_path,
                        anilist_transport=state.anilist_transport,
                        naver_transport=state.naver_transport,
                        nl_transport=state.nl_transport,
                        sleep=state.sleep,
                        anilist_pace=state.anilist_pace,
                        bypass_cache=bool(body.get("bypass_cache")),
                        providers=body.get("providers"),
                    )
                j.log("refreshed" if entry else "series not found")
                j.progress(1, 1, "done")

            j = state.jobs.start(job)
            self._json(202, {"job_id": j.id})

        def _start_refresh_all(self, body: dict) -> None:
            def job(j: Job):
                report = pipeline.load_report(state.output_dir) or {"series": []}
                keys = [s["key"] for s in report.get("series", [])]
                j.progress(0, len(keys), "refresh-all")
                for i, key in enumerate(keys):
                    with state.write_lock:
                        pipeline.refresh_series(
                            key, output_dir=state.output_dir, settings=state.load_cfg(),
                            overrides_path=state.overrides_path,
                            anilist_transport=state.anilist_transport,
                            naver_transport=state.naver_transport,
                            nl_transport=state.nl_transport,
                            sleep=state.sleep,
                            anilist_pace=state.anilist_pace,
                            bypass_cache=bool(body.get("bypass_cache")),
                        )
                    j.progress(i + 1, len(keys), key)

            j = state.jobs.start(job)
            self._json(202, {"job_id": j.id})

        def _override(self, body: dict) -> None:
            key = body.get("key")
            anilist_id = body.get("anilist_id")
            if not key or anilist_id in (None, ""):
                self._json(400, {"error": "key and anilist_id required"})
                return
            # strict integer check: anything that is not an int -> 400 (no exception)
            if isinstance(anilist_id, bool) or not isinstance(anilist_id, int):
                self._json(400, {"error": "anilist_id must be an integer"})
                return
            with state.write_lock:
                overrides = {}
                if os.path.exists(state.overrides_path):
                    with open(state.overrides_path, "r", encoding="utf-8") as fh:
                        try:
                            overrides = json.load(fh)
                        except json.JSONDecodeError:
                            overrides = {}
                overrides[key] = anilist_id
                # atomic write: temp file in same dir, then os.replace
                directory = os.path.dirname(os.path.abspath(state.overrides_path)) or "."
                os.makedirs(directory, exist_ok=True)
                fd, tmp = tempfile.mkstemp(suffix=".json.tmp", dir=directory)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        json.dump(overrides, fh, ensure_ascii=False, indent=2)
                    os.replace(tmp, state.overrides_path)
                finally:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
            self._json(200, {"ok": True})

        def _apply(self, body: dict) -> None:
            # the whole apply runs under write_lock so concurrent scans/refreshes
            # cannot interleave with archive rewrites
            with state.write_lock:
                report = pipeline.load_report(state.output_dir)
                if report is None:
                    self._json(404, {"error": "no report; run a scan first"})
                    return
                dirs = self._library_dirs()
                keys = body.get("keys")
                result = pipeline.apply_series(
                    report, keys=keys,
                    backup_dir=body.get("backup_dir") or state.load_cfg().get("backup_dir", ""),
                    force=bool(body.get("force")),
                    dry_run=bool(body.get("dry_run", True)),  # safe default
                    allowed_dirs=dirs,
                )
            self._json(200, result)

    return Handler


def ps_exts():
    from . import parser as ps
    return ps.ARCHIVE_EXTS


def serve(host: str = "127.0.0.1", port: int = 8765,
          state: Optional[WebState] = None, open_browser: bool = False):
    """Start the server (blocking). state is injectable for tests."""
    state = state or WebState()
    httpd = ThreadingHTTPServer((host, port), make_handler(state))
    if open_browser:
        import webbrowser
        threading.Timer(0.5, lambda: webbrowser.open(f"http://{host}:{httpd.server_port}/")).start()
    httpd.serve_forever()
    return httpd