#!/usr/bin/env python3
"""Tailnet print server for the NetumScan NS8360L.

Accepts PNG, text and calibration jobs from allowlisted Tailscale devices, prepares them with the
verified USB helper, enforces paper limits and quiet hours, prints one job at a time, and keeps a
record of every job. Raw ESC/POS bytes are never accepted from the network.
"""

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import print_receipt as helper  # noqa: E402

VERSION = "2026-12-05.2"
JOB_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{7,79}$")
MAXIMUM_BODY_BYTES = 16 * 1024 * 1024
TAILNET_NETWORKS = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
LOOPBACK_SENDER = "localhost"
FINAL_STATES = {"usb_transfer_complete", "transfer_uncertain", "not_submitted", "refused", "rejected", "validated"}
PAPER_CONSUMING_STATES = {"usb_transfer_complete", "transfer_uncertain", "submission_started"}
TEXT_LINE_MM = 3.0  # 24-dot line pitch at 8 dots/mm
FEED_ALLOWANCE_MM = 12.0
CALIBRATION_LENGTH_MM = 70.0
WHOIS_CACHE_SECONDS = 60
PRINT_LOCK_WAIT_SECONDS = 600
WEB_DIRECTORY = Path(__file__).resolve().parent / "web"
# The phone page and its assets. Only these fixed names are served; no path is read from the request.
WEB_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/service-worker.js": ("service-worker.js", "text/javascript; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png"),
}
FEEDBACK_ORIGIN = "https://rs-macbook-pro.tailffa31c.ts.net:8447"
CONTENT_SECURITY_POLICY = (f"default-src 'none'; script-src 'self' {FEEDBACK_ORIGIN}; style-src 'self' {FEEDBACK_ORIGIN}; img-src 'self' blob: data:; "
                           "connect-src 'self'; worker-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'none'; "
                           "frame-ancestors 'none'")

DEFAULT_CONFIGURATION = {
    "port": helper.SERVER_PORT,
    "senders": {},
    "maximum_job_length_mm": 5000,
    "daily_paper_budget_mm": 10000,
    "quiet_hours": {"start": "23:30", "end": "06:30"},
    "time_zone": "America/Chicago",
    "retention_days": 90,
}


class JobError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def load_configuration(path):
    configuration = json.loads(json.dumps(DEFAULT_CONFIGURATION))
    if path.is_file():
        configuration.update(json.loads(path.read_text()))
    ZoneInfo(configuration["time_zone"])
    for key in ("start", "end"):
        datetime.strptime(configuration["quiet_hours"][key], "%H:%M")
    return configuration


class PrintService:
    def __init__(self, configuration, state_directory, *, whois=None, now=None):
        self.configuration = configuration
        self.state_directory = state_directory
        self.jobs_directory = state_directory / "jobs"
        self.ledger = state_directory / "jobs.jsonl"
        self.zone = ZoneInfo(configuration["time_zone"])
        self.registry_lock = threading.Lock()
        self.print_lock = threading.Lock()
        self.whois_cache = {}
        self.whois = whois or self.tailscale_whois
        self.now = now or (lambda: datetime.now(self.zone))
        self.jobs_directory.mkdir(parents=True, exist_ok=True)
        self.recover_interrupted_jobs()
        self.remove_expired_jobs()

    # Sender identity -------------------------------------------------------------------------

    def tailscale_whois(self, address):
        result = subprocess.run(["tailscale", "whois", "--json", address],
                                capture_output=True, text=True, timeout=10)
        if result.returncode:
            return None
        node = json.loads(result.stdout).get("Node", {})
        name = node.get("Name", "").rstrip(".").split(".")[0]
        return name or None

    def identify(self, address):
        ip = ipaddress.ip_address(address.split("%")[0])
        if ip.is_loopback:
            name = LOOPBACK_SENDER
        elif any(ip in network for network in TAILNET_NETWORKS):
            cached = self.whois_cache.get(address)
            if cached and cached[1] > time.monotonic():
                name = cached[0]
            else:
                name = self.whois(address)
                self.whois_cache[address] = (name, time.monotonic() + WHOIS_CACHE_SECONDS)
        else:
            name = None
        if not name or name not in self.configuration["senders"]:
            raise JobError(HTTPStatus.FORBIDDEN, "sender_not_allowed",
                           f"Device {name or address} is not on this printer's sender list.")
        return name

    # Records ---------------------------------------------------------------------------------

    def job_directory(self, job_id):
        return self.jobs_directory / job_id

    def read_job(self, job_id):
        try:
            return json.loads((self.job_directory(job_id) / "receipt.json").read_text())
        except FileNotFoundError:
            return None

    def append_ledger(self, record):
        entry = {key: record.get(key) for key in (
            "job_id", "sender", "kind", "state", "reason", "created_at", "local_date", "feed_length_mm",
            "cost_basis_mm", "queue_wait_seconds", "transfer_seconds", "payload_bytes", "sha256")}
        with self.ledger.open("a") as ledger:
            ledger.write(json.dumps(entry) + "\n")

    def recover_interrupted_jobs(self):
        for receipt in self.jobs_directory.glob("*/receipt.json"):
            record = json.loads(receipt.read_text())
            if record.get("state") in FINAL_STATES:
                continue
            started = record.get("state") == "submission_started"
            record.update(state="transfer_uncertain" if started else "not_submitted",
                          error="The print server stopped before this job finished.")
            helper.save_record(receipt, record)
            self.append_ledger(record)

    def remove_expired_jobs(self):
        cutoff = datetime.now(timezone.utc) - timedelta(days=self.configuration["retention_days"])
        for directory in self.jobs_directory.iterdir():
            record = self.read_job(directory.name)
            created = record and record.get("created_at")
            if created and datetime.fromisoformat(created) < cutoff:
                shutil.rmtree(directory, ignore_errors=True)

    def paper_used_mm(self, local_date):
        used = 0.0
        if self.ledger.is_file():
            for line in self.ledger.read_text().splitlines():
                entry = json.loads(line)
                if entry.get("local_date") == local_date and entry.get("state") in PAPER_CONSUMING_STATES:
                    used += entry.get("cost_basis_mm") or 0.0
        return used

    # Policy ----------------------------------------------------------------------------------

    def quiet_hours_active(self, moment):
        quiet = self.configuration["quiet_hours"]
        start = datetime.strptime(quiet["start"], "%H:%M").time()
        end = datetime.strptime(quiet["end"], "%H:%M").time()
        current = moment.time()
        if start <= end:
            return start <= current < end
        return current >= start or current < end

    def quiet_hours_apply(self, sender, moment):
        """Quiet hours bind unattended senders. A sender with observe_quiet_hours false (a phone in
        the user's hand) may print at any hour."""
        options = self.configuration["senders"].get(sender) or {}
        return options.get("observe_quiet_hours", True) and self.quiet_hours_active(moment)

    def budget(self, moment):
        daily = float(self.configuration["daily_paper_budget_mm"])
        used = self.paper_used_mm(moment.date().isoformat())
        return {"daily_mm": daily, "used_mm": round(used, 1), "remaining_mm": round(max(daily - used, 0.0), 1)}

    def check_policy(self, sender, length_mm):
        moment = self.now()
        if self.quiet_hours_apply(sender, moment):
            quiet = self.configuration["quiet_hours"]
            raise JobError(HTTPStatus.LOCKED, "quiet_hours",
                           f"Quiet hours ({quiet['start']}-{quiet['end']}); the bedside printer accepts no jobs now.")
        sender_options = self.configuration["senders"].get(sender) or {}
        job_limit = float(sender_options.get("maximum_job_length_mm", self.configuration["maximum_job_length_mm"]))
        if length_mm > job_limit:
            raise JobError(HTTPStatus.UNPROCESSABLE_ENTITY, "job_too_long",
                           f"Job is {length_mm:.0f} mm; the limit for {sender} is {job_limit:.0f} mm.")
        budget = self.budget(moment)
        if length_mm > budget["remaining_mm"]:
            raise JobError(HTTPStatus.TOO_MANY_REQUESTS, "daily_budget_exhausted",
                           f"Job is {length_mm:.0f} mm; {budget['remaining_mm']:.0f} mm of today's "
                           f"{budget['daily_mm']:.0f} mm paper budget remains.")

    # Operations ------------------------------------------------------------------------------

    def status(self, sender):
        moment = self.now()
        if self.print_lock.acquire(blocking=False):
            try:
                printer = helper.printer_status()
                busy = False
            except Exception as error:
                printer = {"ready": False, "faults": [str(error)], "paper_near_end": None}
                busy = False
            finally:
                self.print_lock.release()
        else:
            printer = {"ready": False, "faults": ["printing another job"], "paper_near_end": None}
            busy = True
        quiet = self.quiet_hours_apply(sender, moment)  # "active" means: refusing this sender now
        return {**printer, "busy": busy, "sender": sender, "server_version": VERSION,
                "quiet_hours": {**self.configuration["quiet_hours"], "active": quiet,
                                "observed_by_sender": bool((self.configuration["senders"].get(sender) or {})
                                                           .get("observe_quiet_hours", True))},
                "paper_budget": self.budget(moment),
                "accepting_jobs": not quiet and not busy and printer.get("ready") is True}

    def prepare(self, kind, body, parameters, directory):
        if kind == "image":
            source = directory / "source.png"
            source.write_bytes(body)
            limit = parameters.get("maximum_length_mm")
            maximum_height = int(limit) * 8 if limit else helper.MAX_IMAGE_HEIGHT
            image, payload = helper.prepare_image(source, maximum_height)
            image.save(directory / "preview.png")
            return payload, image.height / 8, {"mode": "raster", "image_width": image.width,
                                               "image_height": image.height}
        if kind in ("text", "calibration"):
            text = body.decode("utf-8") if kind == "text" else None
            preview, payload = helper.prepare_payload(text, kind == "calibration")
            (directory / "preview.txt").write_text(preview, encoding="utf-8")
            lines = len(preview.splitlines())
            length = CALIBRATION_LENGTH_MM if kind == "calibration" else lines * TEXT_LINE_MM
            return payload, length, {"mode": "text", "lines": lines}
        raise ValueError("kind must be image, text or calibration.")

    def submit(self, sender, job_id, kind, body, parameters, dry_run):
        with self.registry_lock:
            existing = self.read_job(job_id)
            if existing is not None:
                return existing, True
            directory = self.job_directory(job_id)
            directory.mkdir()
            moment = self.now()
            record = {"job_id": job_id, "sender": sender, "kind": kind, "state": "received",
                      "created_at": timestamp(), "local_date": moment.date().isoformat(),
                      "dry_run": dry_run, "server_version": VERSION, "copies": 1,
                      "serial": helper.SERIAL_NUMBER, "physical_output": "unconfirmed"}
            receipt = directory / "receipt.json"
            helper.save_record(receipt, record)
        try:
            payload, length_mm, details = self.prepare(kind, body, parameters, directory)
        except (ValueError, OSError) as error:
            record.update(state="rejected", reason="invalid_job", error=str(error))
            return self.finish(receipt, record), False
        cost_basis = round(length_mm + FEED_ALLOWANCE_MM, 1)
        record.update(details, feed_length_mm=round(length_mm, 1), cost_basis_mm=cost_basis,
                      payload_bytes=len(payload), sha256=hashlib.sha256(payload).hexdigest())
        (directory / "payload.escpos").write_bytes(payload)
        helper.save_record(receipt, record)
        queued_at = time.monotonic()
        if not self.print_lock.acquire(timeout=PRINT_LOCK_WAIT_SECONDS):
            record.update(state="not_submitted", reason="printer_busy", error="The printer stayed busy.")
            return self.finish(receipt, record), False
        try:
            record["queue_wait_seconds"] = round(time.monotonic() - queued_at, 2)
            try:
                self.check_policy(sender, cost_basis)
            except JobError as error:
                record.update(state="refused", reason=error.code, error=error.message)
                return self.finish(receipt, record), False
            if dry_run:
                record.update(state="validated")
                return self.finish(receipt, record), False
            started = time.monotonic()
            try:
                helper.submit_payload(payload, record, receipt)
            except Exception:
                pass  # submit_payload records not_submitted or transfer_uncertain with the error.
            record["transfer_seconds"] = round(time.monotonic() - started, 2)
            return self.finish(receipt, record), False
        finally:
            self.print_lock.release()

    def finish(self, receipt, record):
        record["finished_at"] = timestamp()
        helper.save_record(receipt, record)
        self.append_ledger(record)
        return record


STATE_HTTP_STATUS = {
    "usb_transfer_complete": HTTPStatus.OK, "validated": HTTPStatus.OK,
    "rejected": HTTPStatus.BAD_REQUEST, "transfer_uncertain": HTTPStatus.BAD_GATEWAY,
    "not_submitted": HTTPStatus.SERVICE_UNAVAILABLE,
}
REFUSAL_HTTP_STATUS = {
    "quiet_hours": HTTPStatus.LOCKED, "job_too_long": HTTPStatus.UNPROCESSABLE_ENTITY,
    "daily_budget_exhausted": HTTPStatus.TOO_MANY_REQUESTS,
}


def make_handler(service):
    class PrintRequestHandler(BaseHTTPRequestHandler):
        server_version = "NetumScanPrintServer/" + VERSION

        def log_message(self, format, *arguments):
            sys.stderr.write(f"{self.client_address[0]} {format % arguments}\n")

        def send_json(self, status, payload):
            body = json.dumps(payload, indent=2).encode() + b"\n"
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def send_page_file(self, name, content_type):
            try:
                body = (WEB_DIRECTORY / name).read_bytes()
            except FileNotFoundError:
                return self.send_json(HTTPStatus.NOT_FOUND, {"error": "The page is not installed.", "code": "not_found"})
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Security-Policy", CONTENT_SECURITY_POLICY)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def send_error_json(self, error):
            self.send_json(error.status, {"error": error.message, "code": error.code})

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/v1/health":
                return self.send_json(HTTPStatus.OK, {"ok": True, "server_version": VERSION})
            if path in WEB_FILES:  # the page itself is harmless; printing still checks the sender
                return self.send_page_file(*WEB_FILES[path])
            try:
                sender = service.identify(self.client_address[0])
            except JobError as error:
                return self.send_error_json(error)
            if path == "/v1/status":
                return self.send_json(HTTPStatus.OK, service.status(sender))
            if path.startswith("/v1/jobs/"):
                job_id = unquote(path.removeprefix("/v1/jobs/"))
                record = service.read_job(job_id) if JOB_ID_PATTERN.fullmatch(job_id) else None
                if record is None:
                    return self.send_json(HTTPStatus.NOT_FOUND, {"error": "No such job.", "code": "not_found"})
                return self.send_json(HTTPStatus.OK, record)
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown route.", "code": "not_found"})

        def do_POST(self):
            url = urlsplit(self.path)
            if url.path != "/v1/jobs":
                return self.send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown route.", "code": "not_found"})
            try:
                sender = service.identify(self.client_address[0])
                job_id = self.headers.get("Job-Id", "")
                if not JOB_ID_PATTERN.fullmatch(job_id):
                    raise JobError(HTTPStatus.BAD_REQUEST, "invalid_job_id",
                                   "Send a Job-Id header of 8-80 letters, digits, '.', '_' or '-'.")
                query = {key: values[-1] for key, values in parse_qs(url.query).items()}
                kind = query.get("kind", "")
                if kind not in ("image", "text", "calibration"):
                    raise JobError(HTTPStatus.BAD_REQUEST, "invalid_kind", "kind must be image, text or calibration.")
                parameters = {}
                if "maximum_length_mm" in query:
                    if not query["maximum_length_mm"].isdigit() or not (
                            1 <= int(query["maximum_length_mm"]) <= helper.MAX_EXTENDED_LENGTH_MM):
                        raise JobError(HTTPStatus.BAD_REQUEST, "invalid_length",
                                       f"maximum_length_mm must be 1-{helper.MAX_EXTENDED_LENGTH_MM}.")
                    parameters["maximum_length_mm"] = int(query["maximum_length_mm"])
                length = self.headers.get("Content-Length")
                if length is None or not length.isdigit():
                    raise JobError(HTTPStatus.LENGTH_REQUIRED, "length_required", "Send Content-Length.")
                if int(length) > MAXIMUM_BODY_BYTES:
                    raise JobError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "body_too_large",
                                   f"Job bodies are limited to {MAXIMUM_BODY_BYTES} bytes.")
                body = self.rfile.read(int(length))
                if len(body) != int(length):
                    raise JobError(HTTPStatus.BAD_REQUEST, "incomplete_body", "The job body was incomplete.")
            except JobError as error:
                return self.send_error_json(error)
            record, duplicate = service.submit(sender, job_id, kind, body, parameters, query.get("dry_run") == "1")
            if duplicate:
                status = HTTPStatus.CONFLICT if record.get("state") not in FINAL_STATES else HTTPStatus.OK
                return self.send_json(status, {"record": record, "duplicate": True})
            status = (REFUSAL_HTTP_STATUS.get(record.get("reason"), HTTPStatus.CONFLICT)
                      if record["state"] == "refused" else STATE_HTTP_STATUS.get(record["state"], HTTPStatus.OK))
            payload = {"record": record}
            if record.get("error"):
                payload["error"] = record["error"]
            self.send_json(status, payload)

    return PrintRequestHandler


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--configuration", type=Path, default=Path("/etc/netumscan-print-server.json"))
    parser.add_argument("--state-directory", type=Path, default=Path("/var/lib/netumscan-print-server"))
    parser.add_argument("--bind", default="0.0.0.0", help="Listen address; senders are still checked by identity.")
    arguments = parser.parse_args()
    configuration = load_configuration(arguments.configuration)
    service = PrintService(configuration, arguments.state_directory)
    server = ThreadingHTTPServer((arguments.bind, int(configuration["port"])), make_handler(service))
    server.daemon_threads = True
    sys.stderr.write(f"NetumScan print server {VERSION} listening on {arguments.bind}:{configuration['port']}\n")
    server.serve_forever()


if __name__ == "__main__":
    main()
