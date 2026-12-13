"""Observe immutable publications and Ribbon Field asks, including while the page is closed."""

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import threading
from urllib.parse import quote

from delivery_store import Deliveries, series_identity
from item_marks import Withholds, ask_version, hold_active
from status_store import IDENTIFIER, StatusError, StatusReports, operation_identity, write_json
from triage_metadata import response_return_time


class StatusNotificationMonitor:
    def __init__(self, inbox, address, ask_reader, record):
        self.inbox = Path(inbox)
        self.path = self.inbox.parent / "notification_ledger.json"
        self.address = address.rstrip("/")
        self.ask_reader = ask_reader
        self.record = record
        self.holds = Withholds(inbox)

    def publications(self, known):
        for collection, filename in (("reports", "manifest.json"), ("deliveries", "delivery.json")):
            for directory in (self.inbox / collection).glob("*"):
                if (
                    directory.name in known
                    or not IDENTIFIER.fullmatch(directory.name)
                    or directory.is_symlink()
                ):
                    continue
                try:
                    manifest = json.loads((directory / filename).read_text())
                except (FileNotFoundError, UnicodeError, json.JSONDecodeError):
                    continue
                if not isinstance(manifest, dict) or manifest.get("id") != directory.name:
                    continue
                if not all(
                    isinstance(manifest.get(key), str) and manifest[key].strip()
                    for key in ("title", "summary", "received_at")
                ):
                    continue
                try:
                    published = datetime.fromisoformat(manifest["received_at"])
                except ValueError:
                    continue
                if published.utcoffset() is None:
                    continue
                yield collection, manifest

    def scan(self):
        # Each installed Status service has one observer. The hub also enforces unique keys
        # if the process exits between committing an event and replacing its ledger.
        first_boot = not self.path.exists()
        if not first_boot:
            ledger = json.loads(self.path.read_text())
        else:
            ledger = {"started": datetime.now(timezone.utc).isoformat(), "publications": [], "asks": []}
            write_json(self.path, ledger)
        cutoff = datetime.fromisoformat(ledger["started"])
        now = datetime.now(timezone.utc)
        publications, asks = set(ledger["publications"]), set(ledger["asks"])
        for collection, report in self.publications(publications):
            identifier = report["id"]
            kind = "delivery" if collection == "deliveries" else "operation"
            hold = self.holds.record(kind, identifier, initial=report.get("initial_withhold"))
            if hold:
                try:
                    if kind == "delivery":
                        response = Deliveries(self.inbox).state(series_identity(report))["response"]
                    else:
                        response = StatusReports(self.inbox)._raw_triage(operation_identity(report))
                    asks_something = bool(report.get("decision_count") or report.get("needs_you_count")
                                          or report.get("recommended_default") or report.get("decision"))
                    return_at = response_return_time(response, asks=asks_something)
                    hold = self.holds.record(kind, identifier, initial=report.get("initial_withhold"), return_at=return_at)
                except (StatusError, KeyError, TypeError, AttributeError):
                    continue                        # one invalid saved response must not delay unrelated work
            if hold_active(hold, now):
                continue
            if datetime.fromisoformat(report["received_at"]) > cutoff:
                if hold and hold.get("state") == "resolved":
                    publications.add(identifier)
                    continue
                try:
                    revision = report.get("revision")
                    if kind == "delivery" and (hold or revision is None):
                        store = Deliveries(self.inbox)
                        item = store.record(series_identity(report)) if hold else store.version(identifier)
                        eligible = item["id"] == identifier
                        revision = item["number"]
                    elif hold or revision is None:
                        item = StatusReports(self.inbox).operation(operation_identity(report))
                        eligible = item["latest"] == identifier
                        revision = next(i for i, version in enumerate(reversed(item["versions"]), 1)
                                        if version["id"] == identifier)
                except (StatusError, KeyError, StopIteration, TypeError, AttributeError):
                    # An incomplete or invalid receipt must not delay unrelated reports and asks.
                    continue
                if hold and (not eligible or item["withdrawn"] or item["place"] in ("closed", "with_agent", "not_now")
                             or (not item["unread"] and not item["asks"])):
                    publications.add(identifier)
                    continue
                self.emit(
                    report["title"],
                    report.get("summary") or "A new version is ready to review.",
                    f"status:report:{identifier}:{revision}",
                    f"/{collection}/" + identifier,
                    "reports",
                )
            publications.add(identifier)
        listing = self.ask_reader.current()
        if listing.get("available"):
            for ask in listing["asks"] + listing.get("history", []):
                identifier = str(ask["id"])
                status = ask.get("status", "open")
                if status not in ("open", "snoozed"):
                    self.holds.clear("ask", ask["id"], version=ask_version(ask), resolved=True)
                if identifier in asks:
                    continue
                hold = self.holds.record("ask", ask["id"], version=ask_version(ask), return_at=ask.get("snoozed_until"))
                if status in ("open", "snoozed") and hold_active(hold, now):
                    continue
                created = ask.get("created_at")
                historical = (
                    datetime.fromisoformat(created.replace("Z", "+00:00")) <= cutoff
                    if isinstance(created, str)
                    else not ledger.get("asks_seeded")
                )
                if not first_boot and status == "open" and not historical and not (hold and hold.get("state") == "resolved"):
                    self.emit(
                        "Decision requested",
                        ask["title"],
                        f"status:ask:{identifier}",
                        "/#ask-" + quote(identifier, safe=""),
                        "asks",
                        "high" if ask.get("blocking") else "normal",
                    )
                asks.add(identifier)
        updated = {
            **ledger,
            "publications": sorted(publications),
            "asks": sorted(asks),
            "asks_seeded": bool(ledger.get("asks_seeded") or listing.get("available")),
        }
        if updated != ledger:
            write_json(self.path, updated)

    def emit(self, title, body, key, path, category, urgency="normal"):
        self.record(
            "tailnet:status",
            title.encode()[:200].decode(errors="ignore"),
            body.encode()[:1200].decode(errors="ignore"),
            url=self.address + path,
            idempotency_key=key,
            category=category,
            urgency=urgency,
        )

    def run(self, stop):
        while not stop.is_set():
            try:
                self.scan()
            except Exception:
                logging.exception("Status notification scan could not complete.")
            stop.wait(12)

    def start(self):
        stop = threading.Event()
        threading.Thread(target=self.run, args=(stop,), name="status-notifications", daemon=True).start()
        return stop
