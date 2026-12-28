#!/usr/bin/env python3
"""Command-line interface for publishing, registering, and managing personal applications and widgets."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import uuid

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from directory_server import (
    DEFAULT_PORT,
    inspect_running_service,
    install_launch_agent,
    make_server,
    start_detached,
)
from directory_store import (
    DirectoryError,
    DirectoryStore,
    default_state_home,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="personal-applications",
        description="Publish, register, and manage personal applications and widgets on this workstation.",
    )
    parser.add_argument("--state-home", default=str(default_state_home()), help="Directory for registry, hosted sites, and state.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    pub = subparsers.add_parser("publish", help="Publish a static HTML file or directory onto the personal application host.")
    pub.add_argument("identifier", help="Stable lowercase slug (letters, digits, hyphens).")
    pub.add_argument("source", help="Path to an .html file or a directory containing index.html.")
    pub.add_argument("--title", default=None, help="Display title.")
    pub.add_argument("--summary", default="", help="Concise description.")
    pub.add_argument("--category", default="utility", help="Category label.")
    pub.add_argument("--pin", action="store_true", help="Pin to the top of the directory.")
    pub.add_argument("--thread-id", default=None, help="Originating session thread identifier.")
    pub.add_argument("--expires", default=None, metavar="YYYY-MM-DD",
                     help="Last day the application stays active; afterwards the directory archives it. 'none' clears the date.")

    reg = subparsers.add_parser("register", help="Register a backend-served web application.")
    reg.add_argument("identifier", help="Stable lowercase slug (letters, digits, hyphens).")
    reg.add_argument("--url", default=None, help="Full HTTP/HTTPS URL of an externally served application.")
    reg.add_argument("--port", type=int, default=None, help="Local loopback port (127.0.0.1:<port>).")
    reg.add_argument("--proxy", action="store_true", help="Proxy traffic through /proxy/<identifier>/ on the directory host.")
    reg.add_argument("--path-prefix", default="", help="Optional upstream path prefix.")
    reg.add_argument("--title", default=None, help="Display title.")
    reg.add_argument("--summary", default="", help="Concise description.")
    reg.add_argument("--category", default="service", help="Category label.")
    reg.add_argument("--pin", action="store_true", help="Pin to the top of the directory.")
    reg.add_argument("--thread-id", default=None, help="Originating session thread identifier.")
    reg.add_argument("--repository", default=None,
                     help="Application repository; defaults to the git repository containing the current directory under /opt/projects/apps.")

    chk = subparsers.add_parser("check", help="Check applications against their definition of done.")
    chk.add_argument("applications", nargs="*", help="Application names or paths under /opt/projects/apps (default: the current directory).")
    chk.add_argument("--interfaces", action="store_true", help="Require the interface manifest and installed agent tools.")
    usage = subparsers.add_parser("usage", help="Summarize private submissions by app and surface.")
    usage.add_argument("--days", type=int, default=30, choices=range(1,91), metavar="1..90")
    discover = subparsers.add_parser("interfaces", help="Read app interface declarations without executing app code.")
    discover.add_argument("application", nargs="?", help="Application name or path. Omit to list all declared applications.")
    chk.add_argument("--all", action="store_true", help="Check every application under /opt/projects/apps.")
    chk.add_argument("--json", action="store_true", help="Print machine-readable results.")

    lst = subparsers.add_parser("list", help="List discovered and registered applications.")
    lst.add_argument("--json", action="store_true", help="Emit full catalog JSON.")
    lst.add_argument("--all", action="store_true", help="Include offline and archived applications in text output.")

    for action in ("pin", "unpin", "archive", "unarchive", "remove"):
        sub = subparsers.add_parser(action, help=f"{action.capitalize()} an application by identifier.")
        sub.add_argument("identifier", help="Application identifier (for example 'mandarin' or 'tailnet:films').")

    widget = subparsers.add_parser("widget", help="Publish and manage App Hub widgets for iPhone and iPad.")
    widgets = widget.add_subparsers(dest="operation", required=True)
    for operation, help_text in (
        ("publish", "Create a widget or replace its contents under a stable ID."),
        ("validate", "Validate a JSON snapshot without publishing it."),
        ("list", "List widget metadata in order of creation, newest first."),
        ("show", "Read a complete widget snapshot."),
        ("remove", "Remove a widget from App Hub."),
    ):
        command = widgets.add_parser(operation, help=help_text)
        if operation in ("publish", "show", "remove"):
            command.add_argument("identifier", help="Stable lowercase widget slug.")
        if operation in ("publish", "validate"):
            command.add_argument("source", help="JSON file path or - for standard input.")
        command.add_argument("--json", action="store_true", help="Emit JSON (default).")

    notify = subparsers.add_parser("notify", help="Record a notification and queue push delivery.")
    notify.add_argument("identifier")
    for name in ("title", "body", "url", "tag", "idempotency-key"):
        notify.add_argument("--" + name, required=name in ("title","body"))
    notify.add_argument("--urgency", choices=("low","normal","high"), default="normal")
    notify.add_argument("--silent", action="store_true")
    history = subparsers.add_parser("notifications").add_subparsers(dest="operation", required=True)
    history.add_parser("status")
    listing = history.add_parser("list")
    listing.add_argument("--application")
    listing.add_argument("--limit", type=int, default=30)
    taps = history.add_parser("taps", help="List what recent notification taps tried to open, and the outcome.")
    taps.add_argument("--notification", type=int)
    taps.add_argument("--limit", type=int, default=30)

    feedback = subparsers.add_parser("feedback", help="Read and process saved bug reports and feature requests.")
    feedback_commands = feedback.add_subparsers(dest="operation", required=True)
    feedback_list = feedback_commands.add_parser("list", help="List reports as JSON; defaults to open reports.")
    feedback_list.add_argument("--application")
    feedback_list.add_argument("--status", choices=("open", "claimed", "resolved", "dismissed", "all"), default="open")
    feedback_list.add_argument("--limit", type=int, default=100)
    feedback_list.add_argument("--json", action="store_true")
    feedback_submit = feedback_commands.add_parser("submit")
    feedback_submit.add_argument("application")
    feedback_submit.add_argument("--kind", required=True, choices=("bug", "feature"))
    feedback_submit.add_argument("--text", required=True)
    feedback_submit.add_argument("--url", default="")
    feedback_submit.add_argument("--idempotency-key", default=None)
    feedback_submit.add_argument("--json", action="store_true")
    for operation in ("show", "claim", "resolve", "dismiss"):
        command = feedback_commands.add_parser(operation)
        command.add_argument("identifier")
        command.add_argument("--json", action="store_true")
        if operation == "claim":
            command.add_argument("--session-id", default=None)
        if operation in ("resolve", "dismiss"):
            command.add_argument("--note", required=True)
        if operation == "resolve":
            command.add_argument("--commit", default="")
            command.add_argument("--notify", action="store_true")

    for svc in ("serve", "start", "install", "status"):
        sub = subparsers.add_parser(svc, help=f"{svc.capitalize()} the personal applications HTTP service.")
        sub.add_argument("--port", type=int, default=DEFAULT_PORT)
        sub.add_argument("--public-url", default=None)

    return parser


def current_application_repository() -> str | None:
    """Return the application repository containing the current directory, if any."""
    from application_check import application_directories, inside

    current = Path.cwd().resolve()
    for directory in application_directories():
        if inside(current, directory):
            return str(directory)
    return None


def format_urls(store: DirectoryStore, entry: dict) -> dict:
    public_url = store.saved_public_url()
    base = public_url or f"http://127.0.0.1:{DEFAULT_PORT}"
    identifier = entry["id"]
    kind = entry.get("kind")
    if kind == "hosted_static":
        return {
            "viewer_url": f"{base}/open/{identifier}",
            "direct_url": f"{base}/applications/{identifier}/",
            "state_api_url": f"{base}/api/applications/{identifier}/state",
            "directory_url": f"{base}/",
        }
    if kind == "proxied_service":
        return {
            "viewer_url": f"{base}/open/{identifier}",
            "direct_url": f"{base}/proxy/{identifier}/",
            "directory_url": f"{base}/",
        }
    return {
        "direct_url": entry.get("url"),
        "directory_url": f"{base}/",
    }


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    root = Path(args.state_home).expanduser().resolve()
    store = DirectoryStore(root, self_port=DEFAULT_PORT)

    try:
        if args.command == "widget":
            from application_widgets import widget_command
            print(json.dumps(widget_command(args, store), indent=2, ensure_ascii=False))
            return 0
        if args.command == "feedback":
            from application_feedback import FeedbackStore
            feedback = FeedbackStore(root)
            if args.operation == "list":
                result = feedback.list(application=args.application, status=args.status, limit=args.limit)
            elif args.operation == "show":
                result = feedback.show(args.identifier)
            elif args.operation == "submit":
                result = feedback.submit(id=args.idempotency_key or str(uuid.uuid4()), application=args.application,
                                         kind=args.kind, message=args.text, page_url=args.url)
            elif args.operation == "claim":
                owner = args.session_id or os.environ.get("AGENT_COORD_SESSION_ID") or os.environ.get("CODEX_THREAD_ID") or ""
                result = feedback.update(args.identifier, status="claimed", owner=owner)
            else:
                result = feedback.update(args.identifier, status="resolved" if args.operation == "resolve" else "dismissed",
                                         resolution=args.note, commit=getattr(args, "commit", ""))
                if getattr(args, "notify", False):
                    from application_notifications import NotificationStore
                    NotificationStore(root, store.saved_public_url()).record(result["application_id"],
                        "Feedback resolved", args.note, store.saved_public_url() or "", None,
                        "feedback-resolved:" + result["id"], "low", False)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        if args.command in ("notify", "notifications"):
            from application_notifications import NotificationStore
            notifications = NotificationStore(root, store.saved_public_url())
            if args.command == "notify":
                result = notifications.record(args.identifier, args.title, args.body, args.url, args.tag,
                                              args.idempotency_key, args.urgency, args.silent)
            elif args.operation == "list":
                result = notifications.status(args.application, limit=args.limit)["items"]
            elif args.operation == "taps":
                result = notifications.taps(args.notification, args.limit)
            else:
                result = notifications.status()
                result.pop("items")
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        if args.command == "publish":
            entry = store.publish_static(
                args.identifier,
                args.source,
                title=args.title,
                summary=args.summary,
                category=args.category,
                pin=args.pin,
                thread_id=args.thread_id,
                expires_on=args.expires,
            )
            print(json.dumps({"application": entry, **format_urls(store, entry)}, indent=2, ensure_ascii=False))
            return 0

        if args.command == "register":
            entry = store.register_service(
                args.identifier,
                url=args.url,
                port=args.port,
                proxy=args.proxy,
                path_prefix=args.path_prefix,
                title=args.title,
                summary=args.summary,
                category=args.category,
                pin=args.pin,
                thread_id=args.thread_id,
                repository=args.repository or current_application_repository(),
            )
            print(json.dumps({"application": entry, **format_urls(store, entry)}, indent=2, ensure_ascii=False))
            return 0

        if args.command == "usage":
            import time
            from application_check import application_directories
            from application_usage import usage
            print(json.dumps(usage(application_directories(), args.days, time.time()), indent=2))
            return 0

        if args.command == "interfaces":
            from application_check import application_directories, resolve_application
            from application_interfaces import read_interfaces

            if args.application:
                result = read_interfaces(resolve_application(args.application))
            else:
                result = [read_interfaces(path) for path in application_directories()
                          if (path / "interfaces.json").is_file()]
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0

        if args.command == "check":
            from application_check import check_applications, format_report, report_dictionary

            reports = check_applications(args.applications, every=args.all, require_interfaces=args.interfaces)
            if args.json:
                print(json.dumps([report_dictionary(report) for report in reports], indent=2))
            else:
                print("\n\n".join(format_report(report) for report in reports))
            return 1 if any(report.status == "FAIL" for report in reports) else 0

        if args.command == "list":
            data = store.catalog(base_origin=store.saved_public_url() or f"http://127.0.0.1:{DEFAULT_PORT}", fresh=True)
            if args.json:
                print(json.dumps(data, indent=2, ensure_ascii=False))
                return 0
            sections = [("Pinned", data["pinned"]), ("Active", data["active"])]
            if args.all:
                sections.append(("Offline & Archived", data["inactive"]))
            for heading, items in sections:
                if not items:
                    continue
                print(f"\n{heading} ({len(items)})")
                for item in items:
                    print(f"  [{item['availability']:9s}] {item['id']:32s} {item['title']}  ->  {item['url']}")
            if not any(items for _, items in sections):
                print("No applications discovered or registered yet.")
            return 0

        if args.command == "pin":
            print(json.dumps(store.set_pinned(args.identifier, True), indent=2))
            return 0
        if args.command == "unpin":
            print(json.dumps(store.set_pinned(args.identifier, False), indent=2))
            return 0
        if args.command == "archive":
            print(json.dumps(store.set_archived(args.identifier, True), indent=2))
            return 0
        if args.command == "unarchive":
            print(json.dumps(store.set_archived(args.identifier, False), indent=2))
            return 0
        if args.command == "remove":
            removed = store.remove_application(args.identifier)
            print(json.dumps({"removed": removed, "id": args.identifier}, indent=2))
            return 0 if removed else 1

        if args.command == "serve":
            server = make_server(store, port=args.port, public_url=args.public_url)
            print(f"http://127.0.0.1:{server.server_port}/", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server.server_close()
            return 0
        if args.command == "start":
            health = start_detached(root, args.port, args.public_url)
            print(json.dumps({"local_url": f"http://127.0.0.1:{args.port}/", "health": health}, indent=2))
            return 0
        if args.command == "install":
            result = install_launch_agent(root, args.port, args.public_url)
            print(json.dumps({"local_url": f"http://127.0.0.1:{args.port}/", **result}, indent=2))
            return 0
        if args.command == "status":
            health = inspect_running_service(root, args.port)
            print(json.dumps({"running": health is not None, "local_url": f"http://127.0.0.1:{args.port}/", "health": health}, indent=2))
            return 0
    except (DirectoryError, ValueError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
