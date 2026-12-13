"""Proactive deliveries: unrequested work an agent hands to the user, and his responses.

Each published version is an immutable directory holding delivery.json, an
optional Markdown document, retained text attachments, and an optional
interactive document. Versions sharing a series are one living delivery: a
stable key, or a delivery named by a later version that replaces it; a
delivery published without either is the only version of its own series. The
user's responses (read, accepted, dismissed, discussed) belong to the series
and record the version they were given on. They are stored separately with
their times, so agents can read them without a running viewer.

A response stands until the delivery asks something it did not ask when he
responded (triage_metadata.standing_response), so a new version reopens a
delivery only when its question, its options or its recommendation changed.
"""
from __future__ import annotations

from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import tempfile

from document_state import DocumentStates
import interactive_documents
from report_checks import validate_plan_diffs
from report_blocks import CONFIDENCE_LEVELS, REVERSIBILITY_LEVELS
from status_store import IDENTIFIER, RECORDS, ResponseConflict, StatusError, moment, read_text, write_json
from triage_metadata import (
    CLOSE_REASONS,
    DELIVERY_ACTIONS,
    METADATA_FIELDS,
    STRUCTURED_BRIEF_FIELDS,
    ask_fingerprint,
    compute_delivery_timing,
    delivery_ask,
    response_return_time,
    enrich_delivery,
    parse_timestamp,
    place_item,
    saved_from_later,
    standing_response,
    validate_metadata,
)

MANIFEST_LIMIT = 256 * 1024
DOCUMENT_LIMIT = 2 * 1024 * 1024
ATTACHMENT_LIMIT = 2 * 1024 * 1024
ATTACHMENT_COUNT = 12
TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".log", ".json", ".jsonl", ".csv", ".tsv", ".yaml", ".yml", ".py", ".sh", ".sql", ".diff", ".patch"}
THREAD_LINK = re.compile(r"agentcoord://thread/[A-Za-z0-9_-]{1,128}\Z")
LINK_TARGET = re.compile(r"(https?://[^\s]+|agentcoord://[^\s]+|/[^\0]*)\Z")
ACTIONS = DELIVERY_ACTIONS
RECOMMENDED = "recommended_default"
DELIVERY_KEY = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*\Z")           # the same rule as an operation key
STATE_FIELDS = {"read_at", "read_version", "response", "discussed_at", "history"}
EARLIER_STATE_FIELDS = STATE_FIELDS - {"read_version"}            # records written before deliveries had versions
DOCUMENT_FIELDS = ({"title", "summary", "recommended_default", "decision", "reversibility", "reversibility_note",
                    "confidence", "confidence_basis", "category", "links", "thread", "created_at", "effort", "changes", "plan_diff", "plan_diffs"}
                   | METADATA_FIELDS | STRUCTURED_BRIEF_FIELDS)


def series_identity(manifest):
    """Stable identity shared by every version of one delivery.

    A key identifies the series wherever it is published. A version published
    with --replaces records the series it joined. Any other delivery is its own
    series, so records and addresses from before versions existed are unchanged.
    """
    if manifest.get("key"):
        return hashlib.sha256(json.dumps(["delivery", manifest["key"]], separators=(",", ":")).encode()).hexdigest()
    return manifest.get("series") or manifest["id"]


def text(value, label, limit, *, required=False):
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"{label} must be nonempty text of at most {limit} characters")
    return value.strip()


def validate(document):
    """Check a delivery document; unknown fields are errors, never silent loss."""
    allowed = DOCUMENT_FIELDS
    if not isinstance(document, dict) or document.keys() - allowed:
        raise ValueError("A delivery accepts only: " + ", ".join(sorted(allowed)))
    text(document.get("title"), "title", 300, required=True)
    text(document.get("summary"), "summary", 2000, required=True)
    text(document.get("recommended_default"), "recommended_default", 1000)
    text(document.get("category"), "category", 60)
    validate_metadata(document, allow_effort_text=True)
    validate_plan_diffs(document)
    if "reversibility" in document and document["reversibility"] not in REVERSIBILITY_LEVELS:
        raise ValueError(f"reversibility must be one of {sorted(REVERSIBILITY_LEVELS)}")
    if "reversibility_note" in document:
        if "reversibility" not in document:
            raise ValueError("reversibility_note needs reversibility")
        text(document.get("reversibility_note"), "reversibility_note", 300, required=True)
    if "confidence" in document and document["confidence"] not in CONFIDENCE_LEVELS:
        raise ValueError(f"confidence must be one of {sorted(CONFIDENCE_LEVELS)}")
    if "confidence_basis" in document:
        if "confidence" not in document:
            raise ValueError("confidence_basis needs confidence")
        text(document.get("confidence_basis"), "confidence_basis", 300, required=True)
    decision = document.get("decision")
    if decision is not None:
        if not isinstance(decision, dict) or decision.keys() - {"question", "options"}:
            raise ValueError("decision accepts question and optional options")
        text(decision.get("question"), "decision.question", 1000, required=True)
        options = decision.get("options", [])
        if (not isinstance(options, list) or len(options) > 6 or len(set(map(str, options))) != len(options)
                or any(not isinstance(option, str) or not option.strip() or len(option) > 300 for option in options)
                or RECOMMENDED in options):
            raise ValueError("decision.options must be at most 6 unique nonempty choices of at most 300 characters")
    links = document.get("links", [])
    if not isinstance(links, list) or len(links) > 20:
        raise ValueError("links must be a list of at most 20 records")
    for link in links:
        if not isinstance(link, dict) or set(link) != {"label", "target"}:
            raise ValueError("Each link requires label and target")
        text(link["label"], "links.label", 200, required=True)
        if not isinstance(link["target"], str) or len(link["target"]) > 2000 or not LINK_TARGET.match(link["target"]):
            raise ValueError("links.target must be an http(s) address, an agentcoord:// link, or an absolute path")
    if "thread" in document and (not isinstance(document["thread"], str) or not THREAD_LINK.match(document["thread"])):
        raise ValueError("thread must be an agentcoord://thread/<id> link")
    if "created_at" in document:
        if not isinstance(document["created_at"], str):
            raise ValueError("created_at must be an ISO 8601 timestamp with a timezone")
        moment(document["created_at"])
    if "changes" in document and document["changes"] is not None:
        changes = document["changes"]
        if not isinstance(changes, list) or len(changes) > 10:
            raise ValueError("changes must be a list of at most 10 items")
        for idx, entry in enumerate(changes):
            if isinstance(entry, str):
                text(entry, f"changes[{idx}]", 300, required=True)
            elif isinstance(entry, dict) and set(entry.keys()) <= {"text", "direction"} and "text" in entry:
                text(entry["text"], f"changes[{idx}].text", 300, required=True)
                if "direction" in entry and entry["direction"] not in {"better", "worse", "neutral"}:
                    raise ValueError(f"changes[{idx}].direction must be better, worse, or neutral")
            else:
                raise ValueError(f"changes[{idx}] must be text or {{text, direction}}")


def publish(document, *, workspace, agent=None, provider=None, thread_id=None, body=None, attachments=(), root,
            key=None, replaces=None, interactive_document=None, embed=None, public_prefix=None, withhold=None):
    """Retain a delivery and return its identifier. Publishing the same delivery again is idempotent.

    `key` makes this a version of the delivery with that stable key; `replaces`
    makes it a new version of an existing delivery that has no key. Publishing
    content identical to the series' latest version returns that version.
    """
    validate(document)
    if body is not None and (not isinstance(body, str) or not body.strip() or len(body.encode()) > DOCUMENT_LIMIT):
        raise ValueError("The delivery document must be nonempty text of at most 2 MB")
    if key is not None and replaces is not None:
        raise ValueError("Give a key or the delivery this one replaces, not both")
    if key is not None and (not isinstance(key, str) or not DELIVERY_KEY.fullmatch(key) or len(key) > 80):
        raise ValueError("A delivery key is 1-80 lowercase letters, digits, and single hyphens, such as thanksgiving-plan")
    interactive, retained = interactive_documents.source(interactive_document, embed, public_prefix)
    store, series = Deliveries(root), None
    if replaces is not None:
        try:
            replaced = store.manifest(replaces)
        except StatusError as error:
            raise ValueError("--replaces names a delivery identifier that is retained in this inbox") from error
        if replaced.get("key"):
            raise ValueError(f"That delivery is published under the key {replaced['key']}; publish its next version with that key")
        series = series_identity(replaced)
    files = []
    if len(attachments) > ATTACHMENT_COUNT:
        raise ValueError(f"At most {ATTACHMENT_COUNT} attachments are retained; link to larger collections instead")
    for path in map(Path, attachments):
        if path.suffix.lower() not in TEXT_SUFFIXES:
            raise ValueError(f"{path.name}: only text attachments are retained ({', '.join(sorted(TEXT_SUFFIXES))})")
        content = path.read_bytes()
        if len(content) > ATTACHMENT_LIMIT or path.name in {name for name, _ in files}:
            raise ValueError(f"{path.name}: attachments must be unique names of at most 2 MB")
        files.append((path.name, content.decode("utf-8")))
    origin = {"workspace": str(workspace), "agent": agent or None, "provider": provider or None,
              "thread_id": thread_id or None, "host": socket.gethostname()}
    content = {"delivery": document, "origin": origin, "body": body, "attachments": files}
    if interactive:                                # each addition is absent from a plain delivery, whose identifier is unchanged
        content["interactive"] = {**interactive, "document": retained}
    if key:
        content["key"] = key
    if series:
        content["series"] = series
    digest = hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    identifier = digest
    if key or series:
        versions = store.versions(series or series_identity({"key": key}))
        if versions and versions[0].get("content_digest") == digest:
            return versions[0]["id"]               # unchanged since the latest version: nothing new to read
        if versions:                               # the same content may return after a correction, as a new version
            identifier = hashlib.sha256(f"{digest}:{versions[0]['id']}".encode()).hexdigest()
    deliveries = Path(root) / "deliveries"
    deliveries.mkdir(parents=True, exist_ok=True)
    destination = deliveries / identifier
    if destination.exists():
        return identifier
    received = datetime.now(timezone.utc).isoformat()
    thread = document.get("thread") or (f"agentcoord://thread/{thread_id}" if thread_id and THREAD_LINK.match(f"agentcoord://thread/{thread_id}") else None)
    timing = compute_delivery_timing(document, body=body)
    manifest = {"version": 1, "id": identifier, **document, "thread": thread,
                "created_at": document.get("created_at", received), "received_at": received, "origin": origin,
                "has_document": body is not None, "attachments": [name for name, _ in files],
                "read_minutes": timing["read_minutes"], "effort_minutes": timing["effort_minutes"],
                "total_minutes": timing["total_minutes"]}
    if withhold is not None:
        manifest["initial_withhold"] = withhold
    if interactive:
        manifest["interactive"] = interactive
    if key or series:
        manifest.update({"key": key} if key else {"series": series}, content_digest=digest)
    encoded_manifest = (json.dumps(manifest, ensure_ascii=False) + "\n").encode("utf-8")
    if len(encoded_manifest) > MANIFEST_LIMIT:
        raise ValueError("The delivery record exceeds 256 KiB. Move supporting detail to the Markdown document.")
    staging = Path(tempfile.mkdtemp(prefix=".pending-", dir=deliveries))
    try:
        (staging / "delivery.json").write_bytes(encoded_manifest)
        if body is not None:
            (staging / "document.md").write_text(body, encoding="utf-8")
        if retained is not None:
            (staging / interactive_documents.DOCUMENT_NAME).write_text(retained, encoding="utf-8")
        (staging / "attachments").mkdir()
        for index, (_, content) in enumerate(files):
            (staging / "attachments" / str(index)).write_text(content, encoding="utf-8")
        try:
            staging.rename(destination)
        except OSError:
            if not destination.is_dir():
                raise
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return identifier


class Deliveries:
    def __init__(self, root):
        from item_marks import ItemMarks, Withdrawals, Withholds

        self.root = Path(root)
        self.states = DocumentStates(root)
        self.marks, self.withdrawals = ItemMarks(self.root), Withdrawals(self.root)
        self.withholds = Withholds(self.root)

    def _directory(self, identifier):
        if not isinstance(identifier, str) or not IDENTIFIER.fullmatch(identifier):
            raise StatusError("Invalid delivery identifier.")
        directory = self.root / "deliveries" / identifier
        if directory.is_symlink() or not directory.is_dir():
            raise StatusError("This delivery is unavailable.")
        return directory

    def manifest(self, identifier):
        """The stored record of one version (a copy: callers may add fields to it)."""
        directory = self._directory(identifier)
        return dict(RECORDS.load(directory / "delivery.json", lambda path: self._parse_manifest(identifier, path)))

    @staticmethod
    def _parse_manifest(identifier, path):
        try:
            manifest = json.loads(read_text(path, MANIFEST_LIMIT))
            if manifest.get("version") != 1 or manifest.get("id") != identifier:
                raise ValueError("Unsupported delivery record")
            validate({key: value for key, value in manifest.items()
                      if key in DOCUMENT_FIELDS - {"thread"} and value is not None})
            moment(manifest["received_at"])
            if not isinstance(manifest["origin"], dict) or not isinstance(manifest["attachments"], list):
                raise ValueError("Invalid delivery origin")
            key, series = manifest.get("key"), manifest.get("series")
            if ((key is not None and (not isinstance(key, str) or not DELIVERY_KEY.fullmatch(key)))
                    or (series is not None and (key is not None or not isinstance(series, str) or not IDENTIFIER.fullmatch(series)))):
                raise ValueError("Invalid delivery series")
            manifest["interactive"] = interactive_documents.recorded(manifest)
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise StatusError("The delivery record is invalid.") from error
        return manifest

    def _series(self):
        """Every readable version grouped by series, newest first, and the count of unreadable records."""
        groups, unreadable = {}, 0
        directory = self.root / "deliveries"
        if directory.exists():
            for entry in directory.iterdir():
                if not IDENTIFIER.fullmatch(entry.name):
                    continue
                try:
                    manifest = self.manifest(entry.name)
                    groups.setdefault(series_identity(manifest), []).append(manifest)
                except StatusError:
                    unreadable += 1
        for versions in groups.values():
            versions.sort(key=lambda version: (moment(version["received_at"]), version["id"]), reverse=True)
        return groups, unreadable

    def versions(self, series):
        """The versions of one series, newest first; empty when nothing was published in it."""
        return self._series()[0].get(series, [])

    def _resolve(self, identifier, exact=False):
        """(version, versions of its series) for an identifier.

        A series identifier names the latest version of the series. That holds when it is also the identifier of
        the series' first version, as it is for a delivery continued with --replaces: the address of a delivery
        keeps showing the delivery as it now stands. `exact` asks for the version with that identifier instead.
        """
        if not isinstance(identifier, str) or not IDENTIFIER.fullmatch(identifier):
            raise StatusError("Invalid delivery identifier.")
        groups = self._series()[0]
        if not exact and identifier in groups:
            return groups[identifier][0], groups[identifier]
        for versions in groups.values():
            for version in versions:
                if version["id"] == identifier:
                    return version, versions
        if identifier in groups:                    # a series named where a version was asked for: its latest version
            return groups[identifier][0], groups[identifier]
        self.manifest(identifier)                   # an unreadable record reports its own reason
        raise StatusError("This delivery is unavailable.")

    def state(self, series):
        """The user's response state for a series, in the current shape whenever it was written."""
        if not isinstance(series, str) or not IDENTIFIER.fullmatch(series):
            raise StatusError("Invalid delivery identifier.")
        path = self.root / "delivery-state" / (series + ".json")
        state = {"read_at": None, "read_version": None, "response": None, "discussed_at": None, "history": []}
        if path.exists() or path.is_symlink():
            try:
                saved = json.loads(read_text(path, 1024 * 1024))
                if not isinstance(saved, dict) or set(saved) not in (STATE_FIELDS, EARLIER_STATE_FIELDS) or not isinstance(saved["history"], list):
                    raise ValueError("Invalid delivery state")
                # A record from before versions was given on the only version there was, whose identifier is the series.
                saved.setdefault("read_version", series if saved["read_at"] else None)
                if saved["response"] is not None:
                    saved["response"].setdefault("version", series)
                state = saved
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                raise StatusError("The delivery's saved responses cannot be read.") from error
        return state

    def _body_for_timing(self, manifest):
        if manifest.get("read_minutes") and manifest.get("total_minutes"):
            return None
        if not manifest.get("has_document"):
            return None
        try:
            return read_text(self._directory(manifest["id"]) / "document.md", DOCUMENT_LIMIT)
        except StatusError:
            return None

    def _record(self, manifest, versions):
        series = series_identity(manifest)
        state, latest = self.state(series), versions[0]
        numbers = {version["id"]: len(versions) - index for index, version in enumerate(versions)}
        raw, unread = state["response"], state["read_version"] != latest["id"]
        ask = delivery_ask(latest)
        fingerprint = ask_fingerprint(ask)
        asked = None                                # what the delivery asked on the version he responded to
        if raw:
            asked = raw["ask"] if "ask" in raw else next(
                (ask_fingerprint(delivery_ask(version)) for version in versions if version["id"] == raw.get("version")), None)
        response = standing_response(raw, latest=latest["id"], ask=fingerprint, asked=asked)
        withdrawn = self.withdrawals.read("delivery", series, latest["id"])
        marks = self.marks.read("delivery", series)
        place = place_item(kind="delivery", asks=ask is not None, response=response, latest=latest["id"],
                           unread=unread, withdrawn=bool(withdrawn))
        withheld = None
        if manifest["id"] == latest["id"] and not withdrawn and not (response and place in {"closed", "with_agent"}):
            withheld = self.withholds.current("delivery", latest["id"], initial=latest.get("initial_withhold"),
                                             return_at=response_return_time(raw, asks=ask is not None))
        asked_since = None
        if place == "needs_response":               # how long this same ask has stood, across the versions that repeat it
            asked_since = latest["received_at"]
            for version in versions[1:]:
                if ask_fingerprint(delivery_ask(version)) != fingerprint:
                    break
                asked_since = version["received_at"]
        surprisal_diff = None
        if len(versions) > 1:
            raw_changes = manifest.get("changes") or []
            norm_changes = [
                {"text": c, "direction": "neutral"} if isinstance(c, str) else {"text": c["text"], "direction": c.get("direction", "neutral")}
                for c in raw_changes
                if (isinstance(c, str) and c.strip()) or (isinstance(c, dict) and c.get("text"))
            ]
            prev = versions[1]
            deltas = []
            prev_stats = {s["label"]: s["value"] for s in (prev.get("stats") or []) if isinstance(s, dict) and s.get("label")}
            for s in (manifest.get("stats") or []):
                if isinstance(s, dict) and s.get("label") in prev_stats and prev_stats[s["label"]] != s.get("value"):
                    deltas.append({"label": s["label"], "previous": prev_stats[s["label"]], "current": s["value"]})
            if not norm_changes and prev.get("recommended_default") and manifest.get("recommended_default") and prev["recommended_default"] != manifest["recommended_default"]:
                norm_changes.append({"text": f"Recommendation updated to: {manifest['recommended_default']}", "direction": "neutral"})
            if norm_changes or deltas:
                surprisal_diff = {"changes": norm_changes[:5], "metric_deltas": deltas[:6]}
        record = {**manifest, **state, "response": response, "triage": response,
                  "status": response["type"] if response else "new" if unread else "read",
                  "unread": unread, "series": series, "key": manifest.get("key"), "version": latest["id"],
                  "version_count": len(versions), "number": numbers[manifest["id"]], "latest": manifest["id"] == latest["id"],
                  "response_version_number": numbers.get(response["version"]) if response else None,
                  "first_received_at": versions[-1]["received_at"],
                  "threads": sorted({thread for version in versions
                                     for thread in (version["origin"].get("thread_id"),
                                                    (version.get("thread") or "").removeprefix("agentcoord://thread/"))
                                     if isinstance(thread, str) and thread}),
                  "surprisal_diff": surprisal_diff,
                  "asks": ask is not None, "ask": ask, "ask_fingerprint": fingerprint, "asked_since": asked_since,
                  "place": place, "withdrawn": withdrawn, "withheld": withheld, "rating": marks["rating"],
                  "saved_at": marks["saved_at"] or saved_from_later(raw, fingerprint),
                  "versions": [{"id": version["id"], "received_at": version["received_at"]} for version in versions],
                  "document_state": self.states.summary(series) if any(version["interactive"] for version in versions) else None}
        record.pop("initial_withhold", None)
        return enrich_delivery(record, body=self._body_for_timing(manifest))

    def record(self, identifier):
        """The delivery an identifier names, with the user's response state: the latest version for a series
        identifier, otherwise the version with that identifier."""
        return self._record(*self._resolve(identifier))

    def version(self, identifier):
        """Exactly the version with this identifier, with the user's response state for its series."""
        return self._record(*self._resolve(identifier, exact=True))

    def list(self):
        """One record per series: its latest version, newest first."""
        groups, unreadable = self._series()
        deliveries = []
        for versions in groups.values():
            try:
                deliveries.append(self._record(versions[0], versions))
            except StatusError:
                unreadable += 1
        deliveries.sort(key=lambda delivery: (moment(delivery["received_at"]), delivery["id"]), reverse=True)
        return {"deliveries": deliveries, "unreadable": unreadable}

    def document(self, identifier):
        manifest = self.manifest(identifier)
        return read_text(self._directory(identifier) / "document.md", DOCUMENT_LIMIT) if manifest["has_document"] else None

    def interactive_document(self, identifier):
        """The retained HTML of a version's interactive document. It is served only inside a sandbox."""
        if (self.manifest(identifier)["interactive"] or {}).get("kind") != "document":
            raise StatusError("This delivery has no retained interactive document.")
        return read_text(self._directory(identifier) / interactive_documents.DOCUMENT_NAME, interactive_documents.DOCUMENT_LIMIT)

    def attachment(self, identifier, index):
        manifest = self.manifest(identifier)
        if type(index) is not int or not 0 <= index < len(manifest["attachments"]):
            raise StatusError("This attachment is unavailable.")
        return manifest["attachments"][index], read_text(self._directory(identifier) / "attachments" / str(index), ATTACHMENT_LIMIT)

    def respond(self, identifier, action, *, choice=None, note=None, snooze_until=None, reason=None, deliver=None):
        """Record one user response on the latest version, with its time, and return the updated record.

        `identifier` names the version the user was looking at. A response to
        anything but the latest version is refused, so a choice is never
        recorded against content he has not seen; opening an earlier version
        records nothing.

        accept approves the recommended default or a listed option; hold is a
        written reply that waits for the agent; snooze is "Not now" until a
        time; absorb and dismiss close the delivery, with the reason he gave.

        `deliver`, for accept, hold and absorb, sends the response to the agent's conversation after the
        response is validated and before anything is written. If it raises, nothing is recorded; if it
        returns, the response is written with its `notified_at` in the same write.
        """
        manifest = self.manifest(identifier)
        if deliver is not None and action not in {"accept", "hold", "absorb"}:
            raise StatusError("Only Approve, Done and Reply are sent to the agent.")
        if action not in ACTIONS:
            raise StatusError("Choose read, accept, answer, absorb, later, snooze, dismiss, discuss, hold, or reopen.")
        if note is not None and (not isinstance(note, str) or len(note) > 4000):
            raise StatusError("A note is text of at most 4000 characters.")
        note = note.strip() or None if note else None
        if action in {"answer", "hold"} and not note:
            raise StatusError("Write a reply before sending.")
        if action == "accept":
            options = (manifest.get("decision") or {}).get("options", [])
            if choice == RECOMMENDED and not manifest.get("recommended_default"):
                raise StatusError("This delivery has no recommended default to accept.")
            if choice != RECOMMENDED and choice not in options:
                raise StatusError("Choose the recommended default or one of the delivery's options.")
        elif choice is not None:
            raise StatusError("A choice applies only when accepting.")
        if reason is not None and (action not in {"absorb", "dismiss"} or reason not in CLOSE_REASONS):
            raise StatusError("A reason applies when closing: " + ", ".join(sorted(CLOSE_REASONS)) + ".")
        if action == "snooze":
            try:
                snooze_until = parse_timestamp(snooze_until, "snooze_until").isoformat()
            except ValueError as error:
                raise StatusError("Not now requires a timezone-aware ISO 8601 return time.") from error
        elif snooze_until is not None:
            raise StatusError("snooze_until applies only to Not now.")
        if action == "discuss" and not manifest.get("thread"):
            raise StatusError("This delivery has no linked Ribbon Field thread.")
        series = series_identity(manifest)
        directory = self.root / "delivery-state"
        directory.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(directory / (series + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            versions = self.versions(series)
            if versions[0]["id"] != identifier:
                if action == "read":
                    return self._record(manifest, versions)       # an earlier version never clears a newer one
                raise ResponseConflict("A newer version of this delivery has arrived. Open the latest version before responding.")
            state, now = self.state(series), datetime.now(timezone.utc).isoformat()
            event = {"action": action, "at": now, "version": identifier}
            stored = {"accept": "accepted", "answer": "answered", "absorb": "absorbed", "later": "later",
                      "snooze": "snoozed", "dismiss": "dismissed", "hold": "waiting"}
            if action == "read":
                if state["read_version"] == identifier:
                    return self._record(manifest, versions)       # only the first opening of a version is a response
            elif action in stored:
                response = {"type": stored[action], "choice": choice if action == "accept" else None, "note": note,
                            "at": now, "version": identifier, "ask": ask_fingerprint(delivery_ask(manifest))}
                event.update(note=note)
                if action == "accept":
                    event.update(choice=choice)
                if action == "snooze":
                    response["snooze_until"] = snooze_until
                    event.update(snooze_until=snooze_until)
                if reason:
                    response["reason"] = reason
                    event.update(reason=reason)
                if action == "hold":
                    state["discussed_at"] = now
                if deliver is not None:
                    deliver()                                   # raises before anything is written
                    response["notified_at"] = now
                state["response"] = response
            elif action == "discuss":
                state["discussed_at"] = now
            elif state["response"] is None:
                return self._record(manifest, versions)
            else:
                self.withholds.clear("delivery", identifier, initial=manifest.get("initial_withhold"), resolved=True)
                state["response"] = None
            state["read_at"] = state["read_at"] or now
            if action not in {"reopen", "snooze", "later"}:   # deferring says nothing about having read the item
                state["read_version"] = identifier
            delivered = [{"action": "notified", "at": now, "version": identifier}] if deliver is not None else []
            state["history"] = (state["history"] + [event] + delivered)[-200:]
            write_json(directory / (series + ".json"), state)
            if action in stored:
                self.withholds.settle("delivery", identifier, initial=manifest.get("initial_withhold"))
        return self._record(manifest, self.versions(series))

    def _locked_state(self, series):
        directory = self.root / "delivery-state"
        directory.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(directory / (series + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        return os.fdopen(descriptor, "a"), directory / (series + ".json")

    def notified(self, identifier):
        """Record that the owner's standing response was delivered to the agent's conversation."""
        manifest = self.manifest(identifier)
        series = series_identity(manifest)
        lock, path = self._locked_state(series)
        with lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            versions, state = self.versions(series), self.state(series)
            response = state["response"]
            if (versions[0]["id"] != identifier or not response or response.get("version") != identifier
                    or response.get("type") not in {"accepted", "answered", "waiting", "absorbed"}):
                raise StatusError("This delivery has no response to deliver.")
            now = datetime.now(timezone.utc).isoformat()
            response["notified_at"] = now
            state["history"] = (state["history"] + [{"action": "notified", "at": now, "version": identifier}])[-200:]
            write_json(path, state)
        return self._record(manifest, self.versions(series))

    def mark(self, identifier, *, rating=None, clear_rating=False, saved=None, note=None):
        """Like, dislike or save a delivery. A mark never changes where the delivery stands."""
        manifest, versions = self._resolve(identifier)
        series = series_identity(manifest)
        if rating is not None or clear_rating:
            self.marks.rate("delivery", series, None if clear_rating else rating, version=versions[0]["id"], note=note)
        if saved is not None:
            self.marks.save("delivery", series, saved)
        return self._record(manifest, versions)

    def withdraw(self, identifier, reason, *, agent=None, thread_id=None):
        """An agent takes back the latest version of its own delivery."""
        manifest, versions = self._resolve(identifier)
        self.withdrawals.withdraw("delivery", series_identity(manifest), version=versions[0]["id"], reason=reason,
                                  agent=agent, thread_id=thread_id)
        return self._record(versions[0], versions)
