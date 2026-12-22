#!/usr/bin/env python3
"""Explicit, read-only lists of accepted goals and active commitments."""

import argparse
import json
import sys
from urllib.error import HTTPError, URLError

from read_context import AuthenticatedAPI, agent_token, http_error

LISTS = {"goals": "/api/goals?accepted=true", "commitments": "/api/commitments?status=active"}


def records(client, collection):
    path = LISTS[collection]
    rows = {}
    offset = 0
    while True:
        page = json.loads(client.request("GET", f"{path}&limit=100&offset={offset}"))
        if not isinstance(page, list):
            raise ValueError("Expected a list from Stoic.")
        for item in page:
            if not isinstance(item, dict) or not item.get("id") or not item.get("accepted_at"):
                raise ValueError("Stoic returned a record without acceptance.")
            if collection == "commitments" and item.get("status") != "active":
                raise ValueError("Stoic returned an inactive commitment.")
            if item["id"] in rows:
                raise ValueError("The list changed while reading. Request a fresh list.")
            rows[item["id"]] = item
        if len(page) < 100:
            return list(rows.values())
        offset += len(page)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("collection", choices=LISTS)
    args = parser.parse_args()
    items = records(AuthenticatedAPI(agent_token()), args.collection)
    print(json.dumps(items, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except HTTPError as error:
        sys.exit(http_error(error))
    except (OSError, URLError, ValueError) as error:
        sys.exit(f"Stoic planning read failed: {error}")
