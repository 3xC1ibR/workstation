"""Origin checks and JSON contract for the directory's notification API."""

import json
import re
import sqlite3
from urllib.parse import parse_qs, unquote, urlsplit


def trusted_notification_origin(value, public):
    try:
        parsed = urlsplit(value)
        port = parsed.port
        if (
            parsed.path
            or parsed.query
            or parsed.fragment
            or parsed.username is not None
            or parsed.password is not None
            or not parsed.hostname
            or port == 0
        ):
            return False
        if parsed.hostname in ("localhost", "127.0.0.1", "::1"):
            return parsed.scheme in ("https", "http")
        return bool(public and parsed.scheme == "https" and parsed.hostname == public[2])
    except ValueError:
        return False


def handle_notifications(handler, store, public):
    parsed = urlsplit(handler.path)
    path = parsed.path
    app_route = re.fullmatch(r"/api/applications/([^/]+)/(notifications|notification-settings)", path)
    if not path.startswith("/api/notifications/") and not app_route:
        return False
    origin = handler.headers.get("Origin")
    if origin and not trusted_notification_origin(origin, public):
        handler.close_connection = True
        handler.send_payload(403, {"error": "Origin is not allowed."})
        return True
    verb = handler.command
    try:
        if verb == "OPTIONS":
            handler.send_payload(204, b"")
            return True
        args = {key: values[0] for key, values in parse_qs(parsed.query).items()}
        body = {}
        if verb in ("POST", "PUT", "DELETE"):
            length = int(handler.headers.get("Content-Length") or 0)
            if not 0 < length <= 16384 or handler.headers.get_content_type() != "application/json":
                handler.close_connection = True
                raise ValueError("Expected a bounded JSON object.")
            body = json.loads(handler.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError("Expected a JSON object.")
        if verb in ("HEAD", "GET") and path == "/api/notifications/vapid-public-key":
            import pywebpush  # Verify the installed transport before advertising availability.

            result = {"public_key": store.keys()[1], "enabled": True}
        elif verb in ("HEAD", "GET") and path == "/api/notifications/status":
            result = store.status(args.get("application"), args.get("device_id"), int(args.get("limit", 30)))
        elif verb == "POST" and path == "/api/notifications/subscriptions":
            result = store.subscribe(**body)
        elif verb == "DELETE" and path == "/api/notifications/subscriptions":
            result = store.unsubscribe(**body)
        elif verb == "POST" and path == "/api/notifications/read":
            result = store.mark_read(**body)
        elif verb == "POST" and path == "/api/notifications/taps":
            result = store.record_tap(**body)
        elif verb == "POST" and app_route and app_route[2] == "notifications":
            result = store.record(unquote(app_route[1]), **body)
        elif verb == "PUT" and app_route and app_route[2] == "notification-settings":
            result = store.settings(unquote(app_route[1]), **body)
        else:
            handler.send_payload(404, {"error": "Unknown notification operation."})
            return True
        handler.send_payload(200, result)
    except (TypeError, ValueError, OverflowError) as error:
        handler.send_payload(
            400, {"error": str(error) if isinstance(error, ValueError) else "Invalid notification fields."}
        )
    except (sqlite3.Error, ImportError, OSError):
        handler.send_payload(503, {"enabled": False, "error": "Notification service unavailable."})
    return True
