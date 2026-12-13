"""The owner's marks and the agent's withdrawal or withholding of an item.

A mark is not a response. Liking, disliking or saving an item never changes
where the item stands on the review page and is never an instruction to the
agent. Ratings are evidence for report writers: liked items are examples to
follow and disliked items, with the owner's reason, are examples to avoid.

A withdrawal is the agent taking back the latest version of its own item, for
example when the work was superseded or the ask no longer applies. It lasts
until the agent publishes a newer version.

Marks and withdrawals are keyed by operation or delivery series. A hold
belongs to an individual publication or a Ribbon Field ask.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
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


def withhold_record(reason, until=None, *, now=None):
    if not isinstance(reason, str) or not reason.strip() or len(reason) > REASON_LIMIT:
        raise StatusError(f"Say why the item is withheld, in at most {REASON_LIMIT} characters.")
    now = now or datetime.now(timezone.utc)
    if until is not None:
        try:
            until = moment(until)
        except (ValueError, TypeError, AttributeError) as error:
            raise StatusError("Use a timezone-aware ISO 8601 release time.") from error
        if until <= now:
            raise StatusError("The release time must be in the future.")
    return {"reason": reason.strip(), "at": now.isoformat(), "until": until.isoformat() if until else None}


def add_withhold_arguments(parser):
    parser.add_argument("--withhold", metavar="REASON", help="Publish without putting this version in the active review queues.")
    parser.add_argument("--withhold-until", metavar="ISO-8601", help="Automatically release the version at this time.")


def publication_withhold(arguments):
    if arguments.withhold is not None:
        return withhold_record(arguments.withhold, arguments.withhold_until)
    if arguments.withhold_until is not None:
        raise StatusError("--withhold-until requires --withhold.")
    return None


def ask_version(ask):
    return ask.get("created_at") or str(ask["id"])


def hold_active(record, now):
    return bool(record and not record.get("state")
                and (not record.get("until") or moment(record["until"]) > now))


class Withholds:
    """A version's publication hold and any later hold, release or resolution."""

    def __init__(self, root):
        self.root = Path(root)

    def _path(self, kind, identifier):
        if kind == "ask":
            if type(identifier) is not int or not 0 < identifier < 10**18:
                raise StatusError("Choose a Ribbon Field ask number.")
            return self.root / "withheld" / kind / (str(identifier) + ".json")
        return _path(self.root, "withheld", kind, identifier)

    def record(self, kind, identifier, *, initial=None, version=None, return_at=None):
        version = version if version is not None else identifier
        stored = _read(self._path(kind, identifier))
        if stored and stored.get("version") == version:
            if stored.get("state") in ("released", "resolved"):
                return stored
            initial = stored
        try:
            if not isinstance(initial["reason"], str) or not initial["reason"].strip():
                return None
            moment(initial["at"])
            if initial.get("until") is not None:
                moment(initial["until"])
            # An earlier agent hold cannot postpone the date the owner chose.
            # Derive the effective expiry without changing either saved record.
            if return_at is not None:
                deadline = moment(return_at)
                if moment(initial["at"]) <= deadline and (
                        not initial.get("until") or moment(initial["until"]) > deadline):
                    initial = {**initial, "until": deadline.isoformat()}
            return {**initial, "version": version}
        except (ValueError, KeyError, TypeError, AttributeError):
            return None

    def current(self, kind, identifier, *, initial=None, version=None, now=None, return_at=None):
        record = self.record(kind, identifier, initial=initial, version=version, return_at=return_at)
        return record if hold_active(record, now or datetime.now(timezone.utc)) else None

    def withhold(self, kind, identifier, *, reason, until=None, version=None):
        record = {**withhold_record(reason, until), "version": version if version is not None else identifier}
        write_json(self._path(kind, identifier), record)
        return record

    def clear(self, kind, identifier, *, initial=None, version=None, resolved=False):
        record = self.record(kind, identifier, initial=initial, version=version)
        if record is None or record.get("state") == "resolved" or (not resolved and record.get("state") == "released"):
            return
        write_json(self._path(kind, identifier), {"version": record["version"],
                   "at": datetime.now(timezone.utc).isoformat(), "state": "resolved" if resolved else "released"})

    def settle_ask(self, identifier):
        record = _read(self._path("ask", identifier))
        if record and isinstance(record.get("version"), str):
            self.settle("ask", identifier, version=record["version"])

    def settle(self, kind, identifier, *, initial=None, version=None):
        try:
            self.clear(kind, identifier, initial=initial, version=version, resolved=True)
        except OSError:
            # The user's response is already recorded. Do not ask the browser to send it again.
            logging.exception("Could not clear the hold for %s %s after a response.", kind, identifier)
