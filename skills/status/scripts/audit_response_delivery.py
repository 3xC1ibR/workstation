#!/usr/bin/env python3
"""List the Approve and Reply responses on record and whether each one reached the agent's conversation.

The review page sends an Approve or Reply to the agent and records it with `notified_at`. This audit reads the
recorded responses as they are on disk and reports the ones without that receipt, grouped by the rule in force
when each was recorded:

    recorded_only          before 2026-12-09T05:09:55Z  the page recorded a response and sent nothing
    sent_after_recording   until  2026-12-11T01:35:56Z  the page recorded, then sent; a failed send left it unsent
    sent_before_recording  since  2026-12-11T01:35:56Z  recorded only once sent; an unsent one broke the rule

For each unsent response it also reports whether the review page recorded it (a usage event at that moment) and,
when Ribbon Field's database is readable, how many turns the agent's conversation has started since. It reads
only; nothing is sent and nothing is changed. Exit status 1 means a response recorded since 2026-12-11 on an
item's latest version has a conversation and no receipt.

    python3 -B audit_response_delivery.py --format markdown
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys

from delivery_store import Deliveries
from lifecycle_sync import default_coord_database
from register_status import inbox_directory
from status_store import StatusError, StatusReports

SENT_AFTER_RECORDING_SINCE = datetime(2026, 12, 9, 5, 9, 55, tzinfo=timezone.utc)       # commit 713a667
SENT_BEFORE_RECORDING_SINCE = datetime(2026, 12, 11, 1, 35, 56, tzinfo=timezone.utc)    # commit 300b9bb
SENT_TYPES = ("accepted", "waiting")
THREAD = "agentcoord://thread/"


def rule(at):
    if at >= SENT_BEFORE_RECORDING_SINCE:
        return "sent_before_recording"
    return "sent_after_recording" if at >= SENT_AFTER_RECORDING_SINCE else "recorded_only"


def read_json(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def page_responses(root):
    """(item, action, time) of every response the review page recorded."""
    events = []
    for path in sorted((root / "usage").glob("*.jsonl")) if (root / "usage").is_dir() else ():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
                if event.get("type") == "response":
                    events.append((event["item"], event["action"], datetime.fromisoformat(event["at"])))
            except (ValueError, KeyError, TypeError):
                continue
    return events


def turns_since(database, conversation, at):
    """Turns the conversation has started since a time; None when Ribbon Field's record cannot be read."""
    if not conversation or database is None or not Path(database).is_file():
        return None
    try:
        connection = sqlite3.connect(f"file:{Path(database)}?mode=ro", uri=True, timeout=2)
        try:
            return connection.execute("SELECT COUNT(*) FROM thread_turns WHERE thread_id = ? AND started_at > ?",
                                      (conversation, at.timestamp())).fetchone()[0]
        finally:
            connection.close()
    except sqlite3.Error:
        return None


def describe(kind, stores, group, version):
    """(title, agent, conversation, latest version) of the item a recorded response belongs to; blanks when unreadable."""
    deliveries, reports = stores
    try:
        if kind == "delivery":
            manifest, latest = deliveries.manifest(version), deliveries.versions(group)
            thread = manifest.get("thread") or ""
            conversation = thread[len(THREAD):] if thread.startswith(THREAD) else None
            return manifest["title"], manifest["origin"].get("agent"), conversation, latest[0]["id"] if latest else None
        manifest, operation = reports._manifest(version), reports.operation(group)
        newest = reports._manifest(operation["latest"])
        conversation = newest["origin"].get("thread_id") or manifest["origin"].get("thread_id")
        return manifest["title"], manifest["origin"].get("agent"), conversation, operation["latest"]
    except (StatusError, KeyError, OSError):
        return None, None, None, None


def audit(root, database=None):
    root = Path(root)
    stores = Deliveries(root), StatusReports(root)
    recorded_by_page = page_responses(root)
    action = {"accepted": "accept", "waiting": "hold"}
    responses = []
    sources = [("delivery", path, (read_json(path) or {}).get("response")) for path in sorted((root / "delivery-state").glob("*.json"))]
    sources += [("report", path, read_json(path)) for path in sorted((root / "operation-triage").glob("*.json"))]
    for kind, path, response in sources:
        if not isinstance(response, dict) or response.get("type") not in SENT_TYPES:
            continue
        try:
            at = datetime.fromisoformat(response["at"])
        except (KeyError, ValueError, TypeError):
            continue
        version = response.get("version") or path.stem          # a record from before versions names its only version
        title, agent, conversation, latest = describe(kind, stores, path.stem, version)
        sent = bool(response.get("notified_at"))
        by_page = any(item == version and name == action[response["type"]] and abs(moment - at) <= timedelta(seconds=5)
                      for item, name, moment in recorded_by_page)
        entry = {"kind": kind, "item": version, "title": title, "agent": agent,
                 "response": response["type"], "at": at.isoformat(), "rule": rule(at), "sent": sent,
                 "notified_at": response.get("notified_at"), "conversation": conversation,
                 "on_latest_version": latest == version, "recorded_by_review_page": by_page,
                 "conversation_turns_since": None if sent else turns_since(database, conversation, at)}
        entry["stranded"] = (not sent and entry["rule"] == "sent_before_recording" and bool(conversation)
                             and entry["on_latest_version"])
        responses.append(entry)
    responses.sort(key=lambda entry: entry["at"])
    counts = {}
    for kind in ("delivery", "report"):
        selected = [entry for entry in responses if entry["kind"] == kind]
        counts[kind] = {"recorded": len(selected), "unsent": sum(not entry["sent"] for entry in selected), "by_rule": {
            name: {"recorded": sum(entry["rule"] == name for entry in selected),
                   "unsent": sum(entry["rule"] == name and not entry["sent"] for entry in selected)}
            for name in ("recorded_only", "sent_after_recording", "sent_before_recording")}}
    return {"inbox": str(root), "sent_after_recording_since": SENT_AFTER_RECORDING_SINCE.isoformat(),
            "sent_before_recording_since": SENT_BEFORE_RECORDING_SINCE.isoformat(), "counts": counts,
            "stranded": [entry for entry in responses if entry["stranded"]], "responses": responses}


def markdown(result):
    lines = ["| Kind | Rule in force | Recorded | Unsent |", "| --- | --- | ---: | ---: |"]
    for kind, count in result["counts"].items():
        for name, numbers in count["by_rule"].items():
            lines.append(f"| {kind} | {name} | {numbers['recorded']} | {numbers['unsent']} |")
        lines.append(f"| {kind} | all | {count['recorded']} | {count['unsent']} |")
    lines += ["", "| Recorded (UTC) | Kind | Item | Title | By the page | Conversation | Turns since |", "| --- | --- | --- | --- | --- | --- | ---: |"]
    for entry in result["stranded"]:
        turns = "unknown" if entry["conversation_turns_since"] is None else entry["conversation_turns_since"]
        lines.append(f"| {entry['at'][:19]} | {entry['kind']} | `{entry['item'][:8]}` | {entry['title'] or ''} | "
                     f"{'yes' if entry['recorded_by_review_page'] else 'no'} | `{entry['conversation']}` | {turns} |")
    if not result["stranded"]:
        lines.append("| | | | No response recorded since 2026-12-11 is without its receipt. | | | |")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--inbox", type=Path, default=None)
    parser.add_argument("--coord-db", type=Path, default=None, help="Ribbon Field's database (default: this Mac's)")
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    arguments = parser.parse_args()
    result = audit((arguments.inbox or inbox_directory()).expanduser(), arguments.coord_db or default_coord_database())
    print(markdown(result) if arguments.format == "markdown" else json.dumps(result, indent=2))
    return 1 if result["stranded"] else 0


if __name__ == "__main__":
    sys.exit(main())
