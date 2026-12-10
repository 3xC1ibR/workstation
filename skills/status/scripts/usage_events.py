"""Content-free usage measurement for the review page.

Events record when a page or item was opened and when a response was given.
They hold identifiers, view names and times only: no titles, summaries, notes
or answers. The metrics answer whether the page is used and whether proactive
work is read and acted on.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import statistics

from status_store import IDENTIFIER, StatusError, moment

EVENT_TYPES = {"page_open", "item_open", "response", "ask_resolution", "item_message", "mark", "plan_edit"}
VIEWS = {"review", "operation", "delivery"}
KINDS = {"operation", "delivery", "ask"}
ASK_IDENTIFIER = re.compile(r"[1-9][0-9]{0,17}\Z")         # Ribbon Field's own ask number; nothing about its content
IGNORED_AFTER = timedelta(hours=24)
INTERACTIVE_OPEN = "interactive_document"                 # action of an item_open event: the item's interactive document was shown


class UsageEvents:
    def __init__(self, root):
        self.root = Path(root) / "usage"

    def record(self, kind, *, view=None, item_kind=None, item=None, action=None, narrow=None, remote=None, moment_=None):
        """Append one event. Invalid events are rejected rather than stored."""
        if kind not in EVENT_TYPES or (view is not None and view not in VIEWS):
            raise StatusError("Unsupported usage event.")
        pattern = ASK_IDENTIFIER if item_kind == "ask" else IDENTIFIER
        if (item_kind is None) != (item is None) or (item_kind is not None and (item_kind not in KINDS or not pattern.fullmatch(str(item)))):
            raise StatusError("A usage event item requires a kind and an identifier.")
        if (kind == "ask_resolution") != (item_kind == "ask") or (kind == "ask_resolution" and not action):
            raise StatusError("An ask resolution names the ask and the resolution.")
        if action is not None and (not isinstance(action, str) or not action.isidentifier() or len(action) > 32):
            raise StatusError("Unsupported usage event action.")
        now = moment_ or datetime.now(timezone.utc)
        event = {"at": now.isoformat(), "type": kind, "view": view, "item_kind": item_kind, "item": item,
                 "action": action, "narrow": narrow if type(narrow) is bool else None,
                 "remote": remote if type(remote) is bool else None}
        self.root.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self.root / (now.strftime("%Y-%m") + ".jsonl"), os.O_CREAT | os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "a", encoding="utf-8") as log:
            fcntl.flock(log, fcntl.LOCK_EX)
            log.write(json.dumps(event, separators=(",", ":")) + "\n")
        return event

    def read(self, since=None, until=None):
        events = []
        if self.root.exists():
            for path in sorted(self.root.glob("[0-9][0-9][0-9][0-9]-[0-9][0-9].jsonl")):
                for line in path.read_text(encoding="utf-8").splitlines():
                    try:
                        event = json.loads(line)
                        at = moment(event["at"])
                    except (ValueError, KeyError, TypeError):
                        continue                    # a torn final line never invalidates the log
                    if (since is None or at >= since) and (until is None or at < until):
                        events.append(event)
        return events


def median(values):
    return round(statistics.median(values), 1) if values else None


DECISIVE = {"accept", "answer", "hold", "absorb", "dismiss", "snooze"}     # responses that settle or defer what an item asks


def response_measures(operations, delivered, events, earlier, *, since, until):
    """Whether the card was enough, what came back, and what still waits.

    `events` fall inside the period and `earlier` before it. Opening an item's
    own page, or its full report beside the card, is an item_open event of view
    "operation" or "delivery" naming the version; a response names the version
    it was given on.
    """
    version_item = {version["id"]: ("operation", operation["id"]) for operation in operations for version in operation["versions"]}
    version_item.update({version["id"]: ("delivery", delivery["series"]) for delivery in delivered for version in delivery["versions"]})
    titles = {("operation", operation["id"]): operation["title"] for operation in operations}
    titles.update({("delivery", delivery["series"]): delivery["title"] for delivery in delivered})
    opened, by_action, alone, total = {}, {}, 0, 0
    answered_versions, last_answer = {}, {}
    for event in sorted(earlier + events, key=lambda entry: entry["at"]):
        item, inside = event.get("item"), moment(event["at"]) >= since
        if event["type"] == "item_open" and event.get("view") in {"operation", "delivery"} and not event.get("action"):
            opened.setdefault(item, event["at"])
        elif event["type"] == "response" and event.get("action") in DECISIVE:
            key = version_item.get(item)
            if key:
                answered_versions.setdefault(key, set()).add(item)
                last_answer[key] = event["at"]
            if inside:
                total += 1
                from_card = item not in opened
                alone += from_card
                counts = by_action.setdefault(event["action"], {"responses": 0, "from_card_alone": 0})
                counts["responses"] += 1
                counts["from_card_alone"] += from_card
    repeated = sorted((key for key, versions in answered_versions.items() if len(versions) > 1 and moment(last_answer[key]) >= since),
                      key=lambda key: last_answer[key], reverse=True)
    waiting = []
    for kind, items in (("operation", operations), ("delivery", delivered)):
        for item in items:
            if item.get("place") == "needs_response" and item.get("asked_since"):
                waiting.append((round((until - moment(item["asked_since"])).total_seconds() / 86400, 1), kind, item))
    waiting.sort(key=lambda entry: -entry[0])
    ratings = [item["rating"] for item in [*operations, *delivered] if item.get("rating")]
    in_period = [rating for rating in ratings if since <= moment(rating["at"]) < until]
    count = lambda entries, value: sum(1 for rating in entries if rating["value"] == value)
    return {
        "decisions_from_the_card": {"responses": total, "from_card_alone": alone, "share": round(alone / total, 3) if total else None,
                                    "by_action": dict(sorted(by_action.items()))},
        "answered_on_more_than_one_version": {"items": len(repeated), "titles": [titles.get(key) for key in repeated[:10]]},
        "waiting_for_a_response": {
            "items": len(waiting), "median_days": median([days for days, _, _ in waiting]),
            "oldest": ({"days": waiting[0][0], "kind": waiting[0][1], "title": waiting[0][2]["title"],
                        "id": waiting[0][2]["latest"] if waiting[0][1] == "operation" else waiting[0][2]["id"]} if waiting else None)},
        "ratings": {"liked": count(ratings, "liked"), "disliked": count(ratings, "disliked"),
                    "liked_in_period": count(in_period, "liked"), "disliked_in_period": count(in_period, "disliked"),
                    "with_a_reason": sum(1 for rating in ratings if rating.get("note"))},
    }


def summarize(reports, deliveries, events, *, since, until, zone, earlier=()):
    """Usage of the review page for deliveries and events inside [since, until). `earlier` holds the events before it."""
    opens_per_day, operation_opens = {}, {}
    page_opens = [event for event in events if event["type"] == "page_open"]
    for event in page_opens:
        day = moment(event["at"]).astimezone(zone).date().isoformat()
        opens_per_day[day] = opens_per_day.get(day, 0) + 1
    operations = {operation["id"]: operation for operation in reports.operations()["operations"]}
    version_operation = {version["id"]: operation["id"] for operation in operations.values() for version in operation["versions"]}
    for event in events:
        if event["type"] == "item_open" and event.get("item_kind") == "operation" and not event.get("action"):
            operation = version_operation.get(event["item"], event["item"])
            operation_opens[operation] = operation_opens.get(operation, 0) + 1
    # A delivery with several versions is one series, counted once from the time its first version arrived.
    every_delivery = deliveries.list()["deliveries"]
    delivered = [delivery for delivery in every_delivery if since <= moment(delivery["first_received_at"]) < until]
    first_open, to_response, outcome = [], [], {"accepted": 0, "dismissed": 0, "discussed_only": 0, "ignored": 0, "pending": 0}
    for delivery in delivered:
        received = moment(delivery["first_received_at"])
        if delivery["read_at"]:
            first_open.append((moment(delivery["read_at"]) - received).total_seconds() / 60)
        responded = [moment(event["at"]) for event in delivery["history"] if event["action"] in {"accept", "answer", "absorb", "later", "snooze", "dismiss", "discuss", "hold"}]
        if responded:
            to_response.append((min(responded) - received).total_seconds() / 60)
        if delivery["response"]:
            response_type = delivery["response"]["type"]
            outcome[response_type] = outcome.get(response_type, 0) + 1
        elif delivery["discussed_at"]:
            outcome["discussed_only"] += 1
        else:
            outcome["ignored" if until - received >= IGNORED_AFTER else "pending"] += 1
    total = len(delivered)
    interactive_opens = [event for event in events if event["type"] == "item_open" and event.get("action") == INTERACTIVE_OPEN]
    resolutions = [event for event in events if event["type"] == "ask_resolution"]
    by_resolution = {}
    for event in resolutions:
        by_resolution[event["action"]] = by_resolution.get(event["action"], 0) + 1
    share = lambda count: round(count / total, 3) if total else None
    days = max(1, (until - since).days)
    return {
        "period": {"since": since.isoformat(), "until": until.isoformat(), "timezone": str(zone)},
        "page_opens": {"total": len(page_opens), "per_day": dict(sorted(opens_per_day.items())),
                       "mean_per_day": round(len(page_opens) / days, 2),
                       "narrow_viewport": sum(1 for event in page_opens if event.get("narrow")),
                       "over_tailnet": sum(1 for event in page_opens if event.get("remote")),
                       "by_view": {view: sum(1 for event in page_opens if event.get("view") == view) for view in sorted(VIEWS)}},
        "proactive_deliveries": {
            "delivered": total, "opened": len(first_open),
            "median_minutes_to_first_open": median(first_open), "median_minutes_to_response": median(to_response),
            "counts": outcome, "share_acted_on": share(outcome["accepted"] + outcome.get("answered", 0) + outcome["discussed_only"]),
            "share_accepted": share(outcome["accepted"]), "share_dismissed": share(outcome["dismissed"]),
            "share_ignored": share(outcome["ignored"]), "share_pending": share(outcome["pending"])},
        "asks_resolved_on_page": {
            "total": len(resolutions), "by_resolution": by_resolution,
            "narrow_viewport": sum(1 for event in resolutions if event.get("narrow"))},
        "interactive_document_opens": {
            "total": len(interactive_opens),
            "by_kind": {kind: sum(1 for event in interactive_opens if event.get("item_kind") == kind) for kind in ("delivery", "operation")}},
        "responses": response_measures(list(operations.values()), every_delivery, events, list(earlier), since=since, until=until),
        "operation_report_opens": sorted(
            ({"operation": identifier, "title": operations[identifier]["title"] if identifier in operations else None,
              "workspace": operations[identifier]["origin"].get("workspace") if identifier in operations else None,
              "opens": count} for identifier, count in operation_opens.items()), key=lambda row: -row["opens"]),
        "definitions": {
            "acted_on": "accepted, or discussed in the linked thread without another response",
            "ignored": "no acceptance, dismissal or discussion 24 hours or more after delivery, measured at the period end",
            "pending": "no response yet and delivered less than 24 hours before the period end",
            "response": "the first acceptance, dismissal or discussion; opening alone is counted under first open",
            "delivered": "delivery series whose first version arrived in the period; later versions of a series are not counted again",
            "interactive_document_opens": "times an item's interactive document was shown on its page",
            "decisions_from_the_card": "approvals, replies, closes and deferrals in the period given without first opening the "
                                       "item's own page or its full report; a low share means cards lack what a decision needs",
            "answered_on_more_than_one_version": "items he responded to on two or more versions, most recently in the period; "
                                                 "each is an item that came back after he had dealt with it",
            "waiting_for_a_response": "items that ask something and have no standing response, aged from the first version "
                                      "that asked the same thing",
            "ratings": "his likes and dislikes; card_text.py --rated lists each with its card and reason, for writers and "
                       "for scoring a reader's agreement with him",
            "asks_resolved_on_page": "asks resolved or snoozed from this page through Ribbon Field; compare with "
                                     "'agent-coord ask --metrics', which counts every resolution wherever it was made"},
    }
