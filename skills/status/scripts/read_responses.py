#!/usr/bin/env python3
"""Read the user's saved responses as JSON without starting the service or marking them read.

By default the output covers answers to report response fields. With --deliveries
it covers the user's responses to proactive deliveries instead. Both include
what an item's interactive document saved (document_state), which is the
document's own data and never an approval.

Each item also carries the user's edits to its change plans (`plan_edits`):
every row of the version's plans with whether he kept it (`included`), his
changed target or proposed state with the agent's `original`, his notes, and
the changes he added (`author: "user"`). It is null when he edited nothing.
Edits are his instructions about the plan; like document state, saving them is
not an approval.

Each item also carries where it stands on the review page (`place`), the
owner's rating and its reason (`rating`), whether he saved it (`saved_at`),
and a withdrawal of the latest version (`withdrawn`). A response records the
reason he closed an item (`reason`) and when the page delivered an approval,
a reply or a reported action to your conversation (`notified_at`).
"""
import argparse
import json
import sqlite3
from pathlib import Path

from build_status import timestamp
from delivery_store import Deliveries
from document_state import DocumentStates
from plan_edits import PlanEdits, item_plans
from reading_store import EMPTY as EMPTY_READING, ReadingStore
from register_status import inbox_directory
from status_store import StatusReports


def read_deliveries(parser, args):
    """Print each selected delivery with the user's current response and the times of every response."""
    deliveries = Deliveries(args.inbox.expanduser() if args.inbox else inbox_directory())
    plan_edits = PlanEdits(deliveries.root)
    try:
        reading = ReadingStore(deliveries.root).summaries()
        since = timestamp(args.since) if args.since else None
        listing = {"deliveries": [deliveries.record(args.delivery)], "unreadable": 0} if args.delivery else deliveries.list()
        results = []
        for delivery in listing["deliveries"]:
            if any(value is not None and delivery["origin"].get(key) != value for key, value in (
                    ("workspace", args.workspace), ("agent", args.agent), ("provider", args.provider), ("thread_id", args.thread_id))):
                continue
            saved = (delivery["document_state"] or {}).get("saved_at")
            marked = [value for value in ((delivery["rating"] or {}).get("at"), delivery["saved_at"]) if value]
            edited = plan_edits.summary(delivery["id"], item_plans("delivery", delivery)) if plan_edits.exists(delivery["id"]) else None
            attention = reading.get(("delivery", delivery["id"]), EMPTY_READING)
            if attention["last_viewed_at"]:
                marked.append(attention["last_viewed_at"])
            changed = max([timestamp(event["at"]) for event in delivery["history"]] + [timestamp(value) for value in marked]
                          + ([timestamp(saved)] if saved else []) + ([timestamp(edited["saved_at"])] if edited and edited.get("saved_at") else []),
                          default=None)
            if since and (changed is None or changed <= since):
                continue
            results.append({**{key: delivery.get(key) for key in (
                "id", "title", "origin", "received_at", "status", "read_at", "response", "discussed_at", "history",
                "recommended_default", "decision", "key", "series", "version", "version_count", "interactive",
                "document_state", "work_type", "domain", "impact", "deadline", "total_minutes",
                "place", "asks", "rating", "saved_at", "withdrawn")}, "plan_edits": edited, "reading": attention})
    except (ValueError, OSError, sqlite3.Error) as error:
        parser.error(str(error))
    print(json.dumps({"deliveries": results, "unreadable": listing["unreadable"]}, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inbox", type=Path, help="Shared inbox directory (defaults to AGENT_STATUS_INBOX or the local inbox)")
    parser.add_argument("--report", help="Exact report ID printed by build_status.py")
    parser.add_argument("--workspace", help="Exact origin workspace")
    parser.add_argument("--agent", help="Exact stable agent name")
    parser.add_argument("--provider", help="Exact producing provider")
    parser.add_argument("--thread-id", help="Exact originating conversation ID")
    parser.add_argument("--since", help="Only answers saved after this timezone-aware ISO timestamp")
    parser.add_argument("--deliveries", action="store_true", help="Read responses to proactive deliveries instead of report fields")
    parser.add_argument("--delivery", help="Exact delivery ID printed by publish_delivery.py, or the series ID of a living delivery; "
                        "implies --deliveries")
    parser.add_argument("--ask", help="Read foreground reading measurements for an exact Ribbon Field ask number")
    args = parser.parse_args()
    if args.ask:
        root = args.inbox.expanduser().resolve() if args.inbox else inbox_directory()
        try:
            result = ReadingStore(root).summary("ask", args.ask)
        except (ValueError, OSError, sqlite3.Error) as error:
            parser.error(str(error))
        print(json.dumps({"id": args.ask, "reading": result}, indent=2))
        return
    if not any((args.report, args.workspace, args.agent, args.thread_id, args.delivery)):
        parser.error("Select --report, --delivery, --workspace, --agent, or --thread-id to scope the responses.")
    if args.deliveries or args.delivery:
        if args.report:
            parser.error("--report selects a status report; use --delivery for a proactive delivery.")
        return read_deliveries(parser, args)
    reports = StatusReports(args.inbox)
    states = DocumentStates(reports.root)
    plan_edits = PlanEdits(reports.root)
    try:
        reading = ReadingStore(reports.root).summaries()
        since = timestamp(args.since) if args.since else None
        listing = {"reports": [reports._manifest(args.report)], "unreadable": 0} if args.report else reports.list()
        operations_by_id = {op["id"]: op for op in reports.operations()["operations"]}
        results = []
        for report in listing["reports"]:
            if any(value is not None and report["origin"].get(key) != value for key, value in (
                    ("workspace", args.workspace), ("agent", args.agent), ("provider", args.provider), ("thread_id", args.thread_id))):
                continue
            # What the operation's interactive document saved belongs to every version of the operation.
            state = states.summary(report["operation_id"]) if report["interactive"] else None
            op = operations_by_id.get(report["operation_id"])
            latest = bool(op and op["latest"] == report["id"])
            triage = op["triage"] if latest else None
            # His marks and the item's place belong to the operation; a listing names them once, on its latest version.
            standing = {key: op[key] if latest else None for key in ("place", "rating", "saved_at", "withdrawn")}
            marked = bool(standing["rating"] or standing["saved_at"])
            edited = (plan_edits.summary(report["id"], item_plans("report", reports._raw_document(report["id"]) or {}))
                      if plan_edits.exists(report["id"]) else None)
            attention = reading.get(("report", report["id"]), EMPTY_READING)
            if (not attention["view_count"] and not args.report and not report.get("response_field_count") and not (state and state["version"] == report["id"])
                    and not triage and not marked and not edited):
                continue                            # a listing names saved state, triage or marks once, on the version that holds them
            response = reports.responses(report["id"])
            changed = [value for value in (attention["last_viewed_at"], response["updated_at"], state and state["saved_at"], triage and triage["at"],
                                           (standing["rating"] or {}).get("at"), standing["saved_at"],
                                           edited and edited.get("saved_at")) if value]
            if since and not any(timestamp(value) > since for value in changed):
                continue
            results.append({**response, "operation": report["operation_id"], "interactive": report["interactive"],
                            "document_state": state, "triage": triage, **standing, "plan_edits": edited, "reading": attention})
    except (ValueError, OSError, sqlite3.Error) as error:
        parser.error(str(error))
    print(json.dumps({"responses": results, "unreadable": listing["unreadable"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
