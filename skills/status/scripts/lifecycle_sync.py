#!/usr/bin/env python3
"""Synchronize Status inbox items with Ribbon Field thread lifecycles and expired windows.

Status records are immutable publications with separate user response files.
When the user clicks Discuss (or sends a revision request with Hold) and resolves
the underlying work inside Ribbon Field—leaving the conversation finished or
archived—this module reconciles the open Status item so resolved items do not
remain indefinitely in the Open review queue.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3

from delivery_store import Deliveries
from register_status import inbox_directory
from status_store import StatusReports, moment
from triage_metadata import parse_timestamp

THREAD_UUID = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.IGNORECASE)
SUPERSEDED_OR_PASSED_PREFIX = re.compile(
    r"^\s*\[(?:Superseded\b|Window passed\b|Graduated\b|Resolved\b|Archived\b)[^\]]*\]",
    re.IGNORECASE,
)


def default_coord_database() -> Path:
    configured = os.environ.get("AGENT_COORD_DB")
    if configured:
        return Path(configured).expanduser()
    return Path.home() / ".local/state/agent-coord/state.sqlite3"


def extract_thread_id(value) -> str | None:
    if not value or not isinstance(value, str):
        return None
    match = THREAD_UUID.search(value)
    return match.group(1).lower() if match else None


def read_thread_states(thread_ids, *, db_path: Path | None = None) -> dict[str, dict]:
    """Read lifecycle metadata for the given Ribbon Field session IDs without mutating the database."""
    normalized = sorted({tid.lower() for tid in (extract_thread_id(x) for x in thread_ids) if tid})
    if not normalized:
        return {}
    path = Path(db_path) if db_path is not None else default_coord_database()
    if not path.exists():
        return {}
    placeholders = ",".join("?" for _ in normalized)
    query = f"""
        SELECT
            s.session_id,
            s.ended_at,
            s.turn_active,
            wt.attention,
            wt.updated_at,
            tc.phase,
            tc.summary,
            tc.next_actor,
            tc.created_at AS checkpoint_at
        FROM sessions s
        LEFT JOIN work_threads wt ON wt.thread_id = s.session_id
        LEFT JOIN thread_checkpoints tc ON tc.id = (
            SELECT tc2.id
            FROM thread_checkpoints tc2
            WHERE tc2.thread_id = s.session_id
            ORDER BY tc2.created_at DESC, tc2.id DESC
            LIMIT 1
        )
        WHERE lower(s.session_id) IN ({placeholders})
    """
    states: dict[str, dict] = {}
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=1.0)
        try:
            for row in connection.execute(query, normalized):
                (
                    session_id,
                    ended_at,
                    turn_active,
                    attention,
                    updated_at,
                    phase,
                    summary,
                    next_actor,
                    checkpoint_at,
                ) = row
                ended_iso = datetime.fromtimestamp(ended_at, tz=timezone.utc).isoformat() if ended_at else None
                cp_iso = datetime.fromtimestamp(checkpoint_at, tz=timezone.utc).isoformat() if checkpoint_at else None
                lifecycle_state = (
                    "archived"
                    if attention == "archived"
                    else "finished"
                    if (phase == "finished" and next_actor != "user") or bool(ended_at)
                    else "active"
                )
                states[session_id.lower()] = {
                    "thread_id": session_id,
                    "state": lifecycle_state,
                    "attention": attention,
                    "ended_at": ended_iso,
                    "turn_active": bool(turn_active),
                    "checkpoint_phase": phase,
                    "checkpoint_summary": summary,
                    "next_actor": next_actor,
                    "checkpoint_at": cp_iso,
                }
        finally:
            connection.close()
    except sqlite3.Error:
        return {}
    return states


def attach_thread_lifecycle(operations: list[dict], deliveries: list[dict], *, db_path: Path | None = None) -> None:
    """Enrich operation and delivery dicts in-place with `thread_lifecycle` when available."""
    candidate_ids = []
    for dlv in deliveries:
        tid = extract_thread_id(dlv.get("thread")) or extract_thread_id((dlv.get("origin") or {}).get("thread_id"))
        if tid:
            candidate_ids.append(tid)
    for op in operations:
        tid = extract_thread_id((op.get("origin") or {}).get("thread_id"))
        if not tid and op.get("threads"):
            tid = extract_thread_id(op["threads"][-1])
        if tid:
            candidate_ids.append(tid)
    states = read_thread_states(candidate_ids, db_path=db_path)
    if not states:
        return
    for dlv in deliveries:
        tid = extract_thread_id(dlv.get("thread")) or extract_thread_id((dlv.get("origin") or {}).get("thread_id"))
        dlv["thread_lifecycle"] = states.get(tid) if tid else None
    for op in operations:
        tid = extract_thread_id((op.get("origin") or {}).get("thread_id"))
        if not tid and op.get("threads"):
            tid = extract_thread_id(op["threads"][-1])
        op["thread_lifecycle"] = states.get(tid) if tid else None


def _thread_settled_after(lifecycle: dict | None, reference_iso: str | None) -> tuple[bool, str]:
    """Return (settled, note) when a thread finished or archived after reference_iso without waiting on the user."""
    if not lifecycle or lifecycle.get("next_actor") == "user":
        return False, ""
    if lifecycle.get("turn_active"):
        return False, ""
    ref_dt = parse_timestamp(reference_iso) if reference_iso else None
    cp_iso = lifecycle.get("checkpoint_at")
    ended_iso = lifecycle.get("ended_at")
    settled_phase = lifecycle.get("checkpoint_phase") == "finished" or lifecycle.get("attention") == "archived"
    if not settled_phase:
        return False, ""
    event_dt = None
    for candidate in (cp_iso, ended_iso):
        if candidate:
            try:
                parsed = parse_timestamp(candidate)
                if event_dt is None or parsed > event_dt:
                    event_dt = parsed
            except ValueError:
                continue
    if ref_dt and event_dt and event_dt < ref_dt:
        return False, ""
    summary = (lifecycle.get("checkpoint_summary") or "").strip()
    note = f"Resolved in Ribbon Field: {summary[:240]}" if summary else "Resolved and archived in Ribbon Field."
    return True, note


def reconcile_inbox(root: Path, *, db_path: Path | None = None, now: datetime | None = None, apply: bool = False,
                    listing: tuple | None = None) -> dict:
    """Identify (and when apply=True, record `absorb` on) open items already resolved in Ribbon Field or past their window.

    `listing` is (reports store, deliveries store, operations, deliveries) already read, with thread lifecycles
    attached, so the review page reconciles the listing it is about to show instead of reading the inbox twice.
    """
    current_time = now or datetime.now(timezone.utc)
    if listing is not None:
        reports, deliveries, op_list, dlv_list = listing
    else:
        deliveries = Deliveries(root)
        reports = StatusReports(root)
        dlv_list = deliveries.list()["deliveries"]
        op_list = reports.operations()["operations"]
        attach_thread_lifecycle(op_list, dlv_list, db_path=db_path)

    actions = []

    for dlv in dlv_list:
        response = dlv.get("response")
        # Case 1: Open delivery that was discussed in Ribbon Field ON THIS VERSION (discussed_at >= received_at),
        # or held for agent, and the thread subsequently finished/archived without publishing a newer version.
        if response is None and dlv.get("discussed_at"):
            try:
                discussed_on_current = parse_timestamp(dlv["discussed_at"]) >= parse_timestamp(dlv["received_at"])
            except ValueError:
                discussed_on_current = False
            if discussed_on_current:
                settled, note = _thread_settled_after(dlv.get("thread_lifecycle"), dlv.get("discussed_at"))
                if settled:
                    actions.append({"kind": "delivery", "id": dlv["id"], "title": dlv["title"], "reason": "discussed_and_finished", "note": note})
                    if apply:
                        deliveries.respond(dlv["id"], "absorb", note=note, reason="handled")
                    continue
        elif response and response.get("type") == "waiting":
            settled, note = _thread_settled_after(dlv.get("thread_lifecycle"), response.get("at"))
            if settled:
                actions.append({"kind": "delivery", "id": dlv["id"], "title": dlv["title"], "reason": "waiting_and_finished", "note": note})
                if apply:
                    deliveries.respond(dlv["id"], "absorb", note=note, reason="handled")
                continue

        # Case 2: Open delivery explicitly marked superseded/graduated/window-passed, or a past calendar event deadline (>24h overdue in life domain).
        if response is None:
            if SUPERSEDED_OR_PASSED_PREFIX.search(dlv.get("title") or ""):
                note = "Automatically marked done: superseded or event window passed."
                actions.append({"kind": "delivery", "id": dlv["id"], "title": dlv["title"], "reason": "superseded_or_window_passed", "note": note})
                if apply:
                    deliveries.respond(dlv["id"], "absorb", note=note, reason="obsolete")
                continue
            if dlv.get("deadline") and dlv.get("domain") == "life":
                try:
                    due = parse_timestamp(dlv["deadline"])
                    if (current_time - due).total_seconds() > 24 * 3600:
                        note = f"Automatically marked done: calendar window passed ({dlv['deadline'][:10]})."
                        actions.append({"kind": "delivery", "id": dlv["id"], "title": dlv["title"], "reason": "calendar_window_passed", "note": note})
                        if apply:
                            deliveries.respond(dlv["id"], "absorb", note=note, reason="obsolete")
                        continue
                except ValueError:
                    pass

    for op in op_list:
        triage = op.get("triage")
        if triage and triage.get("type") == "waiting":
            settled, note = _thread_settled_after(op.get("thread_lifecycle"), triage.get("at"))
            if settled:
                actions.append({"kind": "operation", "id": op["latest"], "title": op["title"], "reason": "waiting_and_finished", "note": note})
                if apply:
                    reports.triage(op["latest"], "absorb", note=note, reason="handled")
                continue
        if triage is None and SUPERSEDED_OR_PASSED_PREFIX.search(op.get("title") or ""):
            note = "Automatically marked done: superseded or event window passed."
            actions.append({"kind": "operation", "id": op["latest"], "title": op["title"], "reason": "superseded_or_window_passed", "note": note})
            if apply:
                reports.triage(op["latest"], "absorb", note=note, reason="obsolete")

    return {"applied": apply, "count": len(actions), "actions": actions}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inbox", type=Path, default=inbox_directory())
    parser.add_argument("--coord-db", type=Path, default=None)
    parser.add_argument("--apply", action="store_true", help="Record absorb responses for reconciled items")
    args = parser.parse_args()
    result = reconcile_inbox(args.inbox.expanduser().resolve(), db_path=args.coord_db, apply=args.apply)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
