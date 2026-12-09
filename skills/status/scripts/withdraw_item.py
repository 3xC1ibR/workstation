#!/usr/bin/env python3
"""Withdraw the latest version of your own report or delivery from the review page, or restore it.

Withdraw an item when the work was superseded, when another agent finished it,
or when what it asks no longer applies. The item leaves the open lists and
shows as withdrawn with your reason. It returns by itself when you publish a
newer version. Nothing the owner recorded is changed.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from delivery_store import Deliveries, series_identity
from register_status import inbox_directory
from status_store import StatusReports, operation_identity


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--operation", help="Stable operation key the reports were published with")
    target.add_argument("--report", help="Report ID printed by build_status.py, or the operation ID")
    target.add_argument("--delivery", help="Delivery ID printed by publish_delivery.py, or its series ID")
    target.add_argument("--delivery-key", help="Stable key the delivery was published with")
    parser.add_argument("--reason", help="One sentence the owner reads: why this no longer needs him")
    parser.add_argument("--restore", action="store_true", help="Take back a withdrawal instead")
    parser.add_argument("--agent", help="Stable name of the withdrawing agent")
    parser.add_argument("--thread-id", default=os.environ.get("AGENT_COORD_SESSION_ID") or os.environ.get("CODEX_THREAD_ID"))
    parser.add_argument("--inbox", type=Path, default=inbox_directory())
    arguments = parser.parse_args()
    if not arguments.restore and not arguments.reason:
        parser.error("--reason is required: say in one sentence why this no longer needs the owner.")
    root = arguments.inbox.expanduser()
    try:
        if arguments.delivery or arguments.delivery_key:
            store = Deliveries(root)
            identifier = arguments.delivery or series_identity({"key": arguments.delivery_key})
            if arguments.restore:
                record = store.record(identifier)
                store.withdrawals.restore("delivery", record["series"])
                record = store.record(identifier)
            else:
                record = store.withdraw(identifier, arguments.reason, agent=arguments.agent, thread_id=arguments.thread_id)
            result = {"delivery": record["id"], "series": record["series"]}
        else:
            store = StatusReports(root)
            identifier = arguments.report or operation_identity({"origin": {"operation": arguments.operation}, "title": ""})
            if arguments.restore:
                record = store.withdraw_restore(identifier)
            else:
                record = store.withdraw(identifier, arguments.reason, agent=arguments.agent, thread_id=arguments.thread_id)
            result = {"operation": record["id"], "report": record["latest"]}
    except (ValueError, KeyError, OSError) as error:
        parser.error(str(error))
    print(json.dumps({**result, "title": record["title"], "place": record["place"], "withdrawn": record["withdrawn"]},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
