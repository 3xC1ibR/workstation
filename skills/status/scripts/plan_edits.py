"""The user's edits to the change plans of one report or delivery version, readable by agents without the service.

A change plan is the agent's proposal. On the page the user can skip a row, change
its target or proposed state, write a note on it, and add a change of his own. The
edits are kept beside the inbox, one record per version, because the rows they refer
to belong to that version. Saving is optimistic: a save names the revision it was
based on and is refused when another page saved since. A record never changes the
version itself, and saving edits is not an approval.
"""
from __future__ import annotations

from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re

from report_blocks import PLAN_SYMBOLS, document_plans, plan_blocks
from status_store import IDENTIFIER, ResponseConflict, StatusError, moment, read_text, write_json

TARGET_LIMIT = 200
TEXT_LIMIT = 1000
ADDED_LIMIT = 20
RECORD_LIMIT = 256 * 1024
ADDED_IDENTIFIER = re.compile(r"[a-z0-9]{1,16}\Z")
ROW_FIELDS = {"included", "target", "proposed", "note"}
ADDED_FIELDS = {"id", "target", "proposed", "note"}
EMPTY = {"revision": 0, "saved_at": None, "version": None, "plans": {}}


def item_plans(kind, record):
    """{location: plan} for a report document or a delivery manifest, in page order."""
    blocks = document_plans(record) if kind == "report" else plan_blocks(record)
    return {location: plan for location, plan in blocks if isinstance(plan, dict) and isinstance(plan.get("changes"), list)}


def _text(value, where, limit, *, required=False):
    if not isinstance(value, str):
        raise StatusError(f"{where} must be text.")
    value = value.strip()
    if required and not value:
        raise StatusError(f"{where} cannot be empty.")
    if len(value) > limit:
        raise StatusError(f"{where} is limited to {limit} characters.")
    return value


def normalize(plans, edits):
    """Validate edits against the version's plans; keep only what differs from the agent's rows."""
    if not isinstance(edits, dict):
        raise StatusError("Plan edits must be an object keyed by plan.")
    result = {}
    for location, edit in edits.items():
        if location not in plans:
            raise StatusError("A plan edit names a plan this version does not have.")
        if not isinstance(edit, dict) or edit.keys() - {"rows", "added"}:
            raise StatusError("A plan edit holds rows and added changes only.")
        changes, rows, added = plans[location]["changes"], {}, []
        raw_rows = edit.get("rows", {})
        if not isinstance(raw_rows, dict):
            raise StatusError("Row edits must be an object keyed by row number.")
        for key, row in raw_rows.items():
            if not (isinstance(key, str) and key.isdigit() and int(key) < len(changes)):
                raise StatusError("A row edit names a row this plan does not have.")
            if not isinstance(row, dict) or row.keys() - ROW_FIELDS:
                raise StatusError("A row edit holds included, target, proposed and note only.")
            original, kept = changes[int(key)], {}
            if "included" in row:
                if type(row["included"]) is not bool:
                    raise StatusError("Included is true or false.")
                if not row["included"]:
                    kept["included"] = False
            if "target" in row:
                target = _text(row["target"], "A target", TARGET_LIMIT, required=True)
                if target != original["target"]:
                    kept["target"] = target
            if "proposed" in row:
                if original["action"] == "remove":
                    raise StatusError("A removal has no proposed state to change.")
                proposed = _text(row["proposed"], "A proposed state", TEXT_LIMIT, required=original["action"] != "unchanged")
                if proposed != original.get("proposed", ""):
                    kept["proposed"] = proposed
            if row.get("note") is not None:
                note = _text(row["note"], "A note", TEXT_LIMIT)
                if note:
                    kept["note"] = note
            if kept:
                rows[str(int(key))] = kept
        raw_added = edit.get("added", [])
        if not isinstance(raw_added, list) or len(raw_added) > ADDED_LIMIT:
            raise StatusError(f"A plan takes at most {ADDED_LIMIT} added changes.")
        seen = set()
        for change in raw_added:
            if not isinstance(change, dict) or change.keys() - ADDED_FIELDS or "id" not in change or "target" not in change:
                raise StatusError("An added change has an id, a target, and optional proposed state and note.")
            if not isinstance(change["id"], str) or not ADDED_IDENTIFIER.fullmatch(change["id"]) or change["id"] in seen:
                raise StatusError("Each added change needs its own short id.")
            seen.add(change["id"])
            entry = {"id": change["id"], "target": _text(change["target"], "A target", TARGET_LIMIT, required=True)}
            for field in ("proposed", "note"):
                if change.get(field) is not None:
                    value = _text(change[field], "A proposed state" if field == "proposed" else "A note", TEXT_LIMIT)
                    if value:
                        entry[field] = value
            added.append(entry)
        if rows or added:
            result[location] = {"rows": rows, "added": added}
    return result


def resolve(plans, record):
    """The plans as the user left them: every agent row with his decision and edits, then his added changes.

    Each change says who wrote it (`author`), whether it is still in the plan (`included`), and, when the
    user changed it, the agent's original words (`original`). Plans he did not touch are listed unchanged.
    """
    edits = record.get("plans") or {}
    resolved = []
    for location, plan in plans.items():
        edit = edits.get(location, {})
        changes = []
        for index, row in enumerate(plan["changes"]):
            change = edit.get("rows", {}).get(str(index), {})
            entry = {"index": index, "author": "agent", **{key: row[key] for key in ("action", "target", "current", "proposed") if key in row},
                     "included": change.get("included", True)}
            original = {key: row.get(key) for key in ("target", "proposed") if key in change}
            for key in ("target", "proposed"):
                if key in change:
                    entry[key] = change[key]
            if original:
                entry["original"] = original
            if "note" in change:
                entry["note"] = change["note"]
            changes.append(entry)
        for change in edit.get("added", []):
            changes.append({"index": None, "author": "user", "action": "add", "id": change["id"], "target": change["target"],
                            **({"proposed": change["proposed"]} if "proposed" in change else {}), "included": True,
                            **({"note": change["note"]} if "note" in change else {})})
        resolved.append({"location": location, **({"title": plan["title"]} if plan.get("title") else {}),
                         "edited": location in edits, "changes": changes})
    return resolved


def summary_lines(plans, record):
    """Short lines for the agent's message: what the user skipped, changed, noted and added."""
    lines = []
    for plan in resolve(plans, record):
        for change in plan["changes"]:
            target = change["target"]
            if change["author"] == "user":
                lines.append(f"Added: {target}" + (f" → {change['proposed']}" if change.get("proposed") else "")
                             + (f" (note: {change['note']})" if change.get("note") else ""))
                continue
            if not change["included"]:
                lines.append(f"Skipped: {(change.get('original') or {}).get('target') or target}")
            original = change.get("original") or {}
            if "target" in original:
                lines.append(f"Renamed: {original['target']} → {target}")
            if "proposed" in original:
                lines.append(f"Changed {target}: {original['proposed'] or 'nothing'} → {change.get('proposed') or 'nothing'}")
            if change.get("note"):
                lines.append(f"Note on {target}: {change['note']}")
    return lines


class PlanEdits:
    def __init__(self, root):
        self.root = Path(root) / "plan-edits"

    def _path(self, version):
        if not isinstance(version, str) or not IDENTIFIER.fullmatch(version):
            raise StatusError("Invalid item version.")
        return self.root / (version + ".json")

    def exists(self, version):
        path = self._path(version)
        return path.exists() and not path.is_symlink()

    def read(self, version):
        """The saved edits of a version, or the empty record when the user has edited nothing."""
        path = self._path(version)
        if not (path.exists() or path.is_symlink()):
            return {**EMPTY, "plans": {}}
        try:
            saved = json.loads(read_text(path, RECORD_LIMIT))
            if (not isinstance(saved, dict) or set(saved) != set(EMPTY) or type(saved["revision"]) is not int
                    or saved["revision"] < 1 or saved["version"] != version or not isinstance(saved["plans"], dict)):
                raise ValueError("Invalid plan edits")
            moment(saved["saved_at"])
            return saved
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise StatusError("The saved plan edits cannot be read.") from error

    def save(self, version, plans, edits, revision):
        """Replace the version's edits when `revision` is the one saved last; returns the new record."""
        if type(revision) is not int or revision < 0:
            raise StatusError("A nonnegative plan edit revision is required.")
        if not plans:
            raise StatusError("This version has no change plan to edit.")
        normalized = normalize(plans, edits)
        if len(json.dumps(normalized, ensure_ascii=False).encode("utf-8")) > RECORD_LIMIT // 2:
            raise StatusError("The plan edits are too large to save.")
        self.root.mkdir(parents=True, exist_ok=True)
        path = self._path(version)
        descriptor = os.open(self.root / (version + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                current = self.read(version)["revision"]
            except StatusError:
                current = revision                    # an unreadable record is replaced by the next save
            if current != revision:
                raise ResponseConflict("The plan changed in another page. Reload it to see those edits; yours are still here.")
            record = {"revision": revision + 1, "saved_at": datetime.now(timezone.utc).isoformat(), "version": version,
                      "plans": normalized}
            write_json(path, record)
        return record

    def summary(self, version, plans):
        """The record and its resolved plans for an agent; an unreadable record says so rather than reading as nothing."""
        try:
            record = self.read(version)
        except StatusError:
            return {**EMPTY, "plans": [], "unreadable": True}
        if not record["revision"]:
            return None
        return {"version": version, "revision": record["revision"], "saved_at": record["saved_at"],
                "plans": resolve(plans, record), "summary": summary_lines(plans, record)}


__all__ = ["PlanEdits", "item_plans", "normalize", "resolve", "summary_lines", "PLAN_SYMBOLS"]
