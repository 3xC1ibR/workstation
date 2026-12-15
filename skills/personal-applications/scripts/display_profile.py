"""Select presentation only. A display hint never authorizes a request."""
from __future__ import annotations

from ipaddress import ip_address
import json
import os
import re
import subprocess
import sys
import threading
import time

from directory_store import find_tailscale_binary


def eligible(identifier, entry):
    return (identifier not in {"crt-display", "ramble-ipad-display"}
            and not entry.get("expires_on")
            and not str(entry.get("source_path", "")).startswith("/opt/projects/out/"))


def attach_display(document, identifier, entry):
    if not eligible(identifier, entry) or b"/sdk/display.css" in document:
        return document
    # The URL stays constant in offline HTML caches. Resolve the display on
    # each stylesheet request, including direct visits without the launcher.
    link = f'<link rel="stylesheet" href="/sdk/display.css?application={identifier}">'.encode()
    end = re.search(br"</head\s*>", document, re.I)
    doctype = re.match(br"\s*<!doctype\s+html[^>]*>", document, re.I)
    position = end.start() if end else doctype.end() if doctype else 0
    return document[:position] + link + document[position:]


def reader_addresses():
    binary = find_tailscale_binary()
    if not binary:
        raise FileNotFoundError()
    result = subprocess.run([binary, "status", "--json"], capture_output=True, timeout=2,
                            stdin=subprocess.DEVNULL, check=True, env={**os.environ, "TAILSCALE_BE_CLI": "1"})
    peers = json.loads(result.stdout)["Peer"].values()
    return {ip_address(address) for peer in peers
            if peer.get("OS") == "android" and peer.get("HostName") == "Palma 2"
            for address in peer["TailscaleIPs"]}


class DisplayProfile:
    def __init__(self, lookup=reader_addresses):
        self.lookup = lookup
        self.lock = threading.Lock()
        self.expires = 0
        self.addresses = set()

    def detected(self, headers):
        # Serve connects to the loopback-only directory. Reject chains,
        # duplicates and malformed addresses instead of guessing by viewport.
        values = headers.get_all("X-Forwarded-For", [])
        if len(values) != 1:
            return False
        try:
            address = ip_address(values[0].strip())
        except ValueError:
            return False
        with self.lock:
            if time.monotonic() >= self.expires:
                try:
                    self.addresses = self.lookup()
                    self.expires = time.monotonic() + 300
                except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as error:
                    self.addresses = set()
                    self.expires = time.monotonic() + 30
                    # LaunchAgent persists stderr. Bound this to one entry per retry window.
                    print(json.dumps(dict(timestamp=time.time(), route="/sdk/display.css",
                                          operation="read Tailscale peers", error=type(error).__name__,
                                          fallback="standard")), file=sys.stderr, flush=True)
            return address in self.addresses

    def select(self, headers):
        preference = re.search(r"(?:^|;\s*)app_display=(standard|eink)(?:;|$)", headers.get("Cookie", ""))
        detected = self.detected(headers)
        return (preference[1] == "eink" if preference else detected), detected
