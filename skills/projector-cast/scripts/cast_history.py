"""Bounded, machine-local ledger of casts. Never persist media URLs or paths."""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone


def connection(directory):
    database = sqlite3.connect(directory / "casts.sqlite3", timeout=5)
    database.execute("CREATE TABLE IF NOT EXISTS casts (id INTEGER PRIMARY KEY, record TEXT NOT NULL)")
    return database


def record(directory, *, app, title=None, content_id=None, media_type=None, tmdb=None,
           season=None, episode=None, duration_ms=None, elapsed_ms=None, outcome="playing",
           takeover_from=None, idle_confirmed=None):
    entry = dict(timestamp=datetime.now(timezone.utc).isoformat(), app=app, outcome=outcome,
                 title=title[:240] if title and "://" not in title else None,
                 content_id=content_id, media_type=media_type, tmdb=tmdb,
                 season=season, episode=episode, duration_ms=duration_ms, elapsed_ms=elapsed_ms)
    if takeover_from is not None:
        entry.update(takeover=True, previous_state=takeover_from, idle_confirmed=idle_confirmed)
    with closing(connection(directory)) as database, database:
        database.execute("INSERT INTO casts(record) VALUES (?)", (json.dumps(
            {key: value for key, value in entry.items() if value is not None}),))
        database.execute("DELETE FROM casts WHERE id <= (SELECT max(id)-2000 FROM casts)")


def recent(directory, limit=20):
    with closing(connection(directory)) as database:
        return [json.loads(row[0]) for row in database.execute(
            "SELECT record FROM casts ORDER BY id DESC LIMIT ?", (min(limit, 2000),))]
