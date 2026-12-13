"""Global generated status reports, their operations, and reversible user review state.

Producers atomically publish immutable directories containing manifest.json,
report.json and report.html. Reports sharing an operation identity are versions
of one living operation report. The inbox is independent of workspaces,
providers, and any application. Only user review changes dismissal and
opened-version records.
"""
from __future__ import annotations

from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

import interactive_documents
from record_cache import RecordCache
from status_fields import validate_fields, validate_values
from triage_metadata import (
    CLOSE_REASONS,
    METADATA_FIELDS,
    OPERATION_TRIAGE_ACTIONS,
    STRUCTURED_BRIEF_FIELDS,
    TRIAGE_TYPES,
    ask_fingerprint,
    enrich_operation,
    extract_primary_decision,
    extract_surprisal_diff,
    parse_timestamp,
    place_item,
    response_return_time,
    report_ask,
    saved_from_later,
    standing_response,
)

# Versions are immutable once published; their parsed manifests and documents are reused while unchanged on disk.
RECORDS = RecordCache()


class StatusError(ValueError):
    """An unreadable or unsupported status inbox record."""


class ResponseConflict(StatusError):
    """A response changed after the editor loaded its previous revision."""

IDENTIFIER = re.compile(r"[a-f0-9]{64}\Z")
REPORT_CSP = ("default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
              "base-uri 'none'; form-action 'none'; frame-ancestors 'none'; sandbox allow-popups allow-popups-to-escape-sandbox")


def moment(value):
    """Parse a timezone-aware ISO 8601 timestamp."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ValueError("Timezone required")
    return parsed


def read_text(path, maximum):
    """Read a regular file without following links or exceeding the size limit."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "rb") as source:
            metadata = os.fstat(source.fileno())
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > maximum:
                raise StatusError("The status record is not a supported file.")
            content = source.read(maximum + 1)
            if len(content) > maximum:
                raise StatusError("The status record is too large.")
            return content.decode("utf-8")
    except (OSError, UnicodeError) as error:
        raise StatusError("The status record cannot be read.") from error


def write_json(path, value):
    """Replace a JSON record atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as target:
            json.dump(value, target, ensure_ascii=False, allow_nan=False)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def operation_identity(manifest):
    """Stable identity shared by every version of one operation report.

    An explicit operation key identifies the operation everywhere. Otherwise the
    identity is the workspace with the stable agent name, then the originating
    conversation, then the report title, so earlier snapshots group as far as
    their recorded origin allows.
    """
    origin = manifest["origin"]
    if origin.get("operation"):
        basis = ["operation", origin["operation"]]
    elif origin.get("agent"):
        basis = ["agent", origin.get("workspace"), origin["agent"]]
    elif origin.get("thread_id"):
        basis = ["thread", origin.get("workspace"), origin["thread_id"]]
    else:
        basis = ["title", origin.get("workspace"), manifest["title"]]
    return hashlib.sha256(json.dumps(basis, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


class StatusReports:
    def __init__(self, root=None):
        from item_marks import ItemMarks, Withdrawals, Withholds      # that module builds on this one

        self.root = Path(root) if root is not None else Path(os.environ.get(
            "AGENT_STATUS_INBOX", Path.home() / ".local/state/agent-status/inbox")).expanduser()
        self.marks, self.withdrawals = ItemMarks(self.root), Withdrawals(self.root)
        self.withholds = Withholds(self.root)
        self._asks = {}                                    # a version never changes, so what it asks is read once

    def _directory(self, identifier):
        if not isinstance(identifier, str) or not IDENTIFIER.fullmatch(identifier):
            raise StatusError("Invalid status report identifier.")
        directory = self.root / "reports" / identifier
        if directory.is_symlink() or not directory.is_dir():
            raise StatusError("This status report is unavailable.")
        return directory

    def _read(self, path, maximum):
        return read_text(path, maximum)

    def _manifest(self, identifier):
        directory = self._directory(identifier)
        manifest, operation_id, interactive = RECORDS.load(directory / "manifest.json",
                                                           lambda path: self._parse_manifest(identifier, path))
        state = self.root / "dismissed" / (identifier + ".json")
        dismissed_at = None
        if state.exists() or state.is_symlink():
            try:
                dismissed_at = json.loads(self._read(state, 4096))["dismissed_at"]
                if not isinstance(dismissed_at, str):
                    raise ValueError("Invalid dismissal")
            except (ValueError, KeyError, TypeError) as error:
                raise StatusError("The report's dismissal record is invalid.") from error
        return {**manifest, "dismissed_at": dismissed_at, "operation_id": operation_id, "interactive": interactive}

    def _parse_manifest(self, identifier, path):
        """(validated manifest, operation identity, interactive document record) of one immutable version."""
        try:
            manifest = json.loads(self._read(path, 256 * 1024))
            if manifest.get("version") != 1 or manifest.get("id") != identifier:
                raise ValueError("Unsupported report record")
            for field in ("title", "subject", "summary", "generated_at", "received_at"):
                if not isinstance(manifest[field], str) or not manifest[field].strip():
                    raise ValueError("Missing report field")
            for field in ("generated_at", "received_at"):
                if datetime.fromisoformat(manifest[field].replace("Z", "+00:00")).utcoffset() is None:
                    raise ValueError("Timezone required")
            origin = manifest["origin"]
            if not isinstance(origin, dict) or any(value is not None and not isinstance(value, str) for value in origin.values()):
                raise ValueError("Invalid report origin")
            interactive = interactive_documents.recorded(manifest)
            return manifest, operation_identity(manifest), interactive
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise StatusError("The status report record is invalid.") from error

    def _raw_triage(self, operation_id):
        path = self.root / "operation-triage" / (operation_id + ".json")
        if not (path.exists() or path.is_symlink()):
            return None
        try:
            record = json.loads(self._read(path, 16384))
            if (not isinstance(record, dict) or record.get("type") not in TRIAGE_TYPES
                    or not isinstance(record.get("version"), str) or not IDENTIFIER.fullmatch(record["version"])):
                raise ValueError("Invalid operation triage")
            moment(record["at"])
            if record["type"] == "snoozed":
                moment(record["snooze_until"])
            elif record.get("snooze_until") is not None:
                raise ValueError("Unexpected snooze_until")
            for field in ("note", "choice", "reason", "ask", "notified_at"):
                if record.get(field) is not None and not isinstance(record[field], str):
                    raise ValueError("Invalid triage " + field)
            if record.get("reason") is not None and record["reason"] not in CLOSE_REASONS:
                raise ValueError("Invalid triage reason")
            result = {"type": record["type"], "at": record["at"], "version": record["version"],
                      "choice": record.get("choice"), "snooze_until": record.get("snooze_until"), "note": record.get("note"),
                      "reason": record.get("reason"), "notified_at": record.get("notified_at")}
            # What the report asked when he responded. A record from before this was kept reads it from that version.
            result["asked"] = record["ask"] if "ask" in record else self._ask(record["version"])[1]
            return result
        except (ValueError, KeyError, TypeError, AttributeError):
            return None

    def _ask(self, identifier):
        """(what one version asks, its fingerprint); both None when it asks nothing or is no longer retained."""
        if identifier not in self._asks:
            ask = report_ask(self._raw_document(identifier))
            self._asks[identifier] = (ask, ask_fingerprint(ask))
        return self._asks[identifier]

    def _effective_triage(self, operation_id, latest, *, now=None):
        """(standing response or None, the stored record) for an operation; see triage_metadata.standing_response."""
        raw = self._raw_triage(operation_id)
        triage = standing_response(raw, latest=latest["id"], ask=self._ask(latest["id"])[1],
                                   asked=raw["asked"] if raw else None, now=now)
        if triage is None and latest["dismissed_at"]:
            triage = {"type": "dismissed", "at": latest["dismissed_at"], "version": latest["id"], "choice": None,
                      "snooze_until": None, "note": None, "reason": None, "notified_at": None, "asked": None}
        return triage, raw

    def _raw_document(self, identifier):
        """Read report.json quickly without full schema validation for legacy timing enrichment."""
        path = self.root / "reports" / identifier / "report.json"
        if not path.exists() or path.is_symlink():
            return None

        def parse(path):
            data = json.loads(self._read(path, 8 * 1024 * 1024))
            return data if isinstance(data, dict) else None
        try:
            return RECORDS.load(path, parse)
        except (StatusError, ValueError):
            return None

    def operations(self):
        """Group retained reports into operations, newest version first."""
        listing = self.list()
        groups = {}
        for report in listing["reports"]:          # already newest first
            groups.setdefault(report["operation_id"], []).append(report)
        now = datetime.now(timezone.utc)
        operations = [self._operation_record(identifier, versions, now) for identifier, versions in groups.items()]
        return {"operations": operations, "unreadable": listing["unreadable"]}

    def _operation_record(self, identifier, versions, now):
        """One operation from its versions, newest first, with the user's standing response and marks."""
        latest, opened = versions[0], self._opened(identifier)
        ask, fingerprint = self._ask(latest["id"])
        triage, raw = self._effective_triage(identifier, latest, now=now)
        dismissed_at = latest["dismissed_at"] or (triage["at"] if triage and triage["type"] == "dismissed" else None)
        unread = opened.get("opened_report") != latest["id"]
        state = latest.get("state") if isinstance(latest.get("state"), str) else None
        withdrawn = self.withdrawals.read("operation", identifier, latest["id"])
        marks = self.marks.read("operation", identifier)
        place = place_item(kind="operation", asks=ask is not None, response=triage, latest=latest["id"],
                           unread=unread, state=state, withdrawn=bool(withdrawn))
        withheld = None if withdrawn or dismissed_at or (triage and place in {"closed", "with_agent"}) else (
            self.withholds.current("operation", latest["id"], initial=latest.get("initial_withhold"), now=now,
                                   return_at=response_return_time(raw, asks=ask is not None)))
        asked_since = None
        if place == "needs_response":          # how long this same ask has stood, across the versions that repeat it
            asked_since = latest["received_at"]
            for version in versions[1:]:
                if self._ask(version["id"])[1] != fingerprint:
                    break
                asked_since = version["received_at"]
        base_op = {
            "id": identifier, "title": latest["title"], "subject": latest["subject"], "summary": latest["summary"],
            "origin": latest["origin"], "latest": latest["id"], "generated_at": latest["generated_at"],
            "received_at": latest["received_at"], "dismissed_at": dismissed_at, "triage": triage,
            "response_field_count": latest.get("response_field_count") or 0, "interactive": latest["interactive"],
            "state": state,
            "decision_count": latest.get("decision_count") if type(latest.get("decision_count")) is int else 0,
            "needs_you_count": latest.get("needs_you_count") if type(latest.get("needs_you_count")) is int else 0,
            "unread": unread, "opened_at": opened.get("opened_at"),
            "asks": ask is not None, "ask": ask, "ask_fingerprint": fingerprint, "asked_since": asked_since,
            "place": place, "withdrawn": withdrawn, "withheld": withheld, "rating": marks["rating"],
            "saved_at": marks["saved_at"] or saved_from_later(raw, fingerprint),
            "threads": sorted({version["origin"].get("thread_id") for version in versions} - {None}),
            "versions": [{"id": version["id"], "title": version["title"], "generated_at": version["generated_at"],
                          "received_at": version["received_at"], "dismissed_at": version["dismissed_at"]}
                         for version in versions]}
        for field in METADATA_FIELDS | STRUCTURED_BRIEF_FIELDS | {"read_minutes", "total_minutes"}:
            if field in latest:
                base_op[field] = latest[field]
        doc = self._raw_document(latest["id"])
        explicit_asks = []
        if isinstance(doc, dict):
            explicit_asks = sorted({
                str(entry["ask"]).strip().lstrip("#")
                for key in ("decisions", "needs_you")
                for entry in (doc.get(key) or ())
                if isinstance(entry, dict) and entry.get("ask") and str(entry["ask"]).strip().lstrip("#")
            })
        base_op["explicit_asks"] = explicit_asks
        prev_doc = self._raw_document(versions[1]["id"]) if len(versions) > 1 else None
        base_op["surprisal_diff"] = extract_surprisal_diff(doc, prev_doc) if len(versions) > 1 else None
        probe_path = self.root / "probes" / (identifier + ".json")
        if probe_path.exists() and not probe_path.is_symlink():
            try:
                base_op["probe"] = json.loads(self._read(probe_path, 32768))
            except (StatusError, ValueError):
                base_op["probe"] = None
        return enrich_operation(base_op, document=doc, now=now)

    def operation(self, identifier):
        """One operation, built from its own versions only."""
        if not isinstance(identifier, str) or not IDENTIFIER.fullmatch(identifier):
            raise StatusError("Invalid operation identifier.")
        versions = [report for report in self.list()["reports"] if report["operation_id"] == identifier]
        if not versions:
            raise StatusError("This operation has no retained reports.")
        return self._operation_record(identifier, versions, datetime.now(timezone.utc))

    def _opened(self, operation):
        path = self.root / "operation-state" / (operation + ".json")
        if not (path.exists() or path.is_symlink()):
            return {}
        try:
            state = json.loads(self._read(path, 4096))
            if not isinstance(state, dict) or not IDENTIFIER.fullmatch(state["opened_report"]):
                raise ValueError("Invalid operation state")
            moment(state["opened_at"])
            return state
        except (ValueError, KeyError, TypeError, AttributeError):
            return {}                               # an unreadable record only makes the operation unread again

    def mark_opened(self, report):
        """Record that the user opened this version; only the latest version clears unread."""
        manifest = self._manifest(report)
        operation = self.operation(manifest["operation_id"])
        if operation["latest"] == report:
            write_json(self.root / "operation-state" / (operation["id"] + ".json"),
                       {"opened_report": report, "opened_at": datetime.now(timezone.utc).isoformat()})
        return {"operation": operation["id"], "latest": operation["latest"] == report}

    def document(self, identifier):
        """The validated report document, or None for a record retained as HTML only."""
        self._manifest(identifier)
        path = self._directory(identifier) / "report.json"
        if not path.exists():
            return None
        from build_status import validate
        try:
            document = json.loads(self._read(path, 8 * 1024 * 1024))
            validate(document)
            return document
        except (ValueError, KeyError, TypeError, AttributeError):
            return None

    def interactive_document(self, identifier):
        """The retained HTML of a version's interactive document. It is served only inside a sandbox."""
        if (self._manifest(identifier)["interactive"] or {}).get("kind") != "document":
            raise StatusError("This report has no retained interactive document.")
        return self._read(self._directory(identifier) / interactive_documents.DOCUMENT_NAME, interactive_documents.DOCUMENT_LIMIT)

    def list(self):
        reports, unreadable = [], 0
        directory = self.root / "reports"
        if directory.exists():
            for entry in directory.iterdir():
                if not IDENTIFIER.fullmatch(entry.name):
                    continue
                try:
                    reports.append(self._manifest(entry.name))
                except StatusError:
                    unreadable += 1
        reports.sort(key=lambda report: (datetime.fromisoformat(report["received_at"].replace("Z", "+00:00")), report["id"]), reverse=True)
        return {"reports": reports, "unreadable": unreadable}

    def content(self, identifier):
        self._manifest(identifier)
        return self._read(self._directory(identifier) / "report.html", 8 * 1024 * 1024)

    def response_fields(self, identifier):
        self._manifest(identifier)
        try:
            document = json.loads(self._read(self._directory(identifier) / "report.json", 8 * 1024 * 1024))
            fields = document.get("response_fields", [])
            validate_fields(fields)
            return fields
        except (ValueError, AttributeError) as error:
            raise StatusError("The report's response fields cannot be read.") from error

    def responses(self, identifier):
        manifest = self._manifest(identifier)
        fields = self.response_fields(identifier)
        path = self.root / "responses" / (identifier + ".json")
        state = {"revision": 0, "updated_at": None, "values": {}}
        if path.exists() or path.is_symlink():
            try:
                state = json.loads(self._read(path, 2 * 1024 * 1024))
                if (not isinstance(state, dict) or set(state) != {"revision", "updated_at", "values"}
                        or type(state["revision"]) is not int or state["revision"] < 1
                        or datetime.fromisoformat(state["updated_at"].replace("Z", "+00:00")).utcoffset() is None):
                    raise ValueError("Invalid response record")
                state["values"] = validate_values(fields, state["values"])
            except (ValueError, KeyError, TypeError, AttributeError) as error:
                raise StatusError("The report's saved responses cannot be read.") from error
        return {"id": identifier, "title": manifest["title"], "origin": manifest["origin"],
                "fields": fields, **state}

    def save_responses(self, identifier, values, revision):
        fields = self.response_fields(identifier)
        if not fields:
            raise StatusError("This report has no response fields.")
        if type(revision) is not int or revision < 0:
            raise StatusError("A nonnegative response revision is required.")
        values = validate_values(fields, values)
        directory = self.root / "responses"
        directory.mkdir(parents=True, exist_ok=True)
        # Separate processes and server threads share the same per-report lock.
        descriptor = os.open(directory / (identifier + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if self.responses(identifier)["revision"] != revision:
                raise ResponseConflict("Responses changed in another page. Load saved responses before saving again; your input is still here.")
            state = {"revision": revision + 1, "updated_at": datetime.now(timezone.utc).isoformat(), "values": values}
            descriptor, temporary = tempfile.mkstemp(prefix=".pending-", dir=directory)
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as target:
                    json.dump(state, target, ensure_ascii=False, allow_nan=False)
                    target.flush()
                    os.fsync(target.fileno())
                os.replace(temporary, directory / (identifier + ".json"))
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        return {"id": identifier, "fields": fields, **state}

    def dismiss(self, identifier, dismissed):
        if type(dismissed) is not bool:
            raise StatusError("Choose dismissed: true or false.")
        manifest = self._manifest(identifier)
        directory = self.root / "dismissed"
        directory.mkdir(parents=True, exist_ok=True)
        destination = directory / (identifier + ".json")
        triage_path = self.root / "operation-triage" / (manifest["operation_id"] + ".json")
        if dismissed:
            now = datetime.now(timezone.utc).isoformat()
            write_json(destination, {"dismissed_at": now})
            write_json(triage_path, {"type": "dismissed", "at": now, "version": identifier, "snooze_until": None, "note": None,
                                     "ask": self._ask(identifier)[1]})
            self.withholds.settle("operation", identifier, initial=manifest.get("initial_withhold"))
        else:
            if manifest["dismissed_at"]:
                self.withholds.clear("operation", identifier, initial=manifest.get("initial_withhold"), resolved=True)
            destination.unlink(missing_ok=True)
            existing = self._raw_triage(manifest["operation_id"])
            if existing and existing["type"] == "dismissed" and existing["version"] == identifier:
                triage_path.unlink(missing_ok=True)
        return self._manifest(identifier)

    def _latest_operation(self, identifier):
        """The operation an identifier names: the operation itself, or the report that is its latest version."""
        try:
            manifest = self._manifest(identifier)
            operation = self.operation(manifest["operation_id"])
            if operation["latest"] != identifier:
                raise ResponseConflict("A newer version of this report has arrived. Open the latest version before responding.")
        except StatusError as report_error:
            try:
                operation = self.operation(identifier)
            except StatusError:
                raise report_error
        return operation

    def triage(self, identifier, action, *, choice=None, snooze_until=None, note=None, reason=None, deliver=None):
        """Record the owner's response on an operation's latest version.

        accept approves a listed option; hold is a written reply that waits for
        the agent; snooze is "Not now" until a time; absorb and dismiss close the
        item, with the reason he gave; reopen removes the response. answer and
        later remain for earlier callers.

        `deliver`, for accept, hold and absorb, sends the response to the agent's conversation after the
        response is validated and before anything is written; if it raises, nothing is recorded.
        """
        if deliver is not None and action not in {"accept", "hold", "absorb"}:
            raise StatusError("Only Approve, Done and Reply are sent to the agent.")
        if action not in OPERATION_TRIAGE_ACTIONS:
            raise StatusError("Choose accept, answer, absorb, later, snooze, dismiss, hold, or reopen.")
        if note is not None and (not isinstance(note, str) or len(note) > 4000):
            raise StatusError("A note is text of at most 4000 characters.")
        note = note.strip() or None if note else None
        if action in {"answer", "hold"} and not note:
            raise StatusError("Write a reply before sending.")
        if action != "accept" and choice is not None:
            raise StatusError("A choice applies only when accepting.")
        if reason is not None and (action not in {"absorb", "dismiss"} or reason not in CLOSE_REASONS):
            raise StatusError("A reason applies when closing: " + ", ".join(sorted(CLOSE_REASONS)) + ".")
        if action == "snooze":
            try:
                parsed = parse_timestamp(snooze_until, "snooze_until")
            except ValueError as error:
                raise StatusError("Not now requires a timezone-aware ISO 8601 return time.") from error
            snooze_until = parsed.isoformat()
        elif snooze_until is not None:
            raise StatusError("snooze_until applies only to Not now.")
        operation = self._latest_operation(identifier)     # either the latest report ID or the operation ID
        latest_id = operation["latest"]
        if action == "accept":
            doc = self._raw_document(latest_id) or {}
            primary = extract_primary_decision(doc)
            if not primary:
                raise StatusError("This operation report has no decision to accept.")
            option_labels = [opt["label"] for opt in primary.get("options") or []]
            chosen_value = choice or "recommended_default"
            if chosen_value == "recommended_default":
                if not primary.get("recommendation") and not option_labels:
                    raise StatusError("This decision has no recommended default to accept.")
            elif chosen_value not in option_labels:
                raise StatusError("Choose the recommended option or one of the decision's listed options.")
            choice = chosen_value
        triage_dir = self.root / "operation-triage"
        triage_dir.mkdir(parents=True, exist_ok=True)
        triage_path = triage_dir / (operation["id"] + ".json")
        dismiss_path = self.root / "dismissed" / (latest_id + ".json")
        now = datetime.now(timezone.utc).isoformat()
        record = {"at": now, "version": latest_id, "choice": None, "snooze_until": None, "note": note,
                  "reason": reason, "ask": self._ask(latest_id)[1]}
        initial = self._manifest(latest_id).get("initial_withhold")
        if action == "reopen":
            if operation["triage"] or operation["dismissed_at"]:
                self.withholds.clear("operation", latest_id, initial=initial, resolved=True)
            dismiss_path.unlink(missing_ok=True)
            triage_path.unlink(missing_ok=True)
        elif action == "dismiss":
            write_json(dismiss_path, {"dismissed_at": now})
            write_json(triage_path, {**record, "type": "dismissed"})
        else:
            triage_type = {"accept": "accepted", "answer": "answered", "absorb": "absorbed", "later": "later", "snooze": "snoozed", "hold": "waiting"}[action]
            if deliver is not None:
                deliver()                                       # raises before anything is changed
                record["notified_at"] = now
            dismiss_path.unlink(missing_ok=True)
            write_json(triage_path, {**record, "type": triage_type, "choice": choice if action == "accept" else None,
                                     "snooze_until": snooze_until if action == "snooze" else None})
        if action != "reopen":
            self.withholds.settle("operation", latest_id, initial=initial)
        return self.operation(operation["id"])

    def notified(self, identifier):
        """Record that the owner's standing response was delivered to the agent's conversation."""
        operation = self._latest_operation(identifier)
        path = self.root / "operation-triage" / (operation["id"] + ".json")
        try:
            record = json.loads(self._read(path, 16384))
        except (StatusError, ValueError) as error:
            raise StatusError("This report has no response to deliver.") from error
        if not isinstance(record, dict) or record.get("version") != operation["latest"] or record.get("type") not in {"accepted", "answered", "waiting", "absorbed"}:
            raise StatusError("This report has no response to deliver.")
        write_json(path, {**record, "notified_at": datetime.now(timezone.utc).isoformat()})
        return self.operation(operation["id"])

    def mark(self, identifier, *, rating=None, clear_rating=False, saved=None, note=None):
        """Like, dislike or save an operation. A mark never changes where the operation stands."""
        try:
            operation = self.operation(self._manifest(identifier)["operation_id"])
        except StatusError:
            operation = self.operation(identifier)
        if rating is not None or clear_rating:
            self.marks.rate("operation", operation["id"], None if clear_rating else rating, version=operation["latest"], note=note)
        if saved is not None:
            self.marks.save("operation", operation["id"], saved)
        return self.operation(operation["id"])

    def _named_operation(self, identifier):
        """The operation a report identifier or an operation identifier names."""
        try:
            return self.operation(self._manifest(identifier)["operation_id"])
        except StatusError:
            return self.operation(identifier)

    def withdraw(self, identifier, reason, *, agent=None, thread_id=None):
        """An agent takes back the latest version of its own operation report."""
        operation = self._named_operation(identifier)
        self.withdrawals.withdraw("operation", operation["id"], version=operation["latest"], reason=reason,
                                  agent=agent, thread_id=thread_id)
        return self.operation(operation["id"])

    def withdraw_restore(self, identifier):
        """Take back a withdrawal; the report stands where it stood before."""
        operation = self._named_operation(identifier)
        self.withdrawals.restore("operation", operation["id"])
        return self.operation(operation["id"])
