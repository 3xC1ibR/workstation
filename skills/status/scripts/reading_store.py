"""Persist content-free foreground reading measurements."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import re
import sqlite3

from status_store import IDENTIFIER, StatusError

ASK_IDENTIFIER = re.compile(r"[1-9][0-9]{0,17}")
VIEW_IDENTIFIER = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
EMPTY = {"active_dwell_ms": 0, "view_count": 0, "first_viewed_at": None, "last_viewed_at": None,
         "dwell_before_decision_ms": None}
MAX_VIEW_MS = 24 * 60 * 60 * 1000

SCHEMA = """
CREATE TABLE IF NOT EXISTS reading_views (
    kind TEXT NOT NULL, item TEXT NOT NULL, view TEXT NOT NULL,
    active_ms INTEGER NOT NULL, first_at TEXT NOT NULL, last_at TEXT NOT NULL,
    decision_sequence INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (kind, item, view)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS reading_decisions (
    kind TEXT NOT NULL, item TEXT NOT NULL, active_ms INTEGER NOT NULL,
    PRIMARY KEY (kind, item)
) WITHOUT ROWID;
"""

SUMMARY = """
SELECT views.kind, views.item, sum(views.active_ms) AS active_dwell_ms, count(*) AS view_count,
       min(views.first_at) AS first_viewed_at, max(views.last_at) AS last_viewed_at,
       decisions.active_ms AS dwell_before_decision_ms
FROM reading_views AS views LEFT JOIN reading_decisions AS decisions USING (kind, item)
"""


def validate_item(kind, item):
    if (kind not in ("report", "delivery", "ask") or not isinstance(item, str)
            or not (ASK_IDENTIFIER if kind == "ask" else IDENTIFIER).fullmatch(item)):
        raise StatusError("A reading measurement requires a valid item.")


class ReadingStore:
    def __init__(self, root):
        self.path = Path(root).absolute() / "usage" / "reading.sqlite3"

    def summaries(self, kind=None, item=None):
        """Read all totals in one statement, or the total for an exact item."""
        if not self.path.is_file():
            return {}
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as connection:
            connection.row_factory = sqlite3.Row
            where = " WHERE views.kind=? AND views.item=?" if kind is not None else ""
            try:
                rows = connection.execute(SUMMARY + where + " GROUP BY views.kind, views.item",
                                          (kind, item) if where else ())
                return {(row["kind"], row["item"]): {field: row[field] for field in EMPTY} for row in rows}
            except sqlite3.OperationalError as error:
                if "no such table" not in str(error):
                    raise

        return {}

    def summary(self, kind, item):
        validate_item(kind, item)
        return self.summaries(kind, item).get((kind, item), EMPTY.copy())

    def record(self, kind, item, view, active_ms, decision=None, *, now=None):
        validate_item(kind, item)
        if (not isinstance(view, str) or not VIEW_IDENTIFIER.fullmatch(view)
                or type(active_ms) is not int or not 0 <= active_ms <= MAX_VIEW_MS):
            raise StatusError("Invalid reading measurement.")
        if decision is not None and (
            not isinstance(decision, dict) or decision.keys() != {"sequence", "active_ms"}
            or type(decision["sequence"]) is not int or not 1 <= decision["sequence"] <= 2**31 - 1
            or type(decision["active_ms"]) is not int or not 0 <= decision["active_ms"] <= active_ms
        ):
            raise StatusError("Invalid reading decision measurement.")
        observed = (now or datetime.now(timezone.utc)).isoformat(timespec="microseconds")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # The first opening also sets private permissions when several requests arrive together.
        self.path.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.executescript(SCHEMA)
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("""
                INSERT INTO reading_views(kind,item,view,active_ms,first_at,last_at) VALUES(?,?,?,?,?,?)
                ON CONFLICT(kind,item,view) DO UPDATE SET active_ms=excluded.active_ms,last_at=excluded.last_at
                WHERE excluded.active_ms > reading_views.active_ms
                """, (kind, item, view, active_ms, observed, observed))
            if decision is not None:
                changed = connection.execute("""
                    UPDATE reading_views SET decision_sequence=?
                    WHERE kind=? AND item=? AND view=? AND decision_sequence < ?
                    """, (decision["sequence"], kind, item, view, decision["sequence"])).rowcount
                if changed:
                    connection.execute("""
                        INSERT INTO reading_decisions(kind,item,active_ms)
                        SELECT ?,?,coalesce(sum(active_ms),0)+? FROM reading_views WHERE kind=? AND item=? AND view<>?
                        ON CONFLICT(kind,item) DO UPDATE SET active_ms=excluded.active_ms
                        """, (kind, item, decision["active_ms"], kind, item, view))
