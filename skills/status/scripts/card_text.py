#!/usr/bin/env python3
"""Print an item's card as the review page shows it, or the cards the owner liked and disliked.

The card is what the owner decides from: the title, the labels, the summary,
the question with its choices, what needs him, the reasoning and the figures.
Give this text, and nothing else, to a reader with no knowledge of the work
before you publish; a card that reader cannot act on is not ready.

  card_text.py --document status.json            the card of a report you have not published
  card_text.py --delivery-document delivery.json  the card of a delivery you have not published
  card_text.py --report ID | --delivery ID        the card of a published item
  card_text.py --rated [--value liked|disliked]   every card the owner rated, with his rating and reason, as JSON
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from delivery_store import Deliveries
from register_status import inbox_directory
from report_blocks import PLAN_SYMBOLS, document_plans
from status_store import StatusReports
from triage_metadata import delivery_ask, enrich_delivery, enrich_operation, report_ask

DOMAINS = {"income": "Income", "infra": "Infra", "research": "Research", "learning": "Learning", "life": "Life", "meta": "Meta"}
REVERSIBILITY = {"reversible": "Reversible", "costly": "Costly to reverse", "irreversible": "Irreversible"}
CONFIDENCE = {"high": "High confidence", "moderate": "Moderate confidence", "low": "Low confidence"}


def card(item, kind):
    """The words of one card, top to bottom, as plain text. `item` is a review-list record."""
    spine, asks = item.get("spine") or {}, item.get("ask")
    lines = [item["title"]]
    labels = [DOMAINS.get(item.get("domain")), f"~{item['total_minutes']} min" if item.get("total_minutes") else None,
              f"Due {item['deadline']}" if item.get("deadline") else None]
    if any(labels):
        lines.append(" · ".join(label for label in labels if label))
    summary = spine.get("what") or item.get("summary") or ""
    if summary:
        lines += ["", summary]
    if item.get("plan_summary"):
        lines.append(item["plan_summary"])
    if asks:
        if kind == "delivery":
            question, risk = (item.get("decision") or {}).get("question"), (item.get("reversibility"), item.get("confidence"))
            choices = ([(item["recommended_default"], True)] if item.get("recommended_default") else []) + [
                (option, False) for option in (item.get("decision") or {}).get("options") or []]
        else:
            decision = item.get("primary_decision") or {}
            question, risk = decision.get("question"), (decision.get("reversibility"), decision.get("confidence"))
            options = decision.get("options") or []
            choices = [(option["label"] + (f" — {option['summary']}" if option.get("summary") else ""), bool(option.get("recommended")))
                       for option in options]
            if decision.get("recommendation") and not any(recommended for _, recommended in choices):
                choices.insert(0, (decision["recommendation"], True))
        if question:
            lines += ["", "Question: " + question]
        words = [REVERSIBILITY.get(risk[0]), CONFIDENCE.get(risk[1])]
        if any(words):
            lines.append(" · ".join(word for word in words if word))
        if asks.get("needs"):
            lines += ["", "Needs you:"] + [f"- {action}" for action in asks["needs"]]
        if choices:
            lines += ["", "Choices:"] + [f"( ) {label}" + ("  [Recommended]" if recommended else "") for label, recommended in choices]
        more = len(asks.get("decisions") or []) - 1
        if kind == "operation" and more > 0:
            lines.append(f"({more} more decision{'s' if more > 1 else ''} in the full report)")
        solid = "Approve" if choices else "Done" if asks.get("needs") else None
        lines += ["", "Buttons: " + (f"{solid} (sent to the agent), " if solid else "") + "Reply (sent to the agent), Not now, Close"]
    else:
        lines += ["", "Buttons: Reply (sent to the agent), Like, Dislike, Save"]
    if spine.get("why"):
        lines += ["", "Why: " + spine["why"]]
    if spine.get("call") and not asks:
        lines.append("Call: " + spine["call"])
    stats = [entry for entry in item.get("stats") or [] if isinstance(entry, dict) and entry.get("label")]
    if stats:
        lines += ["", "Figures:"] + [f"- {entry['label']}: {entry.get('value')}" for entry in stats[:6]]
    changes = (item.get("surprisal_diff") or {}).get("changes") or []
    if changes:
        lines += ["", "Since last version:"] + [f"- {change['text']}" for change in changes]
    return "\n".join(lines)


def plan_text(document):
    """Render editable plan_diffs blocks so a fresh reader sees every row that renders with Include/Edit controls."""
    plans = list(document_plans(document or {}))
    if not plans:
        return ""
    lines = ["", "Editable change plan (each row has [x] Include / Edit on the page):"]
    for location, plan in plans:
        heading = plan.get("title") or location
        lines.append(f"  {heading}")
        if plan.get("summary"):
            lines.append(f"    {plan['summary']}")
        for row in plan.get("changes") or []:
            symbol = PLAN_SYMBOLS.get(row.get("action"), row.get("action", "?"))
            action = row.get("action", "")
            detail = ""
            if "current" in row and "proposed" in row:
                detail = f": {row['current']} -> {row['proposed']}"
            elif "proposed" in row:
                detail = f": {row['proposed']}"
            elif "current" in row:
                detail = f": {row['current']}"
            lines.append(f"    - [x] {symbol} ({action}) {row.get('target', '')}{detail}")
            if row.get("summary"):
                lines.append(f"      {row['summary']}")
    return "\n".join(lines)


def draft_report(document):
    """The review-list record a report document would have once published."""
    record = enrich_operation({"title": document["title"], "subject": document.get("subject"), "summary": document.get("summary"),
                               "state": (document.get("state") or {}).get("level"),
                               **{key: document[key] for key in ("domain", "work_type", "impact", "impact_note") if key in document}},
                              document=document)
    return {**record, "ask": report_ask(document)}


def draft_delivery(document, body=None):
    """The review-list record a delivery document would have once published."""
    return {**enrich_delivery(dict(document), body=body), "ask": delivery_ask(document)}


def rated(root, value=None):
    """Every item the owner rated, newest rating first: his rating and reason beside the card he rated."""
    reports, deliveries = StatusReports(root), Deliveries(root)
    operations = {operation["id"]: operation for operation in reports.operations()["operations"]}
    series = {delivery["series"]: delivery for delivery in deliveries.list()["deliveries"]}
    results = []
    for kind, key, rating in reports.marks.rated():
        item = (operations if kind == "operation" else series).get(key)
        if item is None or (value and rating["value"] != value):
            continue
        results.append({"kind": "report" if kind == "operation" else "delivery",
                        "id": item["latest"] if kind == "operation" else item["id"], "title": item["title"],
                        "origin": item.get("origin"), "rating": rating["value"], "reason": rating["note"], "rated_at": rating["at"],
                        "rated_latest_version": rating["version"] == (item["latest"] if kind == "operation" else item["version"]),
                        "interactive": bool(item.get("interactive")), "card": card(item, kind)})
    return sorted(results, key=lambda entry: entry["rated_at"], reverse=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--document", type=Path, help="Report document (status.json) not yet published")
    source.add_argument("--delivery-document", type=Path, help="Delivery document (delivery.json) not yet published")
    source.add_argument("--report", help="Report ID or operation ID of a published report")
    source.add_argument("--delivery", help="Delivery ID or series ID of a published delivery")
    source.add_argument("--rated", action="store_true", help="List every rated item with its card, as JSON")
    parser.add_argument("--value", choices=("liked", "disliked"), help="With --rated, only this rating")
    parser.add_argument("--body", type=Path, help="With --delivery-document, the Markdown document, for the reading time")
    parser.add_argument("--inbox", type=Path, default=inbox_directory())
    arguments = parser.parse_args()
    root = arguments.inbox.expanduser()
    try:
        if arguments.rated:
            print(json.dumps({"rated": rated(root, arguments.value)}, ensure_ascii=False, indent=2))
            return
        if arguments.document:
            from build_status import validate
            document = json.loads(arguments.document.read_text(encoding="utf-8"))
            validate(document)
            text = card(draft_report(document), "operation") + plan_text(document)
        elif arguments.delivery_document:
            from delivery_store import validate
            document = json.loads(arguments.delivery_document.read_text(encoding="utf-8"))
            validate(document)
            text = card(draft_delivery(document, arguments.body.read_text(encoding="utf-8") if arguments.body else None), "delivery") + plan_text(document)
        elif arguments.report:
            reports = StatusReports(root)
            op = reports._named_operation(arguments.report)
            doc = reports.document(op["latest"]) if op.get("latest") else {}
            text = card(op, "operation") + plan_text(doc)
        else:
            record = Deliveries(root).record(arguments.delivery)
            text = card(record, "delivery") + plan_text(record)
    except (ValueError, KeyError, OSError) as error:
        parser.error(str(error))
    print(text)


if __name__ == "__main__":
    main()
