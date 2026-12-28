"""Durable notification inbox and per-device delivery queue, independent of the catalog."""

from contextlib import contextmanager
from email.utils import parsedate_to_datetime
import json
import logging
import os
import re
import sqlite3
import threading
import time
from urllib.parse import quote, urljoin, urlsplit

import notification_transport

DEFAULT_ORIGIN = "https://rs-macbook-pro.tailffa31c.ts.net:8447"
APPLICATION = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,199}")
SCHEMA = """
CREATE TABLE IF NOT EXISTS identity (id INTEGER PRIMARY KEY CHECK(id=1), private TEXT, public TEXT);
CREATE TABLE IF NOT EXISTS subscriptions (endpoint TEXT PRIMARY KEY, subscription TEXT NOT NULL, device TEXT NOT NULL, label TEXT);
CREATE TABLE IF NOT EXISTS scopes (endpoint TEXT REFERENCES subscriptions ON DELETE CASCADE, application TEXT, PRIMARY KEY(endpoint,application));
CREATE TABLE IF NOT EXISTS settings (application TEXT PRIMARY KEY, muted INTEGER DEFAULT 0, reports INTEGER DEFAULT 1, asks INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS notifications (id INTEGER PRIMARY KEY, application TEXT NOT NULL, idempotency_key TEXT, title TEXT,
 body TEXT, url TEXT, tag TEXT, urgency TEXT, silent INTEGER, category TEXT, created REAL, unread INTEGER DEFAULT 1,
 UNIQUE(application,idempotency_key));
CREATE INDEX IF NOT EXISTS unread_app ON notifications(unread,application);
CREATE TABLE IF NOT EXISTS outbox (notification INTEGER REFERENCES notifications, endpoint TEXT REFERENCES subscriptions ON DELETE CASCADE,
 scope TEXT, next_attempt REAL, attempts INTEGER DEFAULT 0, state TEXT DEFAULT 'pending', PRIMARY KEY(notification,endpoint));
CREATE INDEX IF NOT EXISTS due ON outbox(state,next_attempt);
CREATE TABLE IF NOT EXISTS delivery_failures (
 recorded REAL NOT NULL, notification INTEGER NOT NULL, provider TEXT NOT NULL,
 attempt INTEGER NOT NULL, error TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS notification_taps (
 sequence INTEGER PRIMARY KEY, attempt TEXT NOT NULL UNIQUE, recorded REAL NOT NULL, notification INTEGER,
 application TEXT, path TEXT NOT NULL, method TEXT NOT NULL, open TEXT NOT NULL, open_error TEXT,
 navigate_error TEXT, read TEXT NOT NULL, read_error TEXT);
"""
TAP_LIMIT = 512
TAP_ERROR = re.compile(r"[A-Za-z][A-Za-z0-9 ]{0,79}")


def application_id(value, wildcard=False):
    if value == "*" and wildcard:
        return value
    if not isinstance(value, str) or not APPLICATION.fullmatch(value):
        raise ValueError("Invalid application identifier.")
    return value


def field(value, name, maximum, *, optional=False):
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value.strip() or len(value.encode("utf-8")) > maximum:
        raise ValueError(f"Invalid {name} (limit {maximum} bytes).")
    return value


def retry_delay(header, now, attempts):
    try:
        delay = int(header)
    except (ValueError, TypeError):
        try:
            delay = parsedate_to_datetime(header).timestamp() - now if header else 0
        except (ValueError, TypeError, OverflowError):
            delay = 0
    return max(delay, min(3600, 5 * 2 ** min(attempts, 9)))


class NotificationStore:
    def __init__(self, root, origin=None):
        self.path = root / "notifications.sqlite3"
        self.origin = origin or DEFAULT_ORIGIN
        root.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def connection(self, *, write=False):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def keys(self):
        with self.connection(write=True) as db:
            row = db.execute("SELECT private,public FROM identity").fetchone()
            if row:
                return tuple(row)
            keys = notification_transport.generate_keys()
            db.execute("INSERT INTO identity VALUES (1,?,?)", keys)
            return keys

    def subscribe(self, subscription, scope_application, device_id=None, label=None):
        clean = notification_transport.validate_subscription(subscription)
        endpoint = clean["endpoint"]
        scope = application_id(scope_application, wildcard=True)
        device = field(device_id, "device ID", 200, optional=True) or endpoint
        label = field(label, "label", 200, optional=True)
        with self.connection(write=True) as db:
            db.execute(
                """INSERT INTO subscriptions VALUES (?,?,?,?) ON CONFLICT(endpoint) DO UPDATE SET
                       subscription=excluded.subscription, device=excluded.device,label=excluded.label""",
                (endpoint, json.dumps(clean), device, label),
            )
            db.execute("INSERT OR IGNORE INTO scopes VALUES (?,?)", (endpoint, scope))
        return {"subscribed": True}

    def unsubscribe(self, endpoint):
        field(endpoint, "endpoint", 4096)
        with self.connection(write=True) as db:
            db.execute("DELETE FROM subscriptions WHERE endpoint=?", (endpoint,))
        return {"subscribed": False}

    def settings(self, application, **changes):
        application_id(application)
        if (
            not changes
            or changes.keys() - {"muted", "reports", "asks"}
            or any(type(v) is not bool for v in changes.values())
        ):
            raise ValueError("Notification settings require boolean values.")
        with self.connection(write=True) as db:
            db.execute("INSERT OR IGNORE INTO settings(application) VALUES (?)", (application,))
            for name, value in changes.items():
                db.execute(f"UPDATE settings SET {name}=? WHERE application=?", (value, application))
            # A later unmute applies only to future events.
            db.execute(
                """UPDATE outbox SET state='muted' WHERE state='pending' AND notification IN
                       (SELECT n.id FROM notifications n JOIN settings s USING(application) WHERE application=?
                       AND (s.muted OR (n.category='reports' AND NOT s.reports) OR (n.category='asks' AND NOT s.asks)))""",
                (application,),
            )
        return {"updated": True}

    def record(
        self,
        application,
        title,
        body,
        url=None,
        tag=None,
        idempotency_key=None,
        urgency="normal",
        silent=False,
        category=None,
        target_device=None,
    ):
        application_id(application)
        field(title, "title", 200)
        field(body, "body", 1200)
        field(tag, "tag", 160, optional=True)
        field(idempotency_key, "idempotency key", 512, optional=True)
        field(target_device, "device ID", 200, optional=True)
        if (
            urgency not in ("low", "normal", "high")
            or type(silent) is not bool
            or category not in (None, "reports", "asks")
        ):
            raise ValueError("Invalid notification options.")
        destination = urljoin(
            self.origin + "/",
            field(url, "URL", 1200, optional=True) or "/open/" + quote(application, safe=""),
        )
        parsed = urlsplit(destination)
        if (
            parsed.scheme != "https"
            and not (parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost"))
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or "\\" in destination
            or any(ord(c) < 32 for c in destination)
        ):
            raise ValueError("Use an HTTPS destination or a local application URL.")
        now = time.time()
        with self.connection(write=True) as db:
            existing = db.execute(
                "SELECT id FROM notifications WHERE application=? AND idempotency_key=?",
                (application, idempotency_key),
            ).fetchone()
            if existing:
                return {"id": existing[0], "created": False}
            identifier = db.execute(
                """INSERT INTO notifications(application,idempotency_key,title,body,url,tag,urgency,silent,category,created)
                                    VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (application, idempotency_key, title, body, destination, tag, urgency, silent, category, now),
            ).lastrowid
            settings = db.execute("SELECT * FROM settings WHERE application=?", (application,)).fetchone()
            if not settings or not (settings["muted"] or category and not settings[category]):
                targets = db.execute(
                    """SELECT endpoint,device,application FROM subscriptions JOIN scopes USING(endpoint)
                                     WHERE application IN ('*',?) AND (? IS NULL OR device=?)
                                     ORDER BY application='*',subscriptions.rowid DESC""",
                    (application, target_device, target_device),
                )
                devices = set()
                for target in targets:
                    if target["device"] not in devices:
                        db.execute(
                            "INSERT INTO outbox(notification,endpoint,scope,next_attempt) VALUES (?,?,?,?)",
                            (identifier, target["endpoint"], target["application"], now),
                        )
                        devices.add(target["device"])
            return {"id": identifier, "created": True}

    def status(self, application=None, device_id=None, limit=30):
        if application:
            application_id(application, wildcard=True)
        if not 1 <= limit <= 200:
            raise ValueError("Choose a limit from 1 through 200.")
        scope = application or "*"
        with self.connection() as db:
            counts = dict(
                db.execute("SELECT application,count(*) FROM notifications WHERE unread GROUP BY application")
            )
            settings = {
                r["application"]: {k: bool(r[k]) for k in ("muted", "reports", "asks")}
                for r in db.execute("SELECT * FROM settings")
            }
            subscribed = db.execute(
                """SELECT 1 FROM subscriptions JOIN scopes USING(endpoint)
                                    WHERE device=? AND application=? LIMIT 1""",
                (device_id, scope),
            ).fetchone()
            rows = db.execute(
                """SELECT id,application,title,body,url,tag,urgency,silent,created,unread FROM notifications
                              WHERE ?='*' OR application=? ORDER BY id DESC LIMIT ?""",
                (scope, scope, limit),
            )
            return {
                "subscribed": bool(subscribed),
                "unread_total": sum(counts.values()),
                "unread_by_application": counts,
                "settings": settings,
                **settings.get(scope, {"muted": False, "reports": True, "asks": True}),
                "items": [dict(row) for row in rows],
                "subscriptions": db.execute("SELECT count(*) FROM subscriptions").fetchone()[0],
                "outbox": dict(db.execute("SELECT state,count(*) FROM outbox GROUP BY state")),
            }

    def mark_read(self, application=None, ids=None):
        if application is not None:
            application_id(application)
        if ids is not None and (
            not isinstance(ids, list) or len(ids) > 500 or any(type(i) is not int or i <= 0 for i in ids)
        ):
            raise ValueError("Invalid notification IDs.")
        with self.connection(write=True) as db:
            sql = "UPDATE notifications SET unread=0 WHERE (? IS NULL OR application=?)"
            if ids is not None:
                sql += " AND id IN (" + ",".join("?" for _ in ids) + ")"
            db.execute(sql, (application, application, *(ids or [])))
        return self.status(application)

    def record_tap(
        self,
        attempt,
        path,
        method,
        open,
        read,
        notification=None,
        application=None,
        open_error=None,
        navigate_error=None,
        read_error=None,
    ):
        """Save what one notification tap tried to open. Never store message text or a query string."""
        if not isinstance(attempt, str) or not re.fullmatch(r"[0-9a-f-]{36}", attempt):
            raise ValueError("Invalid tap attempt.")
        if notification is not None and (type(notification) is not int or not 0 < notification < 2**63):
            raise ValueError("Invalid notification ID.")
        if application is not None:
            application_id(application)
        field(path, "path", 1024)
        if not path.startswith("/") or any(c in "?#" or ord(c) < 32 for c in path):
            raise ValueError("Supply a path without a query or fragment.")
        if (
            method not in ("none", "focus", "navigate", "openWindow")
            or open not in ("pending", "ok", "unconfirmed", "failed", "blocked")
            or read not in ("pending", "ok", "failed", "skipped")
        ):
            raise ValueError("Invalid tap outcome.")
        for error in (open_error, navigate_error, read_error):
            if error is not None and (not isinstance(error, str) or not TAP_ERROR.fullmatch(error)):
                raise ValueError("Supply an error name without its message.")
        with self.connection(write=True) as db:
            # The initial copy can arrive after the outcome. It must not replace it.
            db.execute(
                """INSERT INTO notification_taps(attempt,recorded,notification,application,path,method,open,
                       open_error,navigate_error,read,read_error) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(attempt) DO UPDATE SET method=excluded.method,open=excluded.open,
                       open_error=excluded.open_error,navigate_error=excluded.navigate_error,
                       read=excluded.read,read_error=excluded.read_error
                   WHERE excluded.open!='pending' OR excluded.read NOT IN ('pending','skipped')""",
                (attempt, time.time(), notification, application, path, method, open,
                 open_error, navigate_error, read, read_error),
            )
            db.execute(
                "DELETE FROM notification_taps WHERE sequence IN "
                "(SELECT sequence FROM notification_taps ORDER BY sequence DESC LIMIT -1 OFFSET ?)",
                (TAP_LIMIT,),
            )
        return {"recorded": True}

    def taps(self, notification=None, limit=30):
        if not 1 <= limit <= TAP_LIMIT:
            raise ValueError(f"Choose a limit from 1 through {TAP_LIMIT}.")
        with self.connection() as db:
            rows = db.execute(
                """SELECT recorded,notification,application,path,method,open,open_error,navigate_error,read,read_error
                   FROM notification_taps WHERE ? IS NULL OR notification=? ORDER BY sequence DESC LIMIT ?""",
                (notification, notification, limit),
            )
            return [dict(row) for row in rows]

    def dispatch(self, transport=notification_transport.send, clock=time.time):
        now = clock()
        with self.connection(write=True) as db:
            row = db.execute(
                """SELECT n.*,o.endpoint,o.scope,o.attempts,s.subscription FROM outbox o JOIN notifications n
                             ON n.id=o.notification JOIN subscriptions s USING(endpoint) WHERE o.state='pending'
                             AND o.next_attempt<=? ORDER BY o.next_attempt LIMIT 1""",
                (now,),
            ).fetchone()
            if not row:
                return False
            identity = (row["id"], row["endpoint"])
            db.execute(
                "UPDATE outbox SET next_attempt=?,attempts=attempts+1 WHERE notification=? AND endpoint=?",
                (now + 90, *identity),
            )
            unread = db.execute(
                "SELECT count(*) FROM notifications WHERE unread AND (?='*' OR application=?)",
                (row["scope"], row["application"]),
            ).fetchone()[0]
        payload = {key: row[key] for key in ("id", "application", "title", "body", "url", "tag")}
        payload.update(
            scope=row["scope"],
            silent=bool(row["silent"]),
            badge=unread,
            icon=self.origin + "/api/icons/" + quote(row["application"], safe="") + "?fallback=application",
        )
        failure = None
        if now - row["created"] < 86400:
            try:
                code, after = transport(
                    json.loads(row["subscription"]), payload, self.keys()[0], self.origin, row["urgency"]
                )
            except Exception as error:
                # Exception text can contain the subscription endpoint or keys.
                failure = type(error).__name__
                code, after = 503, None
        else:
            code, after = 0, None
        with self.connection(write=True) as db:
            if not 200 <= code < 300:
                db.execute(
                    "INSERT INTO delivery_failures(recorded,notification,provider,attempt,error) VALUES (?,?,?,?,?)",
                    (now, row["id"], urlsplit(row["endpoint"]).hostname or "unknown",
                     row["attempts"] + 1, failure or (f"HTTP {code}" if code else "expired")),
                )
                db.execute(
                    "DELETE FROM delivery_failures WHERE rowid IN "
                    "(SELECT rowid FROM delivery_failures ORDER BY rowid DESC LIMIT -1 OFFSET 512)"
                )
            if code in (404, 410):
                # Recover pending events through the other installation on the same device.
                # Only a definitive expiry permits another endpoint to receive this event.
                db.execute(
                    """
                    INSERT OR IGNORE INTO outbox(notification,endpoint,scope,next_attempt)
                    SELECT notification,endpoint,scope,? FROM (
                        SELECT old.notification, alternate.endpoint, scopes.application AS scope,
                               row_number() OVER (PARTITION BY old.notification ORDER BY
                                   scopes.application='*', alternate.rowid DESC) AS preference
                        FROM outbox old JOIN subscriptions expired ON old.endpoint=expired.endpoint
                        JOIN notifications n ON n.id=old.notification
                        JOIN subscriptions alternate ON alternate.device=expired.device AND alternate.endpoint!=expired.endpoint
                        JOIN scopes ON scopes.endpoint=alternate.endpoint AND scopes.application IN ('*',n.application)
                        WHERE expired.endpoint=? AND expired.subscription=? AND old.state='pending')
                    WHERE preference=1
                    """,
                    (now, row["endpoint"], row["subscription"]),
                )
                db.execute(
                    "DELETE FROM subscriptions WHERE endpoint=? AND subscription=?",
                    (row["endpoint"], row["subscription"]),
                )
            else:
                state = "delivered" if 200 <= code < 300 else "failed"
                if code == 0:
                    state = "expired"
                if (code in (408, 429) or code >= 500) and row["attempts"] < 9:
                    state = "pending"
                db.execute(
                    """UPDATE outbox SET state=?,next_attempt=? WHERE notification=? AND endpoint=? AND state='pending'""",
                    (state, now + retry_delay(after, now, row["attempts"] + 1), *identity),
                )
        return True

    def start_worker(self):
        stop = threading.Event()

        def run():
            while not stop.is_set():
                try:
                    if self.dispatch():
                        continue
                except Exception:
                    logging.error("Notification outbox unavailable. Retrying.")
                stop.wait(1)

        thread = threading.Thread(target=run, name="notification-delivery", daemon=True)
        thread.start()
        return stop
