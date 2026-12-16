"""Shared private feedback intake HTTP contract."""

import json
import sqlite3
import re
from urllib.parse import urlsplit, parse_qs, unquote

from notification_http import trusted_notification_origin


def handle_feedback(handler, store, public, dispatcher=None):
    parsed = urlsplit(handler.path)
    route = re.fullmatch(r"/api/applications/([^/]+)/feedback", parsed.path)
    item = re.fullmatch(r"/api/feedback/([^/]+)", parsed.path)
    if parsed.path != "/api/feedback" and not route and not item:
        return False
    origin = handler.headers.get("Origin")
    # Local agent reads use the CLI. Browser writes require an approved app origin.
    local = not origin and handler.headers.get("Host") in handler.local_hosts()
    same_origin_read = (not origin and handler.command in ("GET", "HEAD")
                        and handler.headers.get("Sec-Fetch-Site") == "same-origin")
    if not local and not same_origin_read and (not origin or not trusted_notification_origin(origin, public)):
        handler.close_connection = True
        handler.send_payload(403, {"error": "Open feedback from one of your applications."})
        return True
    if handler.command == "OPTIONS":
        handler.send_payload(204, b"")
        return True
    try:
        if handler.command in ("GET", "HEAD") and not route:
            args = {key: values[0] for key, values in parse_qs(parsed.query).items()}
            result = store.show(unquote(item[1])) if item else store.list(application=args.get("application"),
                status=args.get("status", "open"), limit=int(args.get("limit", 100)))
            handler.send_payload(200, result)
            return True
        if handler.command not in ("POST", "PATCH"):
            handler.send_payload(405, {"error": "Unsupported feedback operation."})
            return True
        length = int(handler.headers.get("Content-Length") or 0)
        if not 0 < length <= 65536 or handler.headers.get_content_type() != "application/json":
            handler.close_connection = True
            raise ValueError("Expected a report within size limits.")
        payload = json.loads(handler.rfile.read(length))
        if not isinstance(payload, dict):
            raise ValueError("Expected a report object.")
        if handler.command == "PATCH" and item:
            result = store.update(unquote(item[1]), **payload)
            handler.send_payload(200, result)
        elif handler.command == "POST" and not item:
            if route:
                payload["application"] = unquote(route[1])
            result = store.submit(**payload)
            # Signal after commit, even if the client disconnects during the response.
            # The worker checks eligibility and retry deadlines in SQLite.
            if dispatcher is not None:
                dispatcher.wake()
            handler.send_payload(201 if result["created"] else 200, result)
        else:
            handler.send_payload(405, {"error": "Unsupported feedback operation."})
    except (ValueError, TypeError, UnicodeError) as error:
        handler.send_payload(400, {"error": str(error) if isinstance(error, ValueError) else "Invalid report fields."})
    except (OSError, sqlite3.Error):
        handler.send_payload(503, {"error": "Your report could not be saved. Keep this page open and try again."})
    return True
