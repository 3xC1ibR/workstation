"""The owner's marks on an item, and an agent's withdrawal of its own item.

A mark is not a response. Liking, disliking or saving an item never changes
where the item stands on the review page and is never an instruction to the
agent. Ratings are evidence for report writers: liked items are examples to
follow and disliked items, with the owner's reason, are examples to avoid.

A withdrawal is the agent taking back the latest version of its own item, for
example when the work was superseded or the ask no longer applies. It lasts
until the agent publishes a newer version.

Both are keyed by the item, not by one version: the operation identifier of a
report, or the series identifier of a delivery.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

from status_store import IDENTIFIER, StatusError, moment, read_text, write_json

KINDS = ("operation", "delivery")
RATINGS = ("liked", "disliked")
NOTE_LIMIT = 2000
REASON_LIMIT = 500


def _path(root, store, kind, key):
    if kind not in KINDS or not isinstance(key, str) or not IDENTIFIER.fullmatch(key):
        raise StatusError("A mark belongs to an operation or a delivery.")
    return Path(root) / store / kind / (key + ".json")


def _read(path):
    if not (path.exists() or path.is_symlink()):
        return None
    try:
        record = json.loads(read_text(path, 64 * 1024))
        return record if isinstance(record, dict) else None
    except (StatusError, ValueError):
        return None                                  # an unreadable mark is no mark; it never hides the item


class ItemMarks:
    def __init__(self, root):
        self.root = Path(root)

    def read(self, kind, key):
        """{"rating": {value, note, at, version} or None, "saved_at": time or None} for one item."""
        record = _read(_path(self.root, "marks", kind, key)) or {}
        rating, saved_at = record.get("rating"), record.get("saved_at")
        try:
            if rating is not None:
                if rating.get("value") not in RATINGS:
                    raise ValueError("Invalid rating")
                moment(rating["at"])
                rating = {"value": rating["value"], "note": rating.get("note") if isinstance(rating.get("note"), str) else None,
                          "at": rating["at"], "version": rating.get("version")}
        except (ValueError, KeyError, TypeError, AttributeError):
            rating = None
        try:
            if saved_at is not None:
                moment(saved_at)
        except (ValueError, TypeError, AttributeError):
            saved_at = None
        return {"rating": rating, "saved_at": saved_at}

    def rate(self, kind, key, value, *, version, note=None):
        """Record liked or disliked on the version he read, with an optional reason; None clears the rating."""
        if value is not None and value not in RATINGS:
            raise StatusError("A rating is liked or disliked.")
        if note is not None and (not isinstance(note, str) or len(note) > NOTE_LIMIT):
            raise StatusError(f"A reason is text of at most {NOTE_LIMIT} characters.")
        current = self.read(kind, key)
        current["rating"] = None if value is None else {
            "value": value, "note": (note.strip() or None) if note else None,
            "at": datetime.now(timezone.utc).isoformat(), "version": version}
        self._write(kind, key, current)
        return current

    def save(self, kind, key, saved):
        """Keep an item in Saved, or take it out."""
        if type(saved) is not bool:
            raise StatusError("Choose saved: true or false.")
        current = self.read(kind, key)
        current["saved_at"] = datetime.now(timezone.utc).isoformat() if saved else None
        self._write(kind, key, current)
        return current

    def _write(self, kind, key, record):
        path = _path(self.root, "marks", kind, key)
        if record["rating"] is None and record["saved_at"] is None:
            path.unlink(missing_ok=True)
        else:
            write_json(path, record)

    def rated(self):
        """Every rated item as (kind, key, rating), for writers that learn from them."""
        found = []
        for kind in KINDS:
            directory = self.root / "marks" / kind
            if not directory.is_dir():
                continue
            for entry in sorted(directory.glob("*.json")):
                if IDENTIFIER.fullmatch(entry.stem):
                    rating = self.read(kind, entry.stem)["rating"]
                    if rating:
                        found.append((kind, entry.stem, rating))
        return found


class Withdrawals:
    def __init__(self, root):
        self.root = Path(root)

    def read(self, kind, key, latest):
        """The withdrawal of this item's latest version, or None. A newer version ends an earlier withdrawal."""
        record = _read(_path(self.root, "withdrawn", kind, key))
        try:
            if not record or record.get("version") != latest:
                return None
            moment(record["at"])
            return {"at": record["at"], "reason": record.get("reason") if isinstance(record.get("reason"), str) else None,
                    "version": record["version"], "agent": record.get("agent"), "thread_id": record.get("thread_id")}
        except (ValueError, KeyError, TypeError, AttributeError):
            return None

    def withdraw(self, kind, key, *, version, reason, agent=None, thread_id=None):
        if not isinstance(reason, str) or not reason.strip() or len(reason) > REASON_LIMIT:
            raise StatusError(f"Say why the item is withdrawn, in at most {REASON_LIMIT} characters.")
        record = {"at": datetime.now(timezone.utc).isoformat(), "reason": reason.strip(), "version": version,
                  "agent": agent or None, "thread_id": thread_id or None}
        write_json(_path(self.root, "withdrawn", kind, key), record)
        return record

    def restore(self, kind, key):
        _path(self.root, "withdrawn", kind, key).unlink(missing_ok=True)
