#!/usr/bin/env python3
"""Hold a report version, delivery version, or Ribbon Field ask for later review."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from delivery_store import Deliveries, series_identity
from item_marks import Withholds, ask_version
from register_status import inbox_directory
from ribbon_field_asks import read_asks, reviewable_asks
from status_store import StatusError, StatusReports, operation_identity


def item_receipt(kind, item):
    identifier = item["latest"] if kind == "operation" else item["id"]
    result = {"kind": kind, "id": identifier, "title": item["title"], "withheld": item.get("withheld")}
    if kind in ("operation", "delivery"):
        result[kind] = item["id"] if kind == "operation" else item["series"]
    return result


def change_item(root, kind, name, *, reason=None, until=None, release=False):
    holds = Withholds(root)
    if kind == "ask":
        listing = read_asks()
        if not listing["available"]:
            raise StatusError(listing["reason"])
        item = next((ask for ask in reviewable_asks(listing) if ask["id"] == name), None)
        if item is None:
            raise StatusError("Choose an open or snoozed Ribbon Field ask.")
        version = ask_version(item)
        if release:
            holds.clear(kind, name, version=version)
        else:
            holds.withhold(kind, name, reason=reason, until=until, version=version)
        return item_receipt(kind, {**item, "withheld": holds.current(kind, name, version=version,
                                                                 return_at=item.get("snoozed_until"))})
    if kind == "operation":
        reports = StatusReports(root)
        try:
            item = reports._named_operation(name)
        except StatusError:
            item = reports.operation(operation_identity({"origin": {"operation": name}, "title": ""}))
        identifier = item["latest"]
        manifest = reports._manifest(identifier)
        reload = lambda: reports.operation(item["id"])
    else:
        deliveries = Deliveries(root)
        try:
            named = deliveries.record(name)
        except StatusError:
            named = deliveries.record(series_identity({"key": name}))
        item = deliveries.record(named["series"])
        identifier = item["id"]
        manifest = deliveries.manifest(identifier)
        reload = lambda: deliveries.record(item["series"])
    if release:
        holds.clear(kind, identifier, initial=manifest.get("initial_withhold"))
    else:
        if item["place"] not in {"needs_response", "unread_report", "ongoing", "not_now"}:
            raise StatusError("Choose work that is still open for review.")
        holds.withhold(kind, identifier, reason=reason, until=until)
    return item_receipt(kind, reload())


def list_items(root):
    holds = Withholds(root)
    listing = read_asks()
    entries = [item_receipt(kind, item) for kind, items in (
        ("operation", StatusReports(root).operations()["operations"]), ("delivery", Deliveries(root).list()["deliveries"]),
    ) for item in items if item["withheld"]]
    for ask in reviewable_asks(listing):
        held = holds.current("ask", ask["id"], version=ask_version(ask), return_at=ask.get("snoozed_until"))
        if held:
            entries.append(item_receipt("ask", {**ask, "withheld": held}))
    return {"withheld": entries, "asks_available": listing["available"], "asks_unavailable_reason": listing.get("reason")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--operation", help="Operation key, operation ID, or report ID")
    target.add_argument("--delivery", help="Delivery key, series ID, or delivery ID")
    target.add_argument("--ask", type=int, help="Open or snoozed Ribbon Field ask number")
    target.add_argument("--list", action="store_true", help="List currently withheld items as JSON")
    parser.add_argument("--reason", help="Short reason shown on the card")
    parser.add_argument("--until", metavar="ISO-8601", help="Automatically release at this time")
    parser.add_argument("--release", action="store_true", help="Return the item to its usual review queue")
    parser.add_argument("--inbox", type=Path, default=inbox_directory())
    args = parser.parse_args()
    if args.release or args.list:
        if args.reason is not None or args.until is not None or (args.release and args.list):
            parser.error("--list and --release are separate actions and accept neither --reason nor --until.")
    elif args.reason is None:
        parser.error("--reason is required when withholding an item.")
    try:
        root = args.inbox.expanduser()
        if args.list:
            result = list_items(root)
        else:
            kind, name = next((kind, getattr(args, kind)) for kind in ("operation", "delivery", "ask")
                              if getattr(args, kind) is not None)
            result = change_item(root, kind, name, reason=args.reason, until=args.until, release=args.release)
    except (ValueError, KeyError, OSError) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
