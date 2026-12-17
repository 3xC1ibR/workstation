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
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urljoin, urlsplit

DEVICE = "Mac"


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


def require_unlocked_console():
    import plistlib

    info = plistlib.loads(
        subprocess.check_output(
            ["/usr/sbin/ioreg", "-a", "-n", "Root", "-d1"],
            timeout=4,
            stderr=subprocess.DEVNULL,
        )
    )
    if info.get("IOConsoleLocked") is not False or not any(
        user.get("kCGSSessionOnConsoleKey")
        and user.get("kCGSSessionUserIDKey") == os.getuid()
        and not user.get("CGSSessionScreenIsLocked")
        for user in info.get("IOConsoleUsers", [])
    ):
        raise Unavailable("No unlocked local session for this user")


# AppKit looks up handlers and foreground state without scripting the user's browser.
WORKSPACE = """
function run(args) {
    ObjC.import("AppKit")
    const workspace = $.NSWorkspace.sharedWorkspace
    if (!args.length) return ObjC.unwrap(workspace.frontmostApplication.bundleIdentifier) || ""
    const app = args[0] === "bundle_id" ? workspace.URLForApplicationWithBundleIdentifier(args[1])
        : workspace.URLForApplicationToOpenURL($.NSURL.URLWithString(args[1]))
    return app.isNil() ? "" : ObjC.unwrap($.NSBundle.bundleWithURL(app).bundleIdentifier)
}
"""


def workspace(*args):
    return subprocess.run(
        ["/usr/bin/osascript", "-l", "JavaScript", "-", *args],
        input=WORKSPACE,
        text=True,
        capture_output=True,
        check=True,
        timeout=4,
    ).stdout.strip()


def present(options, receipt):
    if options.app:
        origin, entry = catalog_entry(options.app)
        # The directory route keeps private pairing parameters out of the process list.
        options.url = urljoin(origin, entry["url"])
        validate(options)
    if options.file:
        path = Path(options.file).expanduser().resolve(strict=True)
        if not path.is_file() or path.suffix.lower() not in {
            ".pdf",
            ".html",
            ".htm",
            ".txt",
            ".md",
            ".png",
            ".jpg",
            ".jpeg",
            ".webp",
        }:
            raise Unavailable("Use a local document, image or HTML file")
        destination = path.as_uri()
    else:
        destination = options.url or options.bundle_id
    expected = workspace(receipt["target_type"], destination)
    if not expected:
        raise Unavailable("No installed application handles this destination")
    require_unlocked_console()
    if options.check:
        receipt["status"] = "ready"
        return
    receipt["operation"] = "launch"
    command = ["/usr/bin/open", "-b", expected]
    if not options.bundle_id:
        command.append(destination)
    subprocess.run(command, capture_output=True, check=True, timeout=8)
    receipt["launch_accepted"] = True
    receipt["operation"] = "confirm_foreground"
    end = time.monotonic() + 3
    while time.monotonic() < end:
        if workspace() == expected:
            receipt.update(status="foreground", evidence="frontmost_application")
            return
        time.sleep(0.2)
    raise Unavailable(
        "Launch accepted but application is not frontmost. Check before retrying"
    )


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--check", action="store_true", help="Check readiness without opening anything"
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--app", help="Active App Hub catalog ID")
    target.add_argument("--url", help="HTTPS page")
    target.add_argument("--bundle-id", help="Installed application bundle identifier")
    target.add_argument("--file", help="Local document, image or HTML file")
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
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
