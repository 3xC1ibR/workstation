"""HTTP routes for the Operations view.

GET  /operations                              the view
GET  /api/operations/inventory                applications, published pages and LaunchAgents (live)
GET  /api/operations/compliance               definition-of-done reports for every application
GET  /api/operations/jobs/<label>             one LaunchAgent (live)
GET  /api/operations/jobs/<label>/log         the last lines of the job's log
POST /api/operations/jobs/control             {label, action}; same-origin and session token required
"""
from __future__ import annotations

import json
import re
import secrets
from urllib.parse import unquote, urlsplit

from launch_agents import ControlError, read_log_tail

JOB_ROUTE = re.compile(r"/api/operations/jobs/([^/]+)(/log)?")
CONTROL_ROUTE = "/api/operations/jobs/control"
MAX_CONTROL_BYTES = 1024


def handle_operations(handler, operations, token: str) -> bool:
    """Serve an Operations API request; return False when the path belongs to another route."""
    path = urlsplit(handler.path).path
    if not path.startswith("/api/operations/"):
        return False
    try:
        if handler.command in ("GET", "HEAD"):
            if path == "/api/operations/inventory":
                handler.send_payload(200, operations.build())
            elif path == "/api/operations/compliance":
                handler.send_payload(200, operations.compliance.run())
            elif match := JOB_ROUTE.fullmatch(path):
                job = operations.launch_agents.job(unquote(match[1]))
                if match[2]:
                    handler.send_payload(200, {"label": job["label"], "path": job["log_path"],
                                               "lines": read_log_tail(job["log_path"])})
                else:
                    handler.send_payload(200, job)
            else:
                handler.send_payload(404, {"error": "Operations resource not found."})
            return True
        if handler.command != "POST" or path != CONTROL_ROUTE:
            handler.send_payload(405, {"error": "Unsupported operations request."})
            return True
        if not handler.trusted_origin() or not secrets.compare_digest(handler.headers.get("X-Directory-Token", ""), token):
            handler.send_payload(403, {"error": "Refresh the Operations page before controlling jobs."})
            return True
        length = int(handler.headers.get("Content-Length") or "0")
        if not 0 < length <= MAX_CONTROL_BYTES or handler.headers.get_content_type() != "application/json":
            raise ControlError("Expected a JSON payload within size limits.")
        body = json.loads(handler.rfile.read(length))
        if not isinstance(body, dict) or set(body) != {"label", "action"}:
            raise ControlError("The request must contain exactly a label and an action.")
        handler.send_payload(200, operations.launch_agents.control(body["label"], body["action"]))
    except ControlError as error:
        handler.send_payload(error.status, {"error": str(error)})
    except (ValueError, UnicodeError):
        handler.send_payload(400, {"error": "Malformed operations request."})
    return True
