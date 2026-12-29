#!/usr/bin/env python3
"""Serve the standalone review page for operations and proactive work, with optional startup management."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlsplit

from ask_relations import asks_by_item, link_asks
from delivery_store import Deliveries
from document_state import DocumentStates
import interactive_documents
from item_marks import Withholds, ask_version
import lifecycle_sync
from plan_edits import PlanEdits, item_plans, summary_lines
from register_status import inbox_directory
from response_access import response_key
import read_preferences
import review_pages
from status_notifications import StatusNotificationMonitor

DIRECTORY_SKILL = Path(__file__).resolve().parents[2] / "personal-applications"
sys.path.insert(0, str(DIRECTORY_SKILL / "scripts"))
from application_notifications import NotificationStore
from directory_store import default_state_home
from notification_runtime import install_runtime
from ribbon_field_asks import (AskOwnerChanged, AskReader, AskReopenError, queue_message, reopen_ask, reply_to_ask,
                               resolve_ask, reviewable_asks, ribbon_field_address)
from status_store import REPORT_CSP, ResponseConflict, StatusError, StatusReports
from reading_store import EMPTY as EMPTY_READING, ReadingStore
from usage_events import INTERACTIVE_OPEN, UsageEvents

ASSETS = Path(__file__).resolve().parents[1] / "assets"
SERVICE = "workstation-status"
LABEL = "com.workstation.status"
DEFAULT_PORT = 8766
VERSION = 14


def read_peer_policy(path):
    """A missing or malformed policy grants no remote peer access."""
    try:
        policy = json.loads(path.read_text(encoding="utf-8"))
        labels = policy["trusted_peers"]
        origin = policy["feedback_origin"]
        if not isinstance(labels, list) or not all(isinstance(label, str) and re.fullmatch(r"[a-z0-9-]+", label) for label in labels):
            raise ValueError
        if not isinstance(origin, str) or not re.fullmatch(r"https://[a-z0-9.-]+:8447", origin):
            raise ValueError
        return frozenset(labels), origin
    except (OSError, ValueError, TypeError, KeyError):
        return frozenset(), "http://127.0.0.1:8768"


TRUSTED_TAILSCALE_PEERS, FEEDBACK_ORIGIN = read_peer_policy(
    Path.home() / ".local/state/agent-status/peer_policy.json"
)
FEEDBACK_SCRIPT = (f'<script src="{FEEDBACK_ORIGIN}/sdk/feedback.js" data-application="status" defer></script>').encode("utf-8")
PAGE_CSP = (f"default-src 'none'; script-src 'self' {FEEDBACK_ORIGIN}; style-src 'self' {FEEDBACK_ORIGIN}; connect-src 'self'; img-src data:; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
FILES = {"/preferences.js": "text/javascript", "/preferences.css": "text/css",
         "/tokens.css": "text/css", "/style.css": "text/css", "/review.css": "text/css", "/review_workspace.css": "text/css",
         "/status-notifications.js": "text/javascript", "/service-worker.js": "text/javascript",
         "/icon-180.png":"image/png", "/icon-512.png":"image/png", "/controls.js": "text/javascript",
         "/responses.js": "text/javascript", "/report.js": "text/javascript", "/review.js": "text/javascript",
         "/report_page.js": "text/javascript", "/delivery.js": "text/javascript", "/asks.js": "text/javascript",
         "/embedded_host.js": "text/javascript", "/document_bridge.js": "text/javascript", "/selection_messages.js": "text/javascript",
         "/review_prefetch.js": "text/javascript", "/reading.js": "text/javascript", "/plan_edits.js": "text/javascript"}
# The review list is ~700 KB of JSON and the page's scripts and styles ~250 KB; compressed they are a tenth of that.
COMPRESSIBLE = ("application/json", "text/html", "text/javascript", "text/css", "application/manifest+json", "image/svg+xml")
COMPRESSION_MINIMUM = 1024
DOCUMENT_HELPER = "/document_bridge.js"            # loaded by sandboxed documents, whose origin is opaque
POSTS = {"/api/preferences": ({"action", "revision"}, {"id", "fields"}, 24 * 1024),
         "/api/dismiss": ({"id", "dismissed"}, set(), 4096),
         "/api/operation-triage": ({"id", "action"}, {"choice", "snooze_until", "note", "reason", "message", "sent_request"}, 48 * 1024),
         "/api/responses": ({"id", "revision", "values"}, set(), 4 * 1024 * 1024),
         "/api/delivery-response": ({"id", "action"}, {"choice", "note", "snooze_until", "reason", "message", "sent_request"}, 48 * 1024),
         "/api/response-receipt": ({"kind", "id"}, set(), 4096),
         "/api/item-mark": ({"kind", "id"}, {"rating", "saved", "note"}, 8192),
         "/api/withhold-release": ({"kind", "id"}, set(), 4096),
         "/api/document-state": ({"kind", "id", "state"}, set(), 80 * 1024),
         "/api/reading": ({"kind", "id", "view", "active_ms"}, {"decision"}, 4096),
         "/api/events": ({"type"}, {"view", "item_kind", "item", "action", "narrow"}, 4096),
         "/api/ask-resolution": ({"id", "body"}, {"snooze", "roleExpected"}, 512 * 1024),
         "/api/ask-reopen": ({"id"}, {"roleExpected"}, 4096),
         "/api/ask-action-failure": ({"id", "action", "status", "source"}, set(), 4096),
         "/api/ask-reply": ({"id", "text"}, {"requestId"}, 32 * 1024),
         "/api/item-message": ({"kind", "id", "message"}, set(), 64 * 1024),
         "/api/plan-edits": ({"kind", "id", "revision", "plans"}, set(), 192 * 1024)}


class StaticAssets:
    """Page scripts, styles and icons with a content tag, reread only when the file changes."""
    def __init__(self, directory):
        self.directory, self.entries, self.lock = directory, {}, threading.Lock()

    def read(self, name):
        path = self.directory / name
        metadata = path.stat()
        signature = (metadata.st_ino, metadata.st_mtime_ns, metadata.st_size)
        with self.lock:
            entry = self.entries.get(name)
            if entry and entry[0] == signature:
                return entry[1], entry[2]
        content = path.read_bytes()
        tag = '"' + hashlib.sha256(content).hexdigest()[:32] + '"'
        with self.lock:
            self.entries[name] = (signature, content, tag)
        return content, tag

    def version(self, names):
        """One tag for the page code as deployed now. A page that loaded under another tag is running earlier code."""
        digest = hashlib.sha256()
        for name in sorted(names):
            try:
                digest.update(f"{name}={self.read(name)[1]};".encode())
            except OSError:
                digest.update(f"{name}=;".encode())
        return digest.hexdigest()[:16]


def compress(content):
    """gzip at a level that keeps the review list's compression near 10 ms."""
    return gzip.compress(content, compresslevel=5, mtime=0)


def page_policy(public):
    """The policy of the service's own pages: they may frame this origin and the public one, and nothing else loosens."""
    hub = ("https://" + urlsplit(public[0]).hostname + ":8447") if public else ""
    additions = " http://127.0.0.1:8768" + (" " + hub if hub else "")
    policy = PAGE_CSP.replace("connect-src 'self'", "connect-src 'self'" + additions).replace("img-src data:", "img-src 'self' data:")
    return policy + "; manifest-src 'self'; worker-src 'self'; frame-src 'self'" + (" " + public[0] if public else "")


def sheet_policy(base_policy, public):
    """Allow the review page itself (and its configured public origin) to frame ?sheet=1 inside the Triage split-sheet."""
    ancestors = "'self'" + (" " + public[0] if public else "")
    return base_policy.replace("frame-ancestors 'none'", f"frame-ancestors {ancestors}")


def public_address(value):
    """Split the address another device uses into (origin, host, path prefix)."""
    if not value:
        return None
    address = urlsplit(value)
    if (address.scheme != "https" or not address.hostname or address.username or address.password
            or address.query or address.fragment or not all(part.replace("-", "").replace("_", "").isalnum()
                                                            for part in address.path.strip("/").split("/") if part)):
        raise ValueError("The public address must be an HTTPS address with an optional plain path, such as https://host.example/status.")
    return f"https://{address.netloc}", address.netloc, address.path.rstrip("/")


def read_tailscale_self_addresses(trusted_peers=TRUSTED_TAILSCALE_PEERS):
    """Read this running Tailscale node's addresses plus named same-owner personal client peers on the same tailnet."""
    candidates = [shutil.which("tailscale"), "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
                  str(Path.home() / "Applications/Tailscale.app/Contents/MacOS/Tailscale")]
    for executable in dict.fromkeys(candidate for candidate in candidates if candidate):
        try:
            result = subprocess.run([executable, "status", "--json"], capture_output=True, text=True, check=True,
                                    timeout=6, env={**os.environ, "TAILSCALE_BE_CLI": "1"})
            status = json.loads(result.stdout)
            if status.get("BackendState") != "Running":
                return frozenset()
            self_node = status["Self"]
            values = self_node["TailscaleIPs"]
            if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
                return frozenset()
            addresses = {ipaddress.ip_address(value) for value in values}
            self_dns = self_node.get("DNSName")
            self_user = self_node.get("UserID")
            _, self_sep, self_suffix = self_dns.strip().lower().partition(".") if isinstance(self_dns, str) else ("", "", "")
            valid_owner = isinstance(self_user, int) and not isinstance(self_user, bool)
            peers = status.get("Peer")
            if trusted_peers and self_sep and self_suffix and valid_owner and isinstance(peers, dict):
                for peer in peers.values():
                    if not isinstance(peer, dict) or peer.get("ShareeNode"):
                        continue
                    if peer.get("UserID") != self_user:
                        continue
                    dns_name = peer.get("DNSName")
                    peer_ips = peer.get("TailscaleIPs")
                    if not isinstance(dns_name, str) or not isinstance(peer_ips, list):
                        continue
                    label, sep, suffix = dns_name.strip().lower().partition(".")
                    if not sep or suffix != self_suffix or label not in trusted_peers:
                        continue
                    if not all(isinstance(value, str) for value in peer_ips):
                        continue
                    try:
                        addresses.update(ipaddress.ip_address(value) for value in peer_ips)
                    except ValueError:
                        continue
            return frozenset(addresses)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return frozenset()


class TailscaleAddressCache:
    """This Mac's Tailscale addresses, read at most once per interval and kept through failed reads.

    A failed, empty or slow read does not mean this Mac's addresses changed, so the last good addresses stay in force
    for up to `retain` seconds while reads are retried every `retry` seconds. A cache that has never read successfully,
    or whose last good read is older than `retain`, grants nothing. With `background`, a cache still within `retain`
    refreshes in a separate thread, so a request waits for the Tailscale command only when no usable addresses remain.
    """
    def __init__(self, reader, ttl=60, clock=time.monotonic, *, retry=5, retain=3600, background=False):
        if not 0 < ttl <= 60:
            raise ValueError("The Tailscale address cache interval must be greater than zero and at most 60 seconds.")
        self.reader, self.ttl, self.clock = reader, ttl, clock
        self.retry, self.retain, self.background = min(retry, ttl), retain, background
        self.addresses, self.read_at, self.expires, self.refreshing = frozenset(), None, 0, False
        self.lock = threading.Lock()

    def _read(self):
        try:
            return frozenset(ipaddress.ip_address(value) for value in self.reader())
        except (OSError, ValueError, TypeError):
            return frozenset()

    def _store(self, addresses):
        now = self.clock()
        if addresses:
            self.addresses, self.read_at, self.expires = addresses, now, now + self.ttl
        else:
            self.expires = now + self.retry
            if self.read_at is not None:
                print(f"Tailscale address read failed; keeping the addresses read {now - self.read_at:.0f}s ago.",
                      file=sys.stderr, flush=True)
        self.refreshing = False

    def _refresh(self):
        addresses = self._read()
        with self.lock:
            self._store(addresses)

    def warm(self):
        """Read once in the background, so the first request after a start does not wait for the command."""
        with self.lock:
            if self.refreshing:
                return
            self.refreshing = True
        threading.Thread(target=self._refresh, name="tailscale-addresses", daemon=True).start()

    def current(self):
        with self.lock:
            # Past `retain` there is nothing to answer from. The first request after a quiet night waits for the
            # read: a page told "not trusted" here would keep that answer for as long as it stays open.
            retained = self.read_at is not None and self.clock() - self.read_at <= self.retain
            if self.clock() >= self.expires and not (self.refreshing and retained):
                if self.background and retained:
                    self.refreshing = True
                    threading.Thread(target=self._refresh, name="tailscale-addresses", daemon=True).start()
                else:
                    self._store(self._read())
            if self.read_at is None or self.clock() - self.read_at > self.retain:
                return frozenset()
            return self.addresses


class DeliveryFailure(Exception):
    """A response that was to be sent to the agent's conversation could not be; nothing was recorded."""


class UnsentResponse(Exception):
    """An Approve or Reply arrived without the means to reach the agent's conversation; nothing was recorded."""


SENT_ACTIONS = frozenset({"accept", "hold"})        # Approve and Reply always go to a linked conversation
SENT_REQUEST = re.compile(r"review-page-response-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
# Since commit 300b9bb an Approve or Reply is recorded only once it reached the agent. A later one recorded
# without notified_at on an item with a conversation broke that rule, and the review list offers to send it.
SENT_BEFORE_RECORDED_SINCE = datetime(2026, 12, 11, 1, 35, 56, tzinfo=timezone.utc)
OUTDATED_PAGE = ("This page is out of date, so this was not sent to the agent and nothing was recorded. "
                 "Reload the page, then respond again.")


def check_ribbon_field(opener=urllib.request.urlopen):
    """Read reachability and reopen support from this Mac's Ribbon Field runtime."""
    try:
        with opener(urllib.request.Request(ribbon_field_address() + "api/browser/config"), timeout=1) as response:
            return response.status == 200, json.load(response).get("askReopen") is True
    except (ValueError, OSError, AttributeError):
        return False, False


class RibbonFieldReachability:
    """Whether Ribbon Field answers on this Mac, checked at most every `interval` seconds and, once known,
    refreshed in a background thread, so /api/config never waits on the check after the first one."""
    def __init__(self, check, interval=10, clock=time.monotonic):
        self.check, self.interval, self.clock = check, interval, clock
        self.capabilities, self.checked_at, self.refreshing = (True, False), None, False
        self.lock = threading.Lock()

    def _refresh(self):
        capabilities = self.check()
        if isinstance(capabilities, bool):
            capabilities = (capabilities, capabilities)
        with self.lock:
            self.capabilities, self.checked_at, self.refreshing = capabilities, self.clock(), False

    def current(self):
        return self.configuration()[0]

    def configuration(self):
        with self.lock:
            stale = self.checked_at is None or self.clock() - self.checked_at >= self.interval
            if not stale or self.refreshing:
                return self.capabilities
            if self.checked_at is not None:
                self.refreshing = True
                threading.Thread(target=self._refresh, name="ribbon-field-reachability", daemon=True).start()
                return self.capabilities
        self._refresh()
        return self.capabilities


def make_server(root, port=DEFAULT_PORT, *, public_url=None, ask_reader=None, ask_resolver=resolve_ask, ask_replier=reply_to_ask,
                message_sender=queue_message, coord_db=None, tailscale_ip_reader=read_tailscale_self_addresses,
                tailscale_ip_ttl=60, tailscale_ip_clock=time.monotonic, preferences_file=None, warm=False,
                ribbon_field_check=None, ask_reopener=reopen_ask):
    root = Path(root).resolve()
    reports, deliveries, usage, states = StatusReports(root), Deliveries(root), UsageEvents(root), DocumentStates(root)
    holds = Withholds(root)
    plan_store = PlanEdits(root)
    reading = ReadingStore(root)
    preference_file = Path(preferences_file) if preferences_file else read_preferences.preferences_path(root)
    asks = ask_reader or AskReader()
    live_coord_db = coord_db if coord_db is not None else (
        lifecycle_sync.default_coord_database() if root == inbox_directory().resolve() else None
    )
    token = secrets.token_urlsafe(32)
    public = public_address(public_url)
    policy = page_policy(public)
    # Without a check (tests and embedders), Ribbon Field is taken as reachable; a failed send still records nothing.
    ribbon_field = RibbonFieldReachability(ribbon_field_check or (lambda: True))
    tailscale_addresses = TailscaleAddressCache(tailscale_ip_reader, tailscale_ip_ttl, tailscale_ip_clock, background=warm)
    assets = StaticAssets(ASSETS)
    ask_failure_log = root / "viewer" / "ask-action-failures.jsonl"
    response_failure_log = root / "viewer" / "response-delivery-failures.jsonl"
    failure_lock = threading.Lock()

    def append_failure(log_path, entry):
        # Keep two bounded segments. Record only diagnostics, never request text, tokens or upstream messages.
        try:
            with failure_lock:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                if log_path.exists() and log_path.stat().st_size >= 256 * 1024:
                    log_path.replace(log_path.with_suffix(".jsonl.1"))
                descriptor = os.open(log_path, os.O_CREAT | os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
                with os.fdopen(descriptor, "a", encoding="utf-8") as log:
                    log.write(json.dumps(entry) + "\n")
        except OSError:
            print(f"Could not write {log_path.name}: {entry}", file=sys.stderr, flush=True)

    def record_ask_failure(ask_id, action, status, source):
        append_failure(ask_failure_log, {
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "route": {"reopen": "/api/ask-reopen", "reply": "/api/ask-reply"}.get(action, "/api/ask-resolution"),
            "ask_id": ask_id, "operation": action, "status": status, "source": source})

    def record_response_failure(route, kind, body, status, cause, *, conversation, remote, forwarding):
        """An Approve, Done, Reply or resend that did not reach the agent: which item, why, and how the page arrived.

        Called once the item and its conversation are known, so `body` names a real item. `cause` is
        `outdated_page` (the request lacked the means to send), `delivery_failed` (Ribbon Field refused or did
        not answer) or `not_forwarding` (a device the service does not send for). The user's words and Ribbon
        Field's reply are never written.
        """
        append_failure(response_failure_log, {
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "route": route, "item_kind": kind, "item": body["id"],
            "conversation": conversation, "operation": body.get("action", "message"), "status": status, "cause": cause,
            "remote": remote, "local_forwarding": forwarding})

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def log_message(self, message, *arguments):
            # Keep the service log for failures rather than continual refreshes.
            if arguments and str(arguments[1] if len(arguments) > 1 else "").startswith(("4", "5")):
                super().log_message(message, *arguments)

        def send(self, status, content, content_type="application/json", *, policy=policy, cors=False, location=None,
                 framing="DENY", readers="same-origin", tag=None):
            """`framing` and `readers` loosen only for a sandboxed document and for the helper such documents load.

            A response with a `tag` (a page asset) is revalidated by the browser instead of downloaded again.
            """
            if not isinstance(content, bytes):
                content = json.dumps(content, ensure_ascii=False).encode("utf-8")
            # Service-generated pages share Feedback. Retained and interactive documents keep their sandbox policies.
            if content_type == "text/html" and "sandbox" not in policy and FEEDBACK_SCRIPT not in content:
                content = content.replace(b"</body>", FEEDBACK_SCRIPT + b"</body>", 1)
            unchanged = tag is not None and status == 200 and tag in (self.headers.get("If-None-Match") or "")
            compressed = (not unchanged and len(content) >= COMPRESSION_MINIMUM and content_type in COMPRESSIBLE
                          and "gzip" in (self.headers.get("Accept-Encoding") or "").lower())
            if unchanged:
                status, content = 304, b""
            elif compressed:
                content = compress(content)
            self.send_response(status)
            self.send_header("Content-Type", content_type if content_type.startswith("image/") else content_type + "; charset=utf-8")
            if status != 304:
                self.send_header("Content-Length", str(len(content)))
            if compressed:
                self.send_header("Content-Encoding", "gzip")
            vary = ["Accept-Encoding"] if content_type in COMPRESSIBLE else []
            if cors and self.headers.get("Origin"):
                vary.append("Origin")
            if vary:
                self.send_header("Vary", ", ".join(vary))
            if tag is not None:
                self.send_header("ETag", tag)
            self.send_header("Cache-Control", "no-cache" if tag is not None else "no-store")
            self.send_header("Content-Security-Policy", policy)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", framing)
            self.send_header("Cross-Origin-Resource-Policy", readers)
            self.send_header("Referrer-Policy", "no-referrer")
            if readers == "cross-origin":
                self.send_header("Access-Control-Allow-Origin", "*")
            if location:
                self.send_header("Location", location)
            if cors and self.headers.get("Origin"):
                self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])
                self.send_header("Access-Control-Allow-Methods", "GET, POST")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Status-Report-Token")
            try:
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(content)
            except ConnectionError:
                self.close_connection = True         # the reader left before the answer; nothing remains to send

        def local_hosts(self):
            return {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}

        def remote(self):
            """True for a request relayed from the configured public address."""
            return bool(public) and self.headers.get("Host") == public[1]

        def same_host_tailnet(self):
            """Trust exactly one Serve-supplied client IP, never an appended or duplicate forwarding chain."""
            if not self.remote():
                return False
            entries = [entry.strip() for line in self.headers.get_all("X-Forwarded-For", []) for entry in line.split(",")]
            if len(entries) != 1:
                return False
            try:
                address = ipaddress.ip_address(entries[0])
            except ValueError:
                return False
            return address in tailscale_addresses.current()

        def local_forwarding(self):
            return not self.remote() or self.same_host_tailnet()

        def accepted_host(self):
            return self.headers.get("Host") in self.local_hosts() or self.remote()

        def base(self):
            return public[2] if self.remote() else ""

        def route(self):
            """The request path without the public prefix, whether or not the relay removed it."""
            path = urlsplit(self.path).path
            prefix = self.base()
            if prefix and (path == prefix or path.startswith(prefix + "/")):
                path = path[len(prefix):] or "/"
            return path

        def trusted_origin(self):
            origin = self.headers.get("Origin")
            return origin in {"http://" + host for host in self.local_hosts()} or (bool(public) and origin == public[0])

        def report_access(self, identifier):
            try:
                reports._manifest(identifier)
                key = response_key(reports.root, identifier)
                return secrets.compare_digest(self.headers.get("X-Status-Report-Token", ""), key)
            except (ValueError, OSError):
                return False

        def public_url(self):
            return public[0] + public[2] if public else None

        def addresses(self):
            """Link handling for the address this request arrived on."""
            port = self.server.server_port
            return review_pages.Addresses(self.base(), public, {f"http://127.0.0.1:{port}", f"http://localhost:{port}"})

        def frame_source(self, interactive, route):
            """Where the frame of an item's interactive document loads from; None when this address cannot show it."""
            if interactive["kind"] == "document":
                return f"{self.base()}{route}/interactive"
            try:
                interactive_documents.validate_address(interactive["address"], public[2] if public else "")
            except ValueError:
                return None                         # no public address, or the path belongs to the review page itself
            return public[0] + interactive["address"] if self.remote() else None

        def send_interactive_document(self, content):
            """Agent-built HTML: always under the sandbox policy, so it never has this origin, in a frame or in a tab.

            A document that does not load the bridge itself is given it, so its frame is as tall as its content
            whether or not its author remembered the script.
            """
            content = interactive_documents.with_bridge(content)
            self.send(200, content.encode("utf-8"), "text/html", policy=interactive_documents.DOCUMENT_POLICY, framing="SAMEORIGIN")

        def with_replies(self, listing):
            """Mark asks the user replied to from this page: the time of the last reply event, nothing about its words."""
            if not listing["asks"]:
                return listing
            replied = {}
            for event in usage.read():
                if event["type"] == "ask_resolution" and event.get("action") == "replied":
                    replied[str(event.get("item"))] = event["at"]
            return {**listing, "asks": [{**ask, "replied_at": replied.get(str(ask["id"]))} for ask in listing["asks"]]}

        def related_listing(self, operations, delivered, *, history=False):
            listing = dict(self.with_replies(asks.current()))
            withheld, visible = [], []
            for ask in reviewable_asks(listing):
                hold = holds.current("ask", ask["id"], version=ask_version(ask), return_at=ask.get("snoozed_until"))
                if hold:
                    withheld.append({**ask, "withheld": hold})
                elif ask.get("status", "open") == "open":
                    visible.append(ask)
            withheld_ids = {ask["id"] for ask in withheld}
            other = [ask for ask in listing.pop("history", []) if ask["id"] not in withheld_ids]
            linked = link_asks(visible + (other if history else []) + withheld, operations, delivered, self.addresses())
            boundary = len(linked) - len(withheld)
            listing["asks"], listing["withheld"] = linked[:boundary], linked[boundary:]
            if not history and listing["available"]:
                listing["history"] = [dict(ask) for ask in other if ask.get("status") in ("resolved", "withdrawn")]
            return listing, asks_by_item(listing["asks"])

        def operation_asks(self, identifier):
            operations = reports.operations()["operations"]
            operation = next((item for item in operations if item["id"] == identifier), None)
            if operation is None:
                raise StatusError("This operation has no retained reports.")
            listing, related = self.related_listing(operations, deliveries.list()["deliveries"], history=True)
            listing.pop("withheld")
            matches = related["/operations/" + identifier]
            listing["asks"] = [ask for ask in matches if ask.get("status", "open") == "open"]
            listing["history"] = [ask for ask in matches if ask.get("status", "open") != "open"]
            return operation, listing

        def plan_item(self, kind, identifier):
            """(plans of exactly this version, whether it is the latest and so may be edited)."""
            if kind == "delivery":
                record = deliveries.version(identifier)
                if record["id"] != identifier:
                    raise StatusError("This delivery has no such version.")
                return item_plans("delivery", record), record["latest"]
            if kind == "report":
                manifest = reports._manifest(identifier)
                document = reports.document(identifier)
                plans = item_plans("report", document) if document else {}
                return plans, reports.operation(manifest["operation_id"])["latest"] == identifier
            raise StatusError("Plan edits belong to a report or a delivery.")

        def plan_connection(self, kind, identifier, plans, editable):
            """What a page needs to show and save the user's plan edits; None when the version has no plan."""
            if not plans:
                return None
            try:
                record = plan_store.read(identifier)
            except StatusError:
                record = {"revision": 0, "saved_at": None, "version": None, "plans": {}, "unreadable": True}
            return {"kind": kind, "id": identifier, "editable": bool(editable), "record": record,
                    "summary": summary_lines(plans, record)}

        def review(self):
            operations, delivered = reports.operations(), deliveries.list()
            if live_coord_db is not None:
                lifecycle_sync.attach_thread_lifecycle(operations["operations"], delivered["deliveries"], db_path=live_coord_db)
                try:
                    settled = lifecycle_sync.reconcile_inbox(
                        root, db_path=live_coord_db, apply=True,
                        listing=(reports, deliveries, operations["operations"], delivered["deliveries"]))["count"]
                except Exception:
                    settled = 0
                if settled:                          # items were just closed: show them as they now stand
                    operations, delivered = reports.operations(), deliveries.list()
                    lifecycle_sync.attach_thread_lifecycle(operations["operations"], delivered["deliveries"], db_path=live_coord_db)
            listing, related = self.related_listing(operations["operations"], delivered["deliveries"])
            for item in [*operations["operations"], *delivered["deliveries"]]:
                path = "/deliveries/" + item["series"] if "series" in item else "/operations/" + item["id"]
                item["open_asks"] = [{"id": ask["id"], "title": ask["title"]} for ask in related[path]]
                item["ask_count"] = len(item["open_asks"]) if listing["available"] else None
            for kind, entries in (("report", operations["operations"]), ("delivery", delivered["deliveries"])):
                for item in entries:
                    item["response_unsent"] = self.unsent(kind, item)
            for delivery in delivered["deliveries"]:
                # The queue carries counts. The full delivery page carries the plan rows.
                delivery.pop("plan_diff", None)
                delivery.pop("plan_diffs", None)
                delivery.pop("document_state")       # the list needs no document data; agents read it with read_responses.py
            for operation in operations["operations"]:
                if operation["ask_count"] and operation.get("impact") == "medium":
                    operation["impact"] = "high"
                operation["version_count"] = len(operation.pop("versions"))
            try:
                summaries = reading.summaries()
            except sqlite3.Error:
                summaries = None
            if summaries is not None:
                for kind, entries, key in (
                    ("report", operations["operations"], "latest"),
                    ("delivery", delivered["deliveries"], "id"),
                    ("ask", listing["asks"] + listing.get("history", []) + listing["withheld"], "id"),
                ):
                    for item in entries:
                        item["reading"] = summaries.get((kind, str(item[key])), EMPTY_READING)
            withheld = {"asks": listing.pop("withheld")}
            active = {}
            for kind, entries in (("operations", operations["operations"]), ("deliveries", delivered["deliveries"])):
                active[kind] = [item for item in entries if not item["withheld"]]
                withheld[kind] = [item for item in entries if item["withheld"]]
            return {**active, "asks": listing, "withheld": withheld, "assets": assets.version(name[1:] for name in FILES),
                    "unreadable": operations["unreadable"] + delivered["unreadable"], "public_url": self.public_url()}

        def release_withheld(self, kind, identifier):
            if kind == "ask":
                if type(identifier) is not int or not 0 < identifier < 10**18:
                    raise StatusError("Choose a Ribbon Field ask number.")
                listing = asks.current()
                if not listing["available"]:
                    raise OSError("Ribbon Field asks could not be read.")
                ask = next((entry for entry in reviewable_asks(listing) if entry["id"] == identifier), None)
                if ask is None:
                    raise ResponseConflict("This ask has already moved. Refresh the page.")
                holds.clear(kind, identifier, version=ask_version(ask))
                return
            if kind == "operation":
                reports._latest_operation(identifier)
                manifest = reports._manifest(identifier)
            elif kind == "delivery":
                record = deliveries.version(identifier)
                if record["id"] != identifier or not record["latest"]:
                    raise ResponseConflict("A newer delivery has arrived. Refresh the page.")
                manifest = deliveries.manifest(identifier)
            else:
                raise StatusError("Choose a report, delivery or ask to release.")
            holds.clear(kind, identifier, initial=manifest.get("initial_withhold"))

        def delivery_step(self, kind, body):
            """The step that puts Approve, Done or Reply in the agent's conversation before the response is written.

            With `message`, the service sends it over this Mac's loopback interface. With `sent_request`, a page
            states the Ribbon Field request it already queued through its own pairing.
            Either way the response is written with `notified_at` in the same write, or not at all.

            An Approve or Reply with neither, on an item that has a conversation, is refused: it comes from a page
            running earlier code, and recording it would close the item with the agent never told. Close and
            Not now notify no one, and an item without a conversation is recorded for the agent's next check.
            """
            route = "/api/delivery-response" if kind == "delivery" else "/api/operation-triage"
            forwarding = self.local_forwarding()

            def failed(status, cause, conversation):
                record_response_failure(route, kind, body, status, cause, conversation=conversation,
                                        remote=self.remote(), forwarding=forwarding)

            if "message" in body and "sent_request" in body:
                raise ValueError("Send the message or name the Ribbon Field request that carried it, not both.")
            if "message" not in body and "sent_request" not in body:
                if body["action"] not in SENT_ACTIONS:
                    return None
                try:
                    conversation = self.conversation(kind, body["id"])
                except ValueError:
                    return None
                failed(409, "outdated_page", conversation)
                raise UnsentResponse(OUTDATED_PAGE)
            if body["action"] not in {"accept", "hold", "absorb"}:
                raise ValueError("Only Approve, Done and Reply are sent to the agent.")
            conversation = self.conversation(kind, body["id"])
            if "sent_request" in body:
                # Accepted on every address: Ribbon Field already has the message, so refusing the record here
                # would leave the item open and invite a second copy.
                if not isinstance(body["sent_request"], str) or not SENT_REQUEST.fullmatch(body["sent_request"]):
                    raise ValueError("Name the Ribbon Field request that carried this response.")
                return lambda: None                      # this browser's pairing already queued it
            if not forwarding:
                failed(403, "not_forwarding", conversation)
                raise PermissionError("On another device, Approve, Done and Reply are sent through this browser's Ribbon Field pairing.")
            message = body["message"]

            def deliver():
                try:
                    message_sender(conversation, message)
                except (ValueError, OSError) as error:
                    failed(502, "delivery_failed", conversation)
                    if isinstance(error, OSError):
                        raise DeliveryFailure("Could not reach Ribbon Field on this Mac.") from error
                    raise DeliveryFailure(str(error)) from error
            return deliver

        def unsent(self, kind, item):
            """True for a standing Approve or Reply recorded since the service sends first, with a conversation and no receipt.

            `item` is a review-list record. The agent's next version supersedes the response, so only a response
            on the latest version counts: a message now would name a version the agent has already replaced.
            """
            response = item.get("triage") if kind == "report" else item.get("response")
            if not response or response.get("type") not in ("accepted", "waiting") or response.get("notified_at"):
                return False
            if kind == "report":
                linked, latest = bool(item["origin"].get("thread_id")), item["latest"]
            else:
                linked, latest = (item.get("thread") or "").startswith("agentcoord://thread/"), item["version"]
            try:
                recent = datetime.fromisoformat(response["at"]) >= SENT_BEFORE_RECORDED_SINCE
            except (ValueError, TypeError, KeyError):
                return False
            return linked and recent and response.get("version") == latest

        def conversation(self, kind, identifier):
            """The Ribbon Field conversation of the agent behind an item: an operation's latest publisher, a delivery's thread."""
            if kind == "report":
                manifest = reports._manifest(identifier)
                latest = reports._manifest(reports.operation(manifest["operation_id"])["latest"])
                session = latest["origin"].get("thread_id") or manifest["origin"].get("thread_id")
            elif kind == "delivery":
                thread = self.delivery_version(identifier).get("thread") or ""
                session = thread.removeprefix("agentcoord://thread/") if thread.startswith("agentcoord://thread/") else None
            else:
                raise ValueError("Messages go to a report's or a delivery's conversation.")
            if not session:
                raise ValueError("This item has no Ribbon Field conversation to send to.")
            return session

        def report_page(self, identifier, *, sheet=False):
            manifest = reports._manifest(identifier)
            document = reports.document(identifier)
            if document is None:
                _, listing = self.operation_asks(manifest["operation_id"])
                links = review_pages.related_ask_links(self.base(), listing["asks"] + listing["history"], legacy=sheet)
                return reports.content(identifier) + links, REPORT_CSP          # retained HTML only: never run its scripts
            from build_status import render
            base, operation = self.base(), reports.operation(manifest["operation_id"])
            fields, interactive = document.get("response_fields"), manifest["interactive"]
            latest = operation["latest"] == identifier
            # `item` is the operation as the review list gives it, so this page responds with the same controls.
            configuration = {"report": identifier, "operation": operation["id"], "latest": latest,
                             "item": {**{key: value for key, value in operation.items() if key != "versions"},
                                      "kind": "operation", "version_count": len(operation["versions"]),
                                      "response_unsent": self.unsent("report", operation)} if latest else None,
                             "public_url": self.public_url()}
            try:
                session = self.conversation("report", identifier)
            except ValueError:
                session = None
            if session:
                # What a selection message needs: where it goes, and which report and version it is about.
                number = len(operation["versions"]) - [v["id"] for v in operation["versions"]].index(identifier)
                configuration["conversation"] = {"session": session, "link": "agentcoord://thread/" + session,
                                                 "title": manifest["title"], "version": number}
            plans = self.plan_connection("report", identifier, item_plans("report", document), latest)
            if plans:
                configuration["plan_edits"] = plans
            if fields:
                configuration["responses"] = {"fields": fields, "connection": {
                    "id": identifier, "url": f"{base}/api/report-responses/{identifier}",
                    "token": response_key(reports.root, identifier, create=True)}}
            embedded = ""
            if interactive:
                configuration["embedded"] = {"kind": "report", "item": identifier, "latest": latest, "public_url": self.public_url()}
                embedded = review_pages.interactive_section(
                    interactive, self.frame_source(interactive, "/reports/" + identifier), manifest["title"],
                    f"{self.public_url()}/reports/{identifier}" if public else None, "report")
            scripts = (("controls.js", "reading.js") + (("responses.js", "report.js") if fields else ()) + ("asks.js", "report_page.js", "selection_messages.js")
                       + (("embedded_host.js",) if interactive else ()) + (("plan_edits.js",) if plans else ()))
            # Earlier versions, newest first, give the measures their trend and their value last time.
            later = [version["id"] for version in operation["versions"]]
            previous = [earlier for earlier in (reports.document(version) for version in later[later.index(identifier) + 1:][:20])
                        if earlier is not None]
            meta = {key: operation.get(key) for key in ("domain", "work_type", "impact", "impact_note", "deadline", "total_minutes")}
            return render(document, previous=previous, page={"base": base, "scripts": scripts, "configuration": configuration,
                                          "meta": meta, "sheet": sheet,
                                          "navigation": review_pages.report_navigation(base, operation, identifier),
                                          "after_current_work": review_pages.OPERATION_ASKS, "after_responses": embedded,
                                          "resolve": lambda target: self.addresses().internal(target, identifier)}), policy

        def delivery_page(self, record, *, sheet=False):
            record["response_unsent"] = self.unsent("delivery", record)
            interactive, embedded = record["interactive"], ""
            if interactive:
                embedded = review_pages.interactive_section(
                    interactive, self.frame_source(interactive, "/reports/" + record["id"] if False else "/deliveries/" + record["id"]), record["title"],
                    self.public_url() + review_pages.delivery_route(record["series"], record["id"], record["latest"]) if public else None,
                    "delivery")
            _, related = self.related_listing([], [record], history=True)
            links = review_pages.related_ask_links(self.base(), related["/deliveries/" + record["series"]])
            plans = self.plan_connection("delivery", record["id"], item_plans("delivery", record), record["latest"])
            return review_pages.delivery_page(self.addresses(), record, deliveries.document(record["id"]), embedded,
                                              self.public_url(), sheet=sheet, ask_links=links, plan_edits=plans)

        def delivery_version(self, identifier):
            """The version a delivery address shows: the latest of the series it names, or the one ?version= names.

            A series continued with --replaces has the identifier of its first version, so that identifier alone
            names the delivery as it now stands; an earlier version is always addressed with ?version=.
            """
            query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
            record, wanted = deliveries.record(identifier), query.get("version", [None])[0]
            if wanted is None:
                return record
            version = deliveries.version(wanted)
            if version["id"] != wanted or version["series"] != record["series"]:
                raise StatusError("This delivery has no such version.")
            return version

        def embedded_page(self):
            """The page frame around another application on this host, named by ?address= and optionally ?from=<item>."""
            query = parse_qs(urlsplit(self.path).query)
            address, origin = query.get("address", [""])[0], query.get("from", [""])[0]
            try:
                interactive_documents.validate_address(address, public[2] if public else None)
            except ValueError as error:
                raise StatusError("This address cannot be shown inside the review page.") from error
            back = item = None                       # the report or delivery version the reader came from, when ?from= names one
            try:
                record = deliveries.version(origin)
                if record["id"] == origin:
                    back = (review_pages.delivery_route(record["series"], origin, record["latest"]), record["title"])
                    item = ("delivery", origin, record["latest"], record["interactive"])
            except StatusError:
                pass
            if back is None:
                try:
                    manifest = reports._manifest(origin)
                    back = ("/reports/" + origin, manifest["title"])
                    item = ("report", origin, reports.operation(manifest["operation_id"])["latest"] == origin, manifest["interactive"])
                except StatusError:
                    pass
            # The application keeps the item's saved state only when it is that item's own interactive document.
            owner = item[:3] if item and item[3] == {"kind": "address", "address": address} else None
            elsewhere = f"{self.public_url()}/embedded?address={address}" + (f"&from={origin}" if back else "") if public else None
            return review_pages.embedded_page(self.base(), address, public[0] + address if self.remote() else None, back, elsewhere,
                                              self.public_url(), owner)

        def document_state_item(self, kind, identifier):
            """(state key, whether this version may save) for the item a document state request names."""
            if kind == "delivery":
                record = deliveries.version(identifier)
                if record["id"] != identifier or not record["interactive"]:
                    raise StatusError("This delivery version has no interactive document.")
                return record["series"], record["latest"]
            if kind == "report":
                manifest = reports._manifest(identifier)
                if not manifest["interactive"]:
                    raise StatusError("This report has no interactive document.")
                return manifest["operation_id"], reports.operation(manifest["operation_id"])["latest"] == identifier
            raise StatusError("Document state belongs to a delivery or a report.")

        def do_OPTIONS(self):
            path = self.route()
            if not self.accepted_host() or not path.startswith("/api/report-responses/"):
                self.send(403, {"error": "This action does not support cross-origin access."})
                return
            try:
                reports._manifest(path.removeprefix("/api/report-responses/"))
            except StatusError:
                self.send(404, {"error": "This report is unavailable."}, cors=True)
                return
            self.send(204, b"", cors=True)

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if not self.accepted_host():
                self.send(403, {"error": "Use the Status address configured for this machine."})
                return
            path, base = self.route(), self.base()
            cors = path.startswith("/api/report-responses/")
            try:
                if path == "/":
                    if base and urlsplit(self.path).path == base:      # relative links need the trailing slash
                        self.send(308, b"", "text/plain", location=base + "/")
                        return
                    self.send(200, review_pages.review_page(base).encode("utf-8"), "text/html")
                elif path == "/manifest.webmanifest":
                    self.send(200, {"id":base+"/","name":"Status","short_name":"Status","start_url":base+"/",
                                   "scope":base+"/","display":"standalone","background_color":"#f6f5f1","theme_color":"#f6f5f1",
                                   "icons":[{"src":f"{base}/icon-{size}.png","sizes":f"{size}x{size}","type":"image/png"}
                                            for size in (180,512)]}, "application/manifest+json")
                elif path in ("/notifications.js","/notification-worker.js"):
                    self.send(200,(DIRECTORY_SKILL / "assets" / path[1:]).read_bytes(),"text/javascript")
                elif path == "/preferences":
                    page = (ASSETS / "preferences.html").read_text().replace("{{base}}", review_pages.escape(base))
                    self.send(200, page.encode("utf-8"), "text/html")
                elif path == "/api/preferences":
                    self.send(200, read_preferences.read_store(preference_file))
                elif path == "/api/preference-scopes":
                    projects = set()
                    for entry in reports.list()["reports"]:
                        origin = entry["origin"]
                        projects.update((origin.get("operation"), Path(origin.get("workspace") or "").name))
                    for entry in deliveries.list()["deliveries"]:
                        projects.update((entry.get("key"), Path(entry["origin"].get("workspace") or "").name))
                    self.send(200, {"domains": read_preferences.DOMAINS,
                                    "projects": sorted(key for key in projects if key and read_preferences.PROJECT_KEY.fullmatch(key))})
                elif path in FILES:
                    content, tag = assets.read(path[1:])
                    self.send(200, content, FILES[path], tag=tag,
                              readers="cross-origin" if path == DOCUMENT_HELPER else "same-origin")
                elif path in {"/health", "/api/health"}:
                    self.send(200, {"service": SERVICE, "version": VERSION, "inbox": str(reports.root), "public_url": self.public_url()})
                elif path == "/api/config":
                    local = self.local_forwarding()
                    reachable, can_reopen = ribbon_field.configuration()
                    self.send(200, {"token": token, "local_forwarding": local,
                                    "ribbon_field_reachable": reachable, "ask_reopen": local and can_reopen})
                elif path == "/api/review":
                    if "fresh=asks" in urlsplit(self.path).query:
                        asks.invalidate()
                    self.send(200, self.review())
                elif path == "/api/reports":
                    self.send(200, reports.list())
                elif path.startswith("/api/operations/") and path.endswith("/latest"):
                    # What an open report polls to switch to a new version as soon as it is published.
                    operation = reports.operation(path.removeprefix("/api/operations/").removesuffix("/latest"))
                    self.send(200, {"latest": operation["latest"], "version_count": len(operation["versions"])})
                elif path.startswith("/api/operations/"):
                    if "fresh=asks" in urlsplit(self.path).query:
                        asks.invalidate()
                    operation, listing = self.operation_asks(path.removeprefix("/api/operations/"))
                    self.send(200, {"operation": operation, "asks": listing, "public_url": self.public_url()})
                elif path.startswith("/api/plan-edits/"):
                    kind, _, identifier = path.removeprefix("/api/plan-edits/").partition("/")
                    plans, editable = self.plan_item(kind, identifier)
                    self.send(200, self.plan_connection(kind, identifier, plans, editable) or
                              {"kind": kind, "id": identifier, "editable": False, "record": None})
                elif path.startswith("/api/document-state/"):
                    kind, _, identifier = path.removeprefix("/api/document-state/").partition("/")
                    self.send(200, states.read(self.document_state_item(kind, identifier)[0]))
                elif path.startswith("/api/reading/"):
                    kind, _, item = path.removeprefix("/api/reading/").partition("/")
                    self.send(200, reading.summary(kind, item))
                elif path.startswith("/api/responses/"):
                    identifier = path.removeprefix("/api/responses/")
                    self.send(200, {**reports.responses(identifier), "reading": reading.summary("report", identifier)})
                elif cors:
                    identifier = path.removeprefix("/api/report-responses/")
                    if not self.report_access(identifier):
                        self.send(403, {"error": "This page does not have access to this report's responses."}, cors=True)
                        return
                    self.send(200, reports.responses(identifier), cors=True)
                elif path.startswith("/reports/"):
                    identifier, _, rest = path.removeprefix("/reports/").partition("/")
                    if (not rest and not (root/"reports"/identifier).is_dir() and
                            (root/"deliveries"/identifier).is_dir() and deliveries.manifest(identifier)):
                        self.send(302,b"","text/plain",location=base+"/deliveries/"+identifier)
                        return
                    if rest == "interactive":
                        self.send_interactive_document(reports.interactive_document(identifier))
                    elif rest:
                        raise StatusError("This page does not exist.")
                    else:
                        is_sheet = parse_qs(urlsplit(self.path).query).get("sheet") == ["1"]
                        content, report_policy = self.report_page(identifier, sheet=is_sheet)
                        effective_policy = sheet_policy(report_policy, public) if is_sheet else report_policy
                        self.send(200, content.encode("utf-8"), "text/html", policy=effective_policy,
                                  framing="SAMEORIGIN" if is_sheet else "DENY")
                elif path.startswith("/operations/"):
                    operation = reports.operation(path.removeprefix("/operations/"))
                    query = urlsplit(self.path).query           # ?sheet=1 survives, so a linked operation opens in the inspector
                    self.send(302, b"", "text/plain", location=f"{base}/reports/{operation['latest']}" + (f"?{query}" if query else ""))
                elif path.startswith("/deliveries/"):
                    parts = path.removeprefix("/deliveries/").split("/")
                    is_sheet = False
                    if len(parts) == 1:
                        is_sheet = parse_qs(urlsplit(self.path).query).get("sheet") == ["1"]
                        page = self.delivery_page(self.delivery_version(parts[0]), sheet=is_sheet)
                    elif len(parts) == 2 and parts[1] == "interactive":      # retained files belong to exactly one version
                        self.send_interactive_document(deliveries.interactive_document(deliveries.version(parts[0])["id"]))
                        return
                    elif len(parts) == 3 and parts[1] == "attachments" and parts[2].isdecimal():
                        record = deliveries.version(parts[0])
                        page = review_pages.attachment_page(self.addresses(), record, *deliveries.attachment(record["id"], int(parts[2])))
                    else:
                        raise StatusError("This page does not exist.")
                    self.send(200, page.encode("utf-8"), "text/html",
                              policy=sheet_policy(policy, public) if is_sheet else policy,
                              framing="SAMEORIGIN" if is_sheet else "DENY")
                elif path == "/embedded":
                    self.send(200, self.embedded_page().encode("utf-8"), "text/html")
                else:
                    self.send(404, {"error": "This page does not exist."})
            except StatusError as error:
                self.send(404, {"error": str(error)}, cors=cors)
            except (OSError, sqlite3.Error):
                self.send(503, {"error": "Status storage is unavailable. Try Refresh."}, cors=cors)

        def do_POST(self):
            path = self.route()
            cors = path.startswith("/api/report-responses/")
            identifier = path.removeprefix("/api/report-responses/") if cors else None
            authorized = self.report_access(identifier) if cors else (
                self.trusted_origin() and secrets.compare_digest(self.headers.get("X-Status-Token", ""), token))
            if not self.accepted_host() or not authorized:
                self.send(403, {"error": "Refresh the Status page before changing anything."}, cors=cors)
                return
            if not cors and path not in POSTS:
                self.send(404, {"error": "This action does not exist."})
                return
            required, optional, maximum = ({"revision", "values"}, set(), 4 * 1024 * 1024) if cors else POSTS[path]
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= maximum or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                    raise ValueError("Expected a JSON request within the size limit.")
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict) or not required <= body.keys() or body.keys() - required - optional:
                    raise ValueError("Provide the expected action fields.")
                if cors or path == "/api/responses":
                    self.send(200, reports.save_responses(identifier if cors else body["id"], body["values"], body["revision"]), cors=cors)
                elif path == "/api/reading":
                    reading.record(body["kind"], body["id"], body["view"], body["active_ms"], body.get("decision"))
                    self.send(200, {"recorded": True})
                elif path == "/api/preferences":
                    self.send(200, read_preferences.change_preference(preference_file, body))
                elif path == "/api/dismiss":
                    self.send(200, reports.dismiss(body["id"], body["dismissed"]))
                elif path == "/api/operation-triage":
                    operation = reports.triage(body["id"], body["action"], choice=body.get("choice"),
                                               snooze_until=body.get("snooze_until"), note=body.get("note"),
                                               reason=body.get("reason"), deliver=self.delivery_step("report", body))
                    usage.record("response", item_kind="operation", item=operation["latest"], action=body["action"], remote=self.remote())
                    self.send(200, operation)
                elif path == "/api/response-receipt":
                    # The page reports that it delivered the standing response to the agent's conversation.
                    if body["kind"] == "delivery":
                        record = deliveries.notified(body["id"])
                        record.pop("document_state")
                    elif body["kind"] == "report":
                        record = reports.notified(body["id"])
                    else:
                        raise ValueError("A receipt names a report or a delivery.")
                    self.send(200, record)
                elif path == "/api/item-mark":
                    rating, saved = body.get("rating"), body.get("saved")
                    if rating not in (None, "liked", "disliked", "none") or (rating is None and saved is None):
                        raise ValueError("Mark an item liked, disliked or none, or saved true or false.")
                    marks = {"rating": None if rating in (None, "none") else rating, "clear_rating": rating == "none",
                             "saved": saved, "note": body.get("note")}
                    if body["kind"] == "delivery":
                        record = deliveries.mark(body["id"], **marks)
                        record.pop("document_state")
                        item_kind, item = "delivery", record["id"]
                    elif body["kind"] == "report":
                        record = reports.mark(body["id"], **marks)
                        item_kind, item = "operation", record["latest"]
                    else:
                        raise ValueError("A mark belongs to a report or a delivery.")
                    action = {"liked": "liked", "disliked": "disliked", "none": "rating_cleared"}.get(rating) or ("saved" if saved else "unsaved")
                    usage.record("mark", item_kind=item_kind, item=item, action=action, remote=self.remote())
                    self.send(200, record)
                elif path == "/api/withhold-release":
                    self.release_withheld(body["kind"], body["id"])
                    self.send(200, {"released": True})
                elif path == "/api/ask-reply":
                    if not self.local_forwarding():
                        raise PermissionError("On another device, replies require this browser's Ribbon Field pairing.")
                    ask_id = body["id"]
                    if type(ask_id) is not int or not 0 < ask_id < 10**18:
                        raise ValueError("Choose an ask to reply to.")
                    try:
                        ask = next((entry for entry in reviewable_asks(asks.current()) if entry["id"] == ask_id), None)
                        if ask is None:
                            raise ValueError("This ask is no longer open. Refresh the page.")
                        options = {"request_id": body["requestId"]} if "requestId" in body else {}
                        result = ask_replier(ask, body["text"], **options)
                    except AskOwnerChanged as error:
                        record_ask_failure(ask_id, "reply", 409, "loopback")
                        self.send(409, {"error": str(error)})
                        return
                    except (ValueError, OSError) as error:
                        record_ask_failure(ask_id, "reply", getattr(error.__cause__, "code", 400), "loopback")
                        raise
                    finally:
                        asks.invalidate()
                    self.send(200, result)
                elif path == "/api/item-message":
                    if not self.local_forwarding():
                        raise PermissionError("On another device, messages require this browser's Ribbon Field pairing.")
                    conversation = self.conversation(body["kind"], body["id"])
                    try:
                        self.send(200, message_sender(conversation, body["message"]))
                    except (ValueError, OSError):
                        record_response_failure(path, body["kind"], body, 400, "delivery_failed", conversation=conversation,
                                                remote=self.remote(), forwarding=True)
                        raise
                elif path == "/api/ask-resolution":
                    if not self.local_forwarding():
                        raise PermissionError("On another device, answers require this browser's Ribbon Field pairing.")
                    try:
                        options = {"role_expected": True} if body.get("roleExpected") is True else {}
                        result = ask_resolver(body["id"], body["body"], snooze=body.get("snooze") is True, **options)
                    except (ValueError, OSError) as error:
                        dismiss = isinstance(body["body"], dict) and body["body"].get("resolution") == "dismissed"
                        ask_id = body["id"] if type(body["id"]) is int else None
                        cause = error.__cause__
                        status = cause.code if isinstance(cause, urllib.error.HTTPError) else 0 if cause or isinstance(error, OSError) else 400
                        record_ask_failure(ask_id, "dismiss" if dismiss else "resolve", status, "loopback")
                        raise
                    if type(body["id"]) is int and 0 < body["id"] < 10**18:
                        holds.settle_ask(body["id"])
                    asks.invalidate()
                    self.send(200, result)
                elif path == "/api/ask-reopen":
                    if not self.local_forwarding():
                        raise PermissionError("On another device, reopening asks requires this browser's Ribbon Field pairing.")
                    ask_id = body["id"]
                    if type(ask_id) is not int or not 0 < ask_id < 10**18:
                        raise ValueError("Choose an ask to reopen.")
                    try:
                        options = {"role_expected": True} if body.get("roleExpected") is True else {}
                        result = ask_reopener(ask_id, **options)
                    except AskReopenError as error:
                        record_ask_failure(ask_id, "reopen", error.status, "loopback")
                        self.send(error.status, {"error": str(error)})
                    else:
                        asks.invalidate()
                        self.send(200, result)
                elif path == "/api/ask-action-failure":
                    ask_id, action, status, source = (body[key] for key in ("id", "action", "status", "source"))
                    if (type(ask_id) is not int or not 0 < ask_id < 10**18 or action not in ("dismiss", "reopen", "reply", "resolve")
                            or type(status) is not int or not (status == 0 or 400 <= status <= 599)
                            or source not in ("paired-browser", "status-connection")):
                        raise ValueError("Invalid ask action failure.")
                    record_ask_failure(ask_id, action, status, source)
                    self.send(200, {"recorded": True})
                elif path == "/api/delivery-response":
                    record = deliveries.respond(body["id"], body["action"], choice=body.get("choice"), note=body.get("note"),
                                                snooze_until=body.get("snooze_until"), reason=body.get("reason"),
                                                deliver=self.delivery_step("delivery", body))
                    if body["action"] != "read":
                        usage.record("response", item_kind="delivery", item=body["id"], action=body["action"], remote=self.remote())
                    record.pop("document_state")
                    self.send(200, record)
                elif path == "/api/plan-edits":
                    plans, editable = self.plan_item(body["kind"], body["id"])
                    if not editable:
                        raise ResponseConflict("Only the latest version's plan can be edited. Open the latest version.")
                    record = plan_store.save(body["id"], plans, body["plans"], body["revision"])
                    usage.record("plan_edit", item_kind="delivery" if body["kind"] == "delivery" else "operation", item=body["id"],
                                 remote=self.remote())
                    self.send(200, self.plan_connection(body["kind"], body["id"], plans, True))
                elif path == "/api/document-state":
                    key, latest = self.document_state_item(body["kind"], body["id"])
                    if not latest:
                        raise ResponseConflict("Only the interactive document of the latest version saves state.")
                    saved = states.save(key, body["state"], body["id"])
                    self.send(200, {name: saved[name] for name in ("saved_at", "revision", "version")})
                else:
                    opened = None
                    if body["type"] not in {"page_open", "item_open", "ask_resolution", "item_message"}:
                        raise ValueError("Pages report page_open, item_open, ask_resolution and item_message events only.")
                    if body["type"] == "item_message" and body.get("action") not in ("explain", "question"):
                        raise ValueError("A message about a selection is an explain or a question; its words are never recorded.")
                    if body["type"] == "item_open" and body.get("action") not in (None, INTERACTIVE_OPEN):
                        raise ValueError("An item is opened, or its interactive document is.")
                    if body["type"] == "item_open" and body.get("item_kind") == "operation" and not body.get("action"):
                        opened = reports.mark_opened(body.get("item"))
                    usage.record(body["type"], view=body.get("view"), item_kind=body.get("item_kind"), item=body.get("item"),
                                 action=body.get("action"), narrow=body.get("narrow"), remote=self.remote())
                    if body["type"] == "ask_resolution" and body["action"] not in ("replied", "reopened"):
                        # Paired browsers resolve at Ribbon Field. Retire the Status hold after its receipt arrives.
                        holds.settle_ask(int(body["item"]))
                    self.send(200, {"recorded": True, "opened": opened})
            except DeliveryFailure as error:
                self.send(502, {"error": f"Not sent to the agent, and nothing was recorded: {error}"}, cors=cors)
            except (ResponseConflict, UnsentResponse) as error:
                self.send(409, {"error": str(error)}, cors=cors)
            except PermissionError as error:
                self.send(403, {"error": str(error)}, cors=cors)
            except RecursionError:
                self.send(400, {"error": "The request is nested too deeply."}, cors=cors)
            except (ValueError, UnicodeError) as error:
                self.send(400, {"error": str(error)}, cors=cors)
            except (OSError, sqlite3.Error):
                self.send(503, {"error": "The change could not be saved. Try again."}, cors=cors)

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.ask_reader = asks
    if warm:
        tailscale_addresses.warm()

        def warm_caches():
            """Read every version and the asks once at start, so the first page load after a restart is not the slow one."""
            try:
                ribbon_field.current()
                reports.operations(), deliveries.list(), asks.current()
            except Exception:
                pass
        threading.Thread(target=warm_caches, name="status-cache-warming", daemon=True).start()
    return server


def inspect_service(root, port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as response:
            value = json.load(response)
    except urllib.error.HTTPError as error:
        raise ValueError(f"Port {port} belongs to another service; select a different --port.") from error
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        return False
    except (ValueError, UnicodeError) as error:
        raise ValueError(f"Port {port} does not contain a Status service.") from error
    if value.get("service") != SERVICE or value.get("inbox") != str(root):
        raise ValueError(f"Port {port} belongs to another service or inbox; select a different --port.")
    if value.get("version", 1) < VERSION:
        raise ValueError("The running Status service is an earlier version. Run install for its login service, or restart its serve process.")
    return True


def wait_for_service(root, port, process=None):
    for _ in range(40):
        if inspect_service(root, port):
            return
        if process is not None and process.poll() is not None:
            break
        time.sleep(.1)
    raise ValueError(f"The Status service did not start. Check {root / 'viewer/service.log'}.")


def saved_public_url(root):
    """The public address recorded by the last install or serve, used to print links other devices can open."""
    try:
        value = json.loads((Path(root) / "viewer/configuration.json").read_text(encoding="utf-8")).get("public_url")
        return value if isinstance(value, str) and public_address(value) else None
    except (OSError, ValueError, AttributeError):
        return None


def save_public_url(root, public_url):
    runtime = Path(root) / "viewer"
    runtime.mkdir(parents=True, exist_ok=True)
    temporary = runtime / "configuration.pending"
    temporary.write_text(json.dumps({"public_url": public_url}) + "\n", encoding="utf-8")
    temporary.replace(runtime / "configuration.json")


def service_arguments(root, port, public_url=None):
    return ([sys.executable, "-B", str(Path(__file__).resolve()), "serve", "--inbox", str(root), "--port", str(port)]
            + (["--public-url", public_url] if public_url else []))


def start(root, port, public_url=None):
    if inspect_service(root, port):
        return
    runtime = root / "viewer"
    runtime.mkdir(parents=True, exist_ok=True)
    with (runtime / "service.log").open("ab") as log:
        process = subprocess.Popen(service_arguments(root, port, public_url), stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=log, start_new_session=True, cwd=str(root))
    wait_for_service(root, port, process)


def install(root, port, public_url=None):
    import plistlib

    if sys.platform != "darwin":
        raise ValueError("Login startup installation is available on macOS. Use start or serve on this system.")
    runtime = root / "viewer"
    runtime.mkdir(parents=True, exist_ok=True)
    destination = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
    arguments = service_arguments(root, port, public_url)
    arguments[0] = install_runtime()
    configuration = {"Label": LABEL, "ProgramArguments": arguments,
                     "RunAtLoad": True, "KeepAlive": True, "WorkingDirectory": str(root),
                     "ProcessType": "Interactive",       # other types have their disk reads slowed by launchd
                     "StandardOutPath": str(runtime / "service.log"), "StandardErrorPath": str(runtime / "service.log")}
    service = f"gui/{os.getuid()}/{LABEL}"
    loaded = subprocess.run(["launchctl", "print", service], capture_output=True).returncode == 0
    if destination.exists():
        previous = plistlib.loads(destination.read_bytes())
        if previous.get("Label") != LABEL or "status_server.py" not in " ".join(previous.get("ProgramArguments", [])):
            raise ValueError("The startup file belongs to another service.")
        if loaded and previous == configuration:
            subprocess.run(["launchctl", "kickstart", "-k", service], check=True, capture_output=True)
            wait_for_restart(root, port)
            return
    if not loaded:
        try:
            occupied = inspect_service(root, port)
        except ValueError:
            occupied = True
        if occupied:
            raise ValueError("A manually started Status service is using this port. Stop that service before installing login startup.")
    if loaded:
        subprocess.run(["launchctl", "bootout", service], check=True, capture_output=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(".pending")
    temporary.write_bytes(plistlib.dumps(configuration))
    temporary.chmod(0o600)
    temporary.replace(destination)
    for attempt in range(20):                    # bootout returns before the previous instance has fully left
        result = subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(destination)], capture_output=True)
        if result.returncode == 0:
            break
        time.sleep(.25)
    else:
        raise ValueError("launchctl could not load the Status service: " + result.stderr.decode(errors="replace").strip())
    wait_for_restart(root, port)


def wait_for_restart(root, port):
    """Wait for the reloaded service, tolerating the previous version answering briefly."""
    for _ in range(60):
        try:
            if inspect_service(root, port):
                return
        except ValueError:
            pass
        time.sleep(.1)
    try:
        if inspect_service(root, port):
            return
    except ValueError:
        pass
    raise ValueError(f"The login service was loaded, but port {port} does not answer as the current Status service. "
                     f"An earlier Status process may still hold the port: find it with "
                     f"'lsof -nP -iTCP:{port} -sTCP:LISTEN', confirm it is status_server.py for this inbox, and stop that "
                     f"process; the login service then starts by itself. Log: {root / 'viewer/service.log'}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("serve", "start", "install"), help="Run in this terminal, start detached, or install macOS login startup")
    parser.add_argument("--inbox", type=Path, default=inbox_directory())
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--public-url", help="HTTPS address another device uses for this page through an authorized relay, "
                        "such as a Tailscale serve path. install keeps the previously recorded address when omitted.")
    arguments = parser.parse_args()
    root = arguments.inbox.expanduser().resolve()
    if not 0 <= arguments.port <= 65535 or (arguments.command != "serve" and arguments.port == 0):
        parser.error("Choose a port from 1 to 65535 (serve also accepts 0 for testing).")
    try:
        public_url = arguments.public_url.rstrip("/") if arguments.public_url else None
        public_address(public_url)
        if arguments.command == "serve":
            with make_server(root, arguments.port, public_url=public_url, warm=True,
                             ribbon_field_check=check_ribbon_field) as server:
                print(f"http://127.0.0.1:{server.server_port}/", flush=True)
                stop = None
                if public_url and root == inbox_directory().resolve():
                    store = NotificationStore(default_state_home(), "https://" + urlsplit(public_url).hostname + ":8447")
                    monitor = StatusNotificationMonitor(root, public_url, server.ask_reader, store.record)
                    stop = monitor.start()
                try:
                    server.serve_forever()
                finally:
                    if stop:
                        stop.set()
        else:
            public_url = public_url or (saved_public_url(root) if arguments.command == "install" else None)
            (install if arguments.command == "install" else start)(root, arguments.port, public_url)
            if arguments.command == "install":
                save_public_url(root, public_url)        # only the login service records the address; a development serve never does
            print(f"http://127.0.0.1:{arguments.port}/")
            if public_url:
                print(public_url + "/")
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.error(str(error))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
