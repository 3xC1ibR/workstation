"""Private action receipts. Only explicit projections enter the journal."""

import hashlib
import json
import re
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


def now():
    return time.time_ns() // 1_000_000


def connect(directory):
    root = Path(directory)
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    db = sqlite3.connect(root / "actions.sqlite3", timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS actions (
        cursor INTEGER PRIMARY KEY AUTOINCREMENT, requestId TEXT UNIQUE,
        at INTEGER, digest TEXT, event TEXT)""")
    return db


def read(directory, query):
    params = parse_qs(query)

    def number(key, default):
        raw = params.get(key, [""])[0]
        return int(raw) if re.fullmatch(r"[0-9]{1,18}", raw) else default

    after = number("after", 0)
    limit = min(200, max(1, number("limit", 50)))
    with closing(connect(directory)) as db:
        rows = db.execute(
            """SELECT cursor,requestId,at,event FROM actions
            WHERE cursor>? AND at>=? ORDER BY cursor LIMIT ?""",
            (after, now() - 90 * 86400000, limit),
        )
        events = [
            dict(cursor=r[0], requestId=r[1], at=r[2], **json.loads(r[3])) for r in rows
        ]
    return {"events": events, "after": events[-1]["cursor"] if events else after}


class Attempt:
    def __init__(
        self,
        directory,
        headers,
        body,
        operation,
        scope,
        parameters=None,
        before=None,
        identifier=None,
        source=None,
    ):
        self.directory = directory
        self.at = now()
        headers = {k.lower(): v for k, v in headers.items()}
        source = (
            headers.get("x-action-source")
            or source
            or (
                "home"
                if urlsplit(headers.get("referer", "")).path.startswith(
                    "/proxy/adaptive-home/"
                )
                else "standalone"
            )
        )
        self.event = dict(
            operation=operation,
            scope=scope,
            parameters=parameters or {},
            source=source
            if source in ("home", "component", "agent", "standalone", "automation")
            else "unknown",
            before=before,
            outcome="unknown",
        )
        raw = identifier or headers.get("x-request-id") or str(uuid.uuid4())
        self.id = (
            raw
            if isinstance(raw, str) and re.fullmatch("[a-fA-F0-9-]{32,36}", raw)
            else uuid.uuid5(uuid.NAMESPACE_URL, str(raw)).hex
        )
        digest = hashlib.sha256(
            json.dumps([operation, scope, body], sort_keys=True).encode()
        ).hexdigest()
        self.previous = None
        with closing(connect(directory)) as db, db:
            cursor = db.execute(
                "INSERT OR IGNORE INTO actions(requestId,at,digest,event) VALUES(?,?,?,?)",
                (self.id, self.at, digest, json.dumps(self.event)),
            )
            if not cursor.rowcount:
                row = db.execute(
                    "SELECT digest,event FROM actions WHERE requestId=?", (self.id,)
                ).fetchone()
                self.previous = (
                    json.loads(row[1]) if row[0] == digest else {"outcome": "conflict"}
                )
            else:
                db.execute(
                    "DELETE FROM actions WHERE cursor<=? OR at<?",
                    (cursor.lastrowid - 10000, self.at - 90 * 86400000),
                )

    def finish(self, status, after=None, outcome="completed"):
        if self.previous:
            return
        result = (
            "unknown" if status >= 500 else "rejected" if status >= 400 else outcome
        )
        self.event.update(
            status=int(status), after=after, durationMs=now() - self.at, outcome=result
        )
        with closing(connect(self.directory)) as db, db:
            db.execute(
                "UPDATE actions SET event=? WHERE requestId=?",
                (json.dumps(self.event), self.id),
            )


def asset(directory, root, path, query):
    if path == "/action-history":
        return json.dumps(read(directory, query)).encode(), "application/json"
    if path == "/interfaces.json":
        return (Path(root) / "interfaces.json").read_bytes(), "application/json"
    if path in ("/controls.js", "/controls.html"):
        file = Path(__file__).with_name(path[1:])
        if file.exists():
            return file.read_bytes(), "text/javascript" if path.endswith(
                ".js"
            ) else "text/html"


async def dispatch(request, call_next, directory, root, describe):
    from starlette.responses import JSONResponse, Response

    path = request.url.path
    if request.method == "GET":
        result = asset(directory, root, path, request.url.query)
        if result:
            return Response(
                result[0],
                media_type=result[1],
                headers={"Cache-Control": "private, no-store"},
            )
    elif request.method in ("POST", "PATCH") and request.headers.get(
        "content-type", ""
    ).startswith("application/json"):
        try:
            body = await request.json()
        except (ValueError, UnicodeError):
            body = None
        spec = describe(path, body) if isinstance(body, dict) else None
        if spec:
            outcome = spec.pop("outcome", "completed")
            attempt = Attempt(directory, request.headers, body, **spec)
            if attempt.previous:
                if (
                    attempt.previous["outcome"] == "accepted"
                    and path == "/api/messages"
                ):
                    return JSONResponse({"id": attempt.id}, status_code=202)
                return JSONResponse(
                    {"error": "Check previous submission", "receipt": attempt.previous},
                    status_code=409,
                )
            try:
                response = await call_next(request)
            except Exception:
                attempt.finish(500)
                raise
            attempt.finish(response.status_code, outcome=outcome)
            response.headers["X-Request-Id"] = attempt.id
            return response
    return await call_next(request)
