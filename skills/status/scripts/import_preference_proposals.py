#!/usr/bin/env python3
"""Merge new proposals into a Status preference store while preserving earlier decisions."""
import argparse
import json
from pathlib import Path

from read_preferences import locked_store, preferences_path, read_store, save_store


def import_proposals(source, destination):
    if not source.is_file():
        raise ValueError("Choose an existing proposal fixture.")
    candidates = read_store(source)["preferences"]
    if any(row["status"] != "proposed" for row in candidates):
        raise ValueError("Only proposed instructions can be imported.")
    with locked_store(destination) as store:
        known = {row["id"] for row in store["preferences"]}
        additions = [row for row in candidates if row["id"] not in known]
        if additions:
            store["preferences"].extend(additions)
            store["revision"] += 1
            save_store(destination, store)
        return {"added": len(additions), "existing": len(candidates) - len(additions), "revision": store["revision"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--preferences", type=Path, default=preferences_path())
    args = parser.parse_args()
    try:
        print(json.dumps(import_proposals(args.fixture, args.preferences)))
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
