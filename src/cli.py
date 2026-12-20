"""CLI: scan / apply / report / serve."""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import archive as arch
from . import comicinfo as ci
from . import pipeline
from .llm import LLMClient, LLMUnavailable


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="kavita-matcher", description="Match local manga with AniList and write ComicInfo.xml")
    sub = p.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="dry-run scan: match + write XML + report")
    scan.add_argument("dir")
    scan.add_argument("--limit", type=int, default=None)
    scan.add_argument("--only", default=None, help="substring filter on path/filename")
    scan.add_argument("--no-llm", action="store_true", help="skip all LLM calls")
    scan.add_argument("--resume", action="store_true", help="reuse cached responses aggressively")
    scan.add_argument("--llm-url", default=None, help="defaults to settings llm_url")
    scan.add_argument("--llm-model", default=None)
    scan.add_argument("--overrides", default="overrides.json")
    scan.add_argument("--output", default=pipeline.OUTPUT_DIR)
    scan.add_argument("--volume-as-number", action="store_true",
                      help="for volume units also set Number (not only Volume)")

    apply_p = sub.add_parser(
        "apply",
        help="apply MATCHED series from a scan report (archives only); DRY-RUN by default",
    )
    apply_p.add_argument("--report", default=os.path.join(pipeline.OUTPUT_DIR, "report.json"))
    apply_p.add_argument("--backup-dir", required=True)
    apply_p.add_argument("--force", action="store_true",
                         help="overwrite non-empty ComicInfo fields when merging")
    apply_p.add_argument("--execute", action="store_true",
                         help="actually modify archives (default is a dry-run preview)")

    rep = sub.add_parser("report", help="re-render report.md from report.json")
    rep.add_argument("--report", default=os.path.join(pipeline.OUTPUT_DIR, "report.json"))
    rep.add_argument("--output-md", default=os.path.join(pipeline.OUTPUT_DIR, "report.md"))

    serve = sub.add_parser("serve", help="settings web UI (library dirs, API keys, providers)")
    serve.add_argument("--host", default="127.0.0.1",
                       help="bind address; non-loopback requires --allow-remote")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--output", default=pipeline.OUTPUT_DIR)
    serve.add_argument("--config", default=None, help="settings.json path (default config/settings.json)")
    serve.add_argument("--no-browser", action="store_true")
    serve.add_argument("--allow-remote", action="store_true",
                       help="allow binding to a non-loopback host (use a reverse proxy/firewall)")
    return p


def pipeline_default_llm_url() -> str:
    from .llm import DEFAULT_URL

    return DEFAULT_URL


def cmd_scan(args) -> int:
    from . import settings as st

    cfg = st.load_settings()
    llm = None
    if not args.no_llm:
        url = args.llm_url or cfg.get("llm_url") or pipeline_default_llm_url()
        try:
            llm = LLMClient(base_url=url, model=args.llm_model or cfg.get("llm_model") or None)
            llm._resolve_model()  # fail fast with a clear message
        except LLMUnavailable as exc:
            print(f"LLM unavailable ({exc}); continuing without LLM", file=sys.stderr)
            llm = None
    report = pipeline.run_scan(
        args.dir,
        llm=llm,
        use_llm=llm is not None,
        resume=args.resume,
        limit=args.limit,
        only=args.only,
        overrides_path=args.overrides,
        output_dir=args.output,
        volume_as_number=args.volume_as_number,
        settings=cfg,
    )
    n = len(report["series"])
    print(f"scanned {n} series -> {args.output}/report.json, report.md, xml/")
    for s in report["series"]:
        print(f"  [{s['status']}] {s['clean_title']} (anilist={s['anilist_id']}, score={s['score']})")
    return 0


def cmd_apply(args) -> int:
    if not os.path.exists(args.report):
        print(f"report not found: {args.report}", file=sys.stderr)
        return 2
    with open(args.report, "r", encoding="utf-8") as fh:
        report = json.load(fh)

    execute = bool(getattr(args, "execute", False))
    applied = skipped = would = 0
    for s in report.get("series", []):
        if s.get("status") != "MATCHED":
            skipped += len(s.get("files", []))
            continue
        for f in s.get("files", []):
            path = f["path"]
            if not os.path.exists(path):
                print(f"SKIP missing: {path}")
                skipped += 1
                continue
            if f.get("ext", "").lower() == ".cbr":
                print(f"SKIP cbr (report only): {path}")
                skipped += 1
                continue
            if f.get("is_range"):
                print(f"SKIP range archive: {path}")
                skipped += 1
                continue
            if not arch.snapshot_matches(path, f.get("snapshot") or {}):
                print(f"SKIP archive changed since scan: {path}")
                skipped += 1
                continue
            xml_path = f.get("xml_path")
            if not xml_path or not os.path.exists(xml_path):
                print(f"SKIP no generated xml: {path}")
                skipped += 1
                continue
            if execute:
                _apply_one(path, xml_path, args.backup_dir, force=args.force)
                applied += 1
                print(f"APPLIED {path}")
            else:
                would += 1
                print(f"WOULD APPLY {path}")
    if execute:
        print(f"done: applied={applied} skipped={skipped}")
    else:
        print(f"dry-run: would apply {would} archive(s), skipped={skipped}")
        print("no archives were modified; re-run with --execute to apply")
    return 0


def _apply_one(archive_path: str, xml_path: str, backup_dir: str, force: bool = False) -> None:
    with open(xml_path, "rb") as fh:
        new_bytes = fh.read()
    import xml.etree.ElementTree as ET

    new_root = ET.fromstring(new_bytes)
    existing_bytes = arch.read_comicinfo(archive_path)
    if existing_bytes is not None:
        existing_root = ET.fromstring(existing_bytes)
        merged = ci.merge_existing(existing_root, new_root, force=force)
        new_bytes = ci.serialize(merged)
    arch.rewrite_archive(archive_path, new_bytes, backup_dir=backup_dir)


def cmd_report(args) -> int:
    if not os.path.exists(args.report):
        print(f"report not found: {args.report}", file=sys.stderr)
        return 2
    with open(args.report, "r", encoding="utf-8") as fh:
        report = json.load(fh)
    pipeline._write_md(report, args.output_md)
    print(f"wrote {args.output_md}")
    return 0


def _is_loopback(host: str) -> bool:
    """True for 127.0.0.1 / localhost / ::1 (optionally with a port)."""
    h = (host or "").strip().lower()
    if h.startswith("["):
        end = h.find("]")
        if end != -1:
            h = h[1:end]
    elif h.count(":") == 1:
        h = h.rsplit(":", 1)[0]
    return h in ("127.0.0.1", "localhost", "::1")


def cmd_serve(args) -> int:
    from . import web

    if not _is_loopback(args.host) and not args.allow_remote:
        print(f"refusing to bind non-loopback host {args.host!r} without --allow-remote",
              file=sys.stderr)
        return 2

    state = web.WebState(
        settings_path=args.config or web.settings.DEFAULT_PATH,
        output_dir=args.output,
        allowed_hosts=[args.host],
    )
    print(f"kavita-matcher UI: http://{args.host}:{args.port}/  (Ctrl+C to stop)")
    web.serve(host=args.host, port=args.port, state=state,
              open_browser=not args.no_browser)
    return 0


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "scan":
        return cmd_scan(args)
    if args.command == "apply":
        return cmd_apply(args)
    if args.command == "report":
        return cmd_report(args)
    if args.command == "serve":
        return cmd_serve(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())