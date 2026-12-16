"""Durable feedback intake and agent queue, shared by the directory HTTP API and CLI."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit, urlunsplit
import uuid

APPLICATION = re.compile(r"[a-z0-9][a-z0-9:-]{0,100}\Z")
STATUSES = ("open", "claimed", "resolved", "dismissed")
PENDING_DISPATCH = "status = 'open' AND claimed_by_session_id IS NULL AND dispatched_at IS NULL"
ALIASES = {"tailnet:films": "film-recommender", "tailnet:mandarin": "mandarin-acquisition",
           "tailnet:morning-edition": "morning-edition", "tailnet:status": "status",
           "tailnet:reader": "research-reader", "tailnet:ipad": "ramble-ipad-display",
           "tailnet:port-8444": "cockpit", "personal-applications": "launcher"}


def clean_text(value, name, maximum, *, required=False):
    if not isinstance(value, str) or len(value) > maximum or required and not value.strip():
        raise ValueError(f"{name} must be {'nonempty ' if required else ''}text of at most {maximum} characters.")
    return value.strip()


def canonical_application(value):
    if not isinstance(value, str) or not APPLICATION.fullmatch(value):
        raise ValueError("A valid application is required.")
    return ALIASES.get(value, value)


def repository_path(application, root):
    if application in ("launcher", "status", "research-reader", "bedside-printer"):
        return "/opt/projects/workstation"
    candidate = Path("/opt/projects/apps") / application
    if candidate.is_dir():
        return str(candidate)
    try:
        entries = json.loads((Path(root) / "registry.json").read_text())["applications"]
        for identifier, entry in entries.items():
            if canonical_application(identifier) == application and entry.get("repository"):
                return entry["repository"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


class FeedbackStore:
    def __init__(self, root):
        self.root = Path(root)
        self.path = self.root / "feedback.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(descriptor)
        self.path.chmod(0o600)
        with self.connect() as db:
            # Serialize schema inspection and migration with concurrent CLI starts.
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS feedback_items (
                id TEXT PRIMARY KEY, idempotency_key TEXT UNIQUE NOT NULL,
                application_id TEXT NOT NULL, repository_path TEXT,
                kind TEXT NOT NULL CHECK(kind IN ('bug','feature')),
                summary TEXT NOT NULL, details TEXT NOT NULL,
                context_json TEXT NOT NULL DEFAULT '{}', screenshot_path TEXT,
                status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','claimed','resolved','dismissed')),
                claimed_by_session_id TEXT, claimed_at TEXT,
                resolution_commit TEXT, resolution_note TEXT,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS feedback_queue ON feedback_items(status, created_at)")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(feedback_items)")}
            for name, definition in (
                ("dispatched_at", "TEXT"),
                ("dispatch_message_id", "INTEGER"),
                ("dispatch_attempts", "INTEGER NOT NULL DEFAULT 0"),
                ("next_dispatch_at", "TEXT"),
                ("last_dispatch_error", "TEXT"),
            ):
                if name not in columns:
                    db.execute(f"ALTER TABLE feedback_items ADD COLUMN {name} {definition}")
            db.execute(f"""CREATE INDEX IF NOT EXISTS feedback_pending_dispatch
                           ON feedback_items(next_dispatch_at, created_at) WHERE {PENDING_DISPATCH}""")

    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @staticmethod
    def record(row):
        result = dict(row)
        result["context"] = json.loads(result.pop("context_json"))
        return result

    def submit(self, *, id, application, kind, message, page_url="", page_title="", user_agent="", viewport=""):
        try:
            key = str(uuid.UUID(id))
        except (ValueError, TypeError, AttributeError):
            raise ValueError("A valid submission ID is required.") from None
        application = canonical_application(application)
        if kind not in ("bug", "feature"):
            raise ValueError("Choose a bug report or feature request.")
        details = clean_text(message, "Report", 12000, required=True)
        page_url = clean_text(page_url, "Page address", 4096)
        if page_url:
            parsed = urlsplit(page_url)
            if parsed.scheme not in ("https", "http") or not parsed.hostname:
                raise ValueError("Page address must be HTTP or HTTPS.")
            page_url = urlunsplit((parsed.scheme, parsed.netloc.rsplit("@", 1)[-1], parsed.path, "", ""))
        context = {"page_url": page_url, "page_title": clean_text(page_title, "Page title", 300),
                   "user_agent": clean_text(user_agent, "Browser", 1000),
                   "viewport": clean_text(viewport, "Viewport", 50)}
        context_json = json.dumps(context, ensure_ascii=False, sort_keys=True)
        now = datetime.now(timezone.utc).isoformat()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM feedback_items WHERE idempotency_key=?", (key,)).fetchone()
            if existing:
                if (existing["application_id"], existing["kind"], existing["details"], existing["context_json"]) != (application, kind, details, context_json):
                    raise ValueError("Submission ID has already been used for a different report.")
                return {"id": existing["id"], "created": False, "saved_at": existing["created_at"]}
            db.execute("""INSERT INTO feedback_items
                (id,idempotency_key,application_id,repository_path,kind,summary,details,context_json,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)""", (key, key, application, repository_path(application, self.root), kind,
                details.splitlines()[0][:90], details, context_json, now, now))
        return {"id": key, "created": True, "saved_at": now}

    def next_dispatch(self):
        # SQLite sorts NULL first, so new reports precede scheduled retries.
        with self.connect() as connection:
            row = connection.execute(f"""SELECT id, application_id, repository_path, kind, summary,
                                         created_at, dispatch_attempts, next_dispatch_at
                                         FROM feedback_items WHERE {PENDING_DISPATCH}
                                         ORDER BY next_dispatch_at, created_at LIMIT 1""").fetchone()
            return dict(row) if row else None

    def dispatch_pending(self, identifier):
        with self.connect() as connection:
            return connection.execute(
                f"SELECT 1 FROM feedback_items WHERE id=? AND {PENDING_DISPATCH}", (identifier,)
            ).fetchone() is not None

    def record_dispatch(self, identifier, message_id, timestamp):
        # A recipient can claim the item before its send receipt returns.
        with self.connect() as connection:
            connection.execute("""UPDATE feedback_items SET dispatched_at=?, dispatch_message_id=?,
                                  dispatch_attempts=dispatch_attempts+1, next_dispatch_at=NULL,
                                  last_dispatch_error=NULL WHERE id=? AND dispatched_at IS NULL""",
                               (timestamp, message_id, identifier))

    def record_dispatch_failure(self, identifier, error, next_dispatch_at):
        with self.connect() as connection:
            connection.execute(f"""UPDATE feedback_items SET dispatch_attempts=dispatch_attempts+1,
                                   last_dispatch_error=?, next_dispatch_at=?
                                   WHERE id=? AND {PENDING_DISPATCH}""", (error, next_dispatch_at, identifier))

    def list(self, *, application=None, status="open", limit=100):
        if status not in (*STATUSES, "all"):
            raise ValueError("Unknown feedback status.")
        if not 1 <= limit <= 500:
            raise ValueError("Limit must be between 1 and 500.")
        clauses, args = [], []
        if application:
            clauses.append("application_id=?")
            args.append(canonical_application(application))
        if status != "all":
            clauses.append("status=?")
            args.append(status)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.connect() as db:
            return [self.record(row) for row in db.execute("SELECT * FROM feedback_items" + where + " ORDER BY created_at LIMIT ?", (*args, limit))]

    def show(self, identifier):
        with self.connect() as db:
            row = db.execute("SELECT * FROM feedback_items WHERE id=?", (identifier,)).fetchone()
            if row is None:
                raise ValueError("Feedback record not found.")
            return self.record(row)

    def update(self, identifier, *, status, owner="", resolution="", commit=""):
        if status not in STATUSES:
            raise ValueError("Unknown feedback status.")
        owner = clean_text(owner, "Owner", 200)
        resolution = clean_text(resolution, "Resolution", 4000)
        commit = clean_text(commit, "Commit", 100)
        if status == "claimed" and not owner:
            raise ValueError("An agent session ID is required to claim a report.")
        now = datetime.now(timezone.utc).isoformat()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM feedback_items WHERE id=?", (identifier,)).fetchone()
            if row is None:
                raise ValueError("Feedback record not found.")
            if status == "claimed":
                if row["status"] not in ("open", "claimed") or row["status"] == "claimed" and row["claimed_by_session_id"] != owner:
                    raise ValueError("This report is already claimed or closed.")
                db.execute("UPDATE feedback_items SET status=?,claimed_by_session_id=?,claimed_at=?,updated_at=? WHERE id=?",
                           (status, owner, row["claimed_at"] or now, now, identifier))
            else:
                db.execute("UPDATE feedback_items SET status=?,resolution_note=?,resolution_commit=?,updated_at=? WHERE id=?",
                           (status, resolution, commit, now, identifier))
            return self.record(db.execute("SELECT * FROM feedback_items WHERE id=?", (identifier,)).fetchone())
