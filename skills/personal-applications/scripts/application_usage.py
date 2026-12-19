"""Count local outcomes without invoking manifests or collecting private action details."""

import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

CENTRAL = ZoneInfo("America/Chicago")


def summary(directory, since):
    result = dict(
        owner=directory.name,
        coverage="no records",
        activeDays=0,
        submissions=0,
        agentSubmissions=0,
        completed=0,
        sources={},
        outcomes={},
        operations={},
    )
    database = directory / "actions.sqlite3"
    if not database.is_file():
        return result
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            columns = {r[1] for r in db.execute("PRAGMA table_info(actions)")}
            timestamp = "at / 1000.0" if "at" in columns else "started"
            rows = db.execute(
                f"""SELECT {timestamp}, json_extract(event,'$.source'),
                json_extract(event,'$.operation'), json_extract(event,'$.outcome')
                FROM actions WHERE {timestamp} >= ? AND event IS NOT NULL""",
                (since,),
            ).fetchall()
    except sqlite3.Error:
        result["coverage"] = "unavailable"
        return result
    sources, outcomes, operations, dates = Counter(), Counter(), Counter(), set()
    for at, source, operation, outcome in rows:
        if outcome == "pending":
            continue
        sources[source or "unknown"] += 1
        outcomes[outcome or "unknown"] += 1
        operations[operation or "unknown"] += 1
        if source in {"home", "adaptive-home", "component", "standalone"}:
            dates.add(datetime.fromtimestamp(at, CENTRAL).date())
    result.update(
        coverage="recorded submissions only",
        activeDays=len(dates),
        submissions=sum(sources.values()),
        completed=sum(
            outcomes[k] for k in ("completed", "saved", "deleted", "verified")
        ),
        agentSubmissions=sources["agent"],
        sources=dict(sources),
        outcomes=dict(outcomes),
        operations=dict(operations),
    )
    return result


def usage(applications, days, now):
    root = Path.home() / ".local/state"
    reports = [
        summary(root / app.name, now - days * 86400)
        for app in applications
        if (app / "interfaces.json").is_file()
    ]
    return sorted(
        reports, key=lambda r: (-r["activeDays"], -r["submissions"], r["owner"])
    )
