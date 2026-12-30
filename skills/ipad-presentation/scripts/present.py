#!/usr/bin/env -S uv run --no-project --offline --python 3.12 --script
"""Present one destination, with no background process or automatic retries."""

import argparse
import json
import os
import re
import sqlite3
import subprocess
import time
from datetime import UTC, datetime
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from urllib.parse import urlsplit

DEVICE = "iPad"


class Unavailable(Exception):
    """Only constant, non-sensitive diagnostics are suitable for receipts."""


def catalog_entry(identifier):
    if not re.fullmatch(r"[A-Za-z0-9:_-]{1,127}", identifier):
        raise Unavailable("Invalid App Hub identifier")
    connection = HTTPConnection("127.0.0.1", 8768, timeout=3)
    try:
        connection.request("GET", "/api/catalog")
        response = connection.getresponse()
        if response.status != 200:
            raise Unavailable("Check the App Hub catalog service")
        catalog = json.load(response)
        for application in catalog["pinned"] + catalog["active"]:
            if application["id"] == identifier and not application.get("archived"):
                return catalog["public_url"], application
        raise Unavailable("App Hub destination is missing or inactive")
    finally:
        connection.close()


def validate(options):
    if options.url:
        url = urlsplit(options.url)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or any(c.isspace() or ord(c) < 32 or c == "\\" for c in options.url)
        ):
            raise Unavailable("Use an HTTPS URL without embedded credentials")
        _ = url.port
    if options.bundle_id and not re.fullmatch(
        r"[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+", options.bundle_id
    ):
        raise Unavailable("Invalid application bundle identifier")


def record_failure(receipt):
    directory = Path.home() / ".local" / "state" / (DEVICE.lower() + "-presentation")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with sqlite3.connect(directory / "failures.sqlite3", timeout=2) as ledger:
        ledger.execute(
            "CREATE TABLE IF NOT EXISTS failures(at TEXT, device TEXT, target_type TEXT, operation TEXT, status TEXT, reason TEXT)"
        )
        ledger.execute(
            "INSERT INTO failures VALUES(?,?,?,?,?,?)",
            tuple(
                receipt[key]
                for key in (
                    "at",
                    "device",
                    "target_type",
                    "operation",
                    "status",
                    "reason",
                )
            ),
        )
        ledger.execute(
            "DELETE FROM failures WHERE rowid NOT IN (SELECT rowid FROM failures ORDER BY rowid DESC LIMIT 250)"
        )


def control(*arguments, timeout=8):
    environment = os.environ.copy()
    environment.setdefault(
        "DEVELOPER_DIR", "/Applications/Xcode.app/Contents/Developer"
    )
    # Do not forward the caller's development variables to a launched app.
    environment = {
        k: v for k, v in environment.items() if not k.startswith("DEVICECTL_CHILD_")
    }
    # Keep devicectl options ahead of the bundle ID. Arguments after it belong to the app.
    depth = 2 if arguments[0] == "list" else 3
    command = [
        "/usr/bin/xcrun",
        "devicectl",
        *arguments[:depth],
        "--timeout",
        str(timeout),
        "--quiet",
        "--json-output",
        "-",
        *arguments[depth:],
    ]
    # Never copy command arguments, device names or diagnostic text to receipts.
    stage = {
        ("list", "devices"): "list devices",
        ("device", "info", "lockState"): "read lock state",
        ("device", "info", "apps"): "check installation",
        ("device", "process", "launch"): "launch application",
    }.get(arguments[:depth], "run device command")
    try:
        result = subprocess.run(
            command, capture_output=True, timeout=timeout + 3, env=environment
        )
    except subprocess.TimeoutExpired:
        raise Unavailable(f"Timed out trying to {stage}") from None
    try:
        data = json.loads(result.stdout)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        data = {}
    info = data.get("info")
    if result.returncode or not isinstance(info, dict) or info.get("outcome") != "success":
        error = data.get("error")
        code = error.get("code") if isinstance(error, dict) else None
        if code == 10005 or re.search(rb"\b10005\b", result.stderr):
            raise Unavailable(f"Cannot {stage}. Developer Mode is disabled")
        detail = f"exit {result.returncode}" if result.returncode else "no success receipt"
        if type(code) is int and abs(code) <= 2147483647:
            detail += f", device error {code}"
        raise Unavailable(f"Cannot {stage} ({detail}). Check pairing and connection")
    if "result" not in data:
        raise Unavailable(f"Cannot {stage}. Missing device result")
    return data["result"]


def select_ipad(selector):
    candidates = [
        item
        for item in control("list", "devices")["devices"]
        if item["hardwareProperties"].get("productType", "").startswith("iPad")
        and item["connectionProperties"].get("pairingState") == "paired"
        and (
            not selector
            or selector in (item["identifier"], item["deviceProperties"].get("name"))
        )
    ]
    if len(candidates) != 1:
        raise Unavailable("Specify exactly one paired iPad using --device")
    tablet = candidates[0]
    if tablet["connectionProperties"].get("tunnelState") == "unavailable":
        raise Unavailable("iPad is unreachable. Check local Wi-Fi or USB")
    return tablet


def home_use():
    """Whether Adaptive Home is being used on the iPad. Another application in front is unknown."""
    connection = HTTPConnection("127.0.0.1", 8947, timeout=5)
    try:
        connection.request("GET", "/api/device-use?device=ipad")
        response = connection.getresponse()
        answer = json.load(response)
        if response.status != 200 or type(answer["in_use"]) is not bool:
            return "unknown"
        keys = ("in_use", "home_in_front", "surface", "touched_seconds_ago")
        return {key: answer[key] for key in keys if key in answer}
    except (OSError, HTTPException, ValueError, KeyError, TypeError):
        return "unknown"
    finally:
        connection.close()


def present(options, receipt):
    identifier = select_ipad(options.device)["identifier"]
    device = ["--device", identifier]
    bundle = options.bundle_id or (
        "com.apple.mobilesafari" if options.url else "com.rqm.apphub"
    )
    payload = []
    if options.app:
        _, before = catalog_entry(options.app)
        payload = ["--payload-url", "rqm-apphub://open/" + options.app]
    elif options.url:
        payload = ["--payload-url", options.url]
    lock = control("device", "info", "lockState", *device)
    if lock.get("passcodeRequired") is True:
        raise Unavailable("iPad requires a passcode")
    if lock.get("unlockedSinceBoot") is False:
        raise Unavailable("iPad has not been unlocked since startup")
    if lock.get("passcodeRequired") is not False or lock.get("unlockedSinceBoot") is not True:
        raise Unavailable("iPad lock state is unknown")
    current = select_ipad(identifier)
    receipt["transport"] = current["connectionProperties"].get("transportType")
    if current["deviceProperties"].get("developerModeStatus") != "enabled":
        raise Unavailable("Check iPad Developer Mode")
    applications = control(
        "device",
        "info",
        "apps",
        *device,
        "--include-all-apps",
        "--bundle-id",
        bundle,
        timeout=18,
    )
    if not any(item["bundleIdentifier"] == bundle for item in applications["apps"]):
        raise Unavailable("Target application is not installed")
    # Read this last, so it describes the moment of the launch.
    receipt["home"] = home_use()
    if receipt["home"] != "unknown" and receipt["home"]["in_use"] and not options.requested:
        receipt["status"] = "in_use"
        receipt["reason"] = "The user is using Home on the iPad. Publish it in Home instead"
        return
    if options.check:
        receipt["status"] = "ready"
        return
    receipt["operation"] = "launch"
    start = time.time()
    control(
        "device",
        "process",
        "launch",
        *device,
        "--activate",
        *payload,
        bundle,
        timeout=12,
    )
    receipt["launch_accepted"] = True
    if not options.app:
        receipt["status"] = "accepted"
        return
    receipt["operation"] = "confirm_open"
    end = time.monotonic() + 6
    while time.monotonic() < end:
        _, after = catalog_entry(options.app)
        if (
            after.get("open_count", 0) > before.get("open_count", 0)
            and after.get("last_opened_at")
            and datetime.fromisoformat(after["last_opened_at"]).timestamp() >= start
        ):
            receipt.update(
                status="opened",
                evidence="catalog_open",
                opened_at=after["last_opened_at"],
            )
            return
        time.sleep(0.35)
    raise Unavailable(
        "Launch accepted without a new catalog open. Check before retrying"
    )


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--check", action="store_true", help="Check readiness without opening anything"
    )
    parser.add_argument(
        "--requested",
        action="store_true",
        help="The user asked for this on the iPad now, so present it even while they use Home",
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--app", help="Active App Hub catalog ID")
    target.add_argument("--url", help="HTTPS page")
    target.add_argument("--bundle-id", help="Installed application bundle identifier")
    parser.add_argument("--device", help="Exact iPad name or CoreDevice identifier")
    options = parser.parse_args()
    started = time.monotonic()
    receipt = {
        "at": datetime.now(UTC).isoformat(),
        "device": DEVICE,
        "operation": "preflight",
        "target_type": next(
            name
            for name in vars(options)
            if name in {"app", "bundle_id", "url", "file"}
            and getattr(options, name) is not None
        ),
    }
    try:
        if not getattr(options, receipt["target_type"]):
            raise Unavailable("Empty destination")
        validate(options)
        present(options, receipt)
    except Exception as error:
        receipt["reason"] = (
            str(error) if isinstance(error, Unavailable) else type(error).__name__
        )
        receipt["status"] = (
            "unavailable" if receipt["operation"] == "preflight" else "unverified"
        )
    receipt["duration_ms"] = round(1000 * (time.monotonic() - started))
    failed = receipt["status"] in {"unavailable", "unverified"}
    if failed:
        try:
            record_failure(receipt)
        except (OSError, sqlite3.Error):
            receipt["failure_log"] = "unavailable"
    print(json.dumps(receipt))
    return int(failed or receipt["status"] == "in_use")


if __name__ == "__main__":
    raise SystemExit(main())
