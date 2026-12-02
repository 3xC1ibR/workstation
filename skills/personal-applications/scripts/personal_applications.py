#!/usr/bin/env python3
"""Command-line interface for publishing, registering, and managing personal web applications."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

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
    default_status_inbox,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="personal-applications",
        description="Publish, register, and manage personal web applications on this workstation.",
    )
    parser.add_argument("--state-home", default=str(default_state_home()), help="Directory for registry, hosted sites, and state.")
    parser.add_argument("--status-inbox", default=str(default_status_inbox()), help="Status skill inbox path for interactive document discovery.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    pub = subparsers.add_parser("publish", help="Publish a static HTML file or directory onto the personal application host.")
    pub.add_argument("identifier", help="Stable lowercase slug (letters, digits, hyphens).")
    pub.add_argument("source", help="Path to an .html file or a directory containing index.html.")
    pub.add_argument("--title", default=None, help="Display title.")
    pub.add_argument("--summary", default="", help="Concise description.")
    pub.add_argument("--category", default="utility", help="Category label.")
    pub.add_argument("--pin", action="store_true", help="Pin to the top of the directory.")
    pub.add_argument("--thread-id", default=None, help="Originating Ribbon Field thread identifier.")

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
    reg.add_argument("--thread-id", default=None, help="Originating Ribbon Field thread identifier.")

    promote = subparsers.add_parser("promote", help="Promote an interactive HTML document from Status into a hosted application.")
    promote.add_argument("status_item", help="Status delivery/report identifier, key, or canonical status ID.")
    promote.add_argument("--id", dest="identifier", default=None, help="Target application slug.")
    promote.add_argument("--title", default=None, help="Optional display title override.")
    promote.add_argument("--summary", default="", help="Optional summary override.")
    promote.add_argument("--no-pin", action="store_true", help="Do not automatically pin the promoted application.")

    lst = subparsers.add_parser("list", help="List discovered and registered applications.")
    lst.add_argument("--json", action="store_true", help="Emit full catalog JSON.")
    lst.add_argument("--all", action="store_true", help="Include offline and archived applications in text output.")

    for action in ("pin", "unpin", "archive", "unarchive", "remove"):
        sub = subparsers.add_parser(action, help=f"{action.capitalize()} an application by identifier.")
        sub.add_argument("identifier", help="Application identifier (for example 'mandarin', 'tailnet:films', or 'status:delivery:...').")

    for svc in ("serve", "start", "install", "status"):
        sub = subparsers.add_parser(svc, help=f"{svc.capitalize()} the personal applications HTTP service.")
        sub.add_argument("--port", type=int, default=DEFAULT_PORT)
        sub.add_argument("--public-url", default=None)

    return parser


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
    status_inbox = Path(args.status_inbox).expanduser().resolve()
    store = DirectoryStore(root, status_inbox=status_inbox, self_port=DEFAULT_PORT)

    try:
        if args.command == "publish":
            entry = store.publish_static(
                args.identifier,
                args.source,
                title=args.title,
                summary=args.summary,
                category=args.category,
                pin=args.pin,
                thread_id=args.thread_id,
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
            )
            print(json.dumps({"application": entry, **format_urls(store, entry)}, indent=2, ensure_ascii=False))
            return 0

        if args.command == "promote":
            entry = store.promote_status_item(
                args.status_item,
                identifier=args.identifier,
                title=args.title,
                summary=args.summary,
                pin=not args.no_pin,
            )
            print(json.dumps({"application": entry, **format_urls(store, entry)}, indent=2, ensure_ascii=False))
            return 0

        if args.command == "list":
            data = store.catalog(base_origin=store.saved_public_url() or f"http://127.0.0.1:{DEFAULT_PORT}", fresh=True)
            if args.json:
                print(json.dumps(data, indent=2, ensure_ascii=False))
                return 0
            sections = [("Pinned", data["pinned"]), ("Active", data["active"]), ("From Status", data["documents"])]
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
