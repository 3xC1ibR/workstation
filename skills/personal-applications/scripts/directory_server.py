#!/usr/bin/env python3
"""HTTP server, static site host, local reverse proxy, and macOS service manager for the personal application directory."""
from __future__ import annotations

import argparse
from functools import lru_cache
import html
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
import re
from pathlib import Path
import secrets
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, unquote, urlsplit
import zlib

from application_notifications import NotificationStore
from application_widgets import serve_widgets
from application_feedback import FeedbackStore
from feedback_dispatch import FeedbackDispatcher
from feedback_http import handle_feedback
from notification_http import handle_notifications, trusted_notification_origin
from notification_runtime import install_runtime
from operations_http import handle_operations
from operations_inventory import OperationsInventory
from display_profile import DisplayProfile, attach_display
from directory_icons import ICON_RESPONSE_CSP
from directory_store import (
    APPLICATION_ICONS,
    APPLICATION_ICON_RASTERS,
    DirectoryError,
    DirectoryStore,
    IDENTIFIER_PATTERN,
    MAX_STATE_BYTES,
    default_state_home,
)

ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"
SERVICE_NAME = "workstation-personal-applications"
LAUNCHD_LABEL = "com.workstation.personal-applications"
DEFAULT_PORT = 8768
DEFAULT_PUBLIC_PORT = 8447
# Longest wait for a proxied application to respond. Applications whose work takes
# longer should accept the request and let the client poll for the result.
UPSTREAM_TIMEOUT_SECONDS = 15
# Longest wait for a client to accept the next block. Media players stop reading while their buffer is full.
CLIENT_WRITE_TIMEOUT_SECONDS = 60
TRANSFER_BLOCK_BYTES = 64 * 1024
# Proxied responses up to this size are read completely first, so a failed read can still become a clean 502.
PROXY_BUFFER_BYTES = 1024 * 1024
VERSION = 1

DIRECTORY_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self' data:; manifest-src 'self'; worker-src 'self'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
VIEWER_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "frame-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)

STATIC_ASSETS = {
    "/sdk/feedback.css": ("feedback.css", "text/css; charset=utf-8"),
    "/feedback-form.js": ("feedback-form.js", "text/javascript; charset=utf-8"),
    "/sdk/notifications.js": ("notifications.js", "text/javascript; charset=utf-8"),
    "/sdk/notification-worker.js": ("notification-worker.js", "text/javascript; charset=utf-8"),
    "/tokens.css": ("tokens.css", "text/css; charset=utf-8"),
    "/directory.css": ("directory.css", "text/css; charset=utf-8"),
    "/directory.js": ("directory.js", "text/javascript; charset=utf-8"),
    "/operations.css": ("operations.css", "text/css; charset=utf-8"),
    "/operations.js": ("operations.js", "text/javascript; charset=utf-8"),
    "/viewer.css": ("viewer.css", "text/css; charset=utf-8"),
    "/service-worker.js": ("service-worker.js", "text/javascript; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
}

HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)

MUTATION_ROUTES = {
    "/api/pin": ({"id", "pinned"}, set(), 4096),
    "/api/archive": ({"id", "archived"}, set(), 4096),
    "/api/rename": ({"id"}, {"title", "summary"}, 8192),
    "/api/open": ({"id"}, set(), 4096),
}


def parse_public_origin(value: str | None) -> tuple[str, str, str, int] | None:
    """Return (origin, netloc, hostname, port) for an HTTPS public URL."""
    if not value:
        return None
    parsed = urlsplit(value.strip())
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Public URL must be an HTTPS origin such as https://host.tailnet.ts.net:8447.")
    if parsed.path not in ("", "/"):
        raise ValueError("Public URL must be an origin without a path prefix.")
    port = parsed.port or 443
    origin = f"https://{parsed.netloc}"
    return origin, parsed.netloc, parsed.hostname, port


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


@lru_cache(maxsize=8)
def render_pwa_icon_png(size: int) -> bytes:
    """Render a crisp ivory-and-graphite architectural 2x2 grid emblem as a PNG without external libraries."""
    bg = (0xF6, 0xF5, 0xF1, 0xFF)       # Warm ivory
    frame = (0x1D, 0x1D, 0x1F, 0xFF)    # Graphite
    tile = (0x1D, 0x1D, 0x1F, 0xFF)     # Graphite
    accent = (0x2C, 0x56, 0xC4, 0xFF)   # Restrained workstation blue (top-right tile)
    border_px = max(2, size // 36)
    margin = int(size * 0.21)
    gap = max(4, int(size * 0.08))
    tile_size = (size - 2 * margin - gap) // 2

    # 4 tiles in a 2x2 grid.
    x0, x1 = margin, margin + tile_size + gap
    y0, y1 = margin, margin + tile_size + gap
    tiles = [
        (x0, y0, x0 + tile_size, y0 + tile_size, tile),
        (x1, y0, x1 + tile_size, y0 + tile_size, accent),
        (x0, y1, x0 + tile_size, y1 + tile_size, tile),
        (x1, y1, x1 + tile_size, y1 + tile_size, tile),
    ]
    corner_r = max(2, tile_size // 5)

    def in_rounded_rect(px: int, py: int, left: int, top: int, right: int, bottom: int, radius: int) -> bool:
        if px < left or px >= right or py < top or py >= bottom:
            return False
        cx = left + radius if px < left + radius else (right - radius - 1 if px >= right - radius else px)
        cy = top + radius if py < top + radius else (bottom - radius - 1 if py >= bottom - radius else py)
        dx = px - cx
        dy = py - cy
        return (dx * dx + dy * dy) <= (radius * radius)

    rows = bytearray()
    for y in range(size):
        rows.append(0)  # filter type 0
        for x in range(size):
            color = bg
            if x < border_px or x >= size - border_px or y < border_px or y >= size - border_px:
                color = (0xE0, 0xDF, 0xDA, 0xFF)
            else:
                for left, top, right, bottom, fill in tiles:
                    if in_rounded_rect(x, y, left, top, right, bottom, corner_r):
                        color = fill
                        break
            rows.extend(color)

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    compressed = zlib.compress(bytes(rows), level=6)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", header) + _png_chunk(b"IDAT", compressed) + _png_chunk(b"IEND", b"")


def render_viewer_page(identifier: str, title: str, target_path: str) -> str:
    safe_title = html.escape(title)
    safe_target = html.escape(target_path, quote=True)
    safe_id = html.escape(identifier, quote=True)
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <meta name="theme-color" content="#f6f5f1" media="(prefers-color-scheme: light)">
  <meta name="theme-color" content="#141416" media="(prefers-color-scheme: dark)">
  <meta name="apple-mobile-web-app-capable" content="yes">
  <meta name="apple-mobile-web-app-title" content="{safe_title}">
  <title>{safe_title}</title>
  <link rel="manifest" href="{safe_target}manifest.webmanifest">
  <link rel="icon" href="/api/icons/{safe_id}?fallback=application">
  <link rel="stylesheet" href="/tokens.css">
  <link rel="stylesheet" href="/viewer.css">
</head>
<body class="viewer-body" data-application-id="{safe_id}">
  <header class="viewer-bar">
    <a class="viewer-back" href="/open/">&#8592; Applications</a>
    <h1 class="viewer-title">{safe_title}</h1>
    <a class="viewer-direct" href="{safe_target}" target="_blank" rel="noopener">Direct &#8599;</a>
  </header>
  <iframe class="viewer-frame" src="{safe_target}" title="{safe_title}" allow="clipboard-write"></iframe>
</body>
</html>
"""


def attach_manifest(document, prefix, identifier):
    """Make a supplied or generated manifest discoverable without changing stored site files."""
    head = re.search(br"</head\s*>", document, re.I)
    end = head.start() if head else 0
    if identifier in APPLICATION_ICONS:
        icon = f'<link rel="icon" type="image/svg+xml" href="/api/icons/{identifier}">'.encode()
        document = document[:end] + icon + document[end:]
        end += len(icon)
    declared = re.search(br"""<link\b[^>]*\brel\s*=\s*["']?apple-touch-icon""", document[:end or 65536], re.I)
    if identifier in APPLICATION_ICON_RASTERS and not declared:
        # Without this, iOS uses the directory origin's apple-touch-icon for every application.
        touch = f'<link rel="apple-touch-icon" sizes="180x180" href="/api/icons/{identifier}?format=png">'.encode()
        document = document[:end] + touch + document[end:]
        end += len(touch)
    if re.search(br"""<link\b[^>]*\brel\s*=\s*["']?manifest\b""", document[:end or 65536], re.I):
        return document
    link = f'<link rel="manifest" href="/{prefix}/{identifier}/manifest.webmanifest">'.encode()
    if not head:
        doctype = re.match(br"\s*<!doctype\s+html[^>]*>", document, re.I)
        end = doctype.end() if doctype else 0
    return document[:end] + link + document[end:]


def feedback_script() -> bytes:
    """Include the standalone form in the SDK so opening it needs no network request."""
    document = (ASSETS_DIR / "feedback.html").read_text(encoding="utf-8")
    markup = document.split('<main class="feedback-sheet">', 1)[1].split("</main>", 1)[0]
    controller = (ASSETS_DIR / "feedback-form.js").read_text(encoding="utf-8")
    control = (ASSETS_DIR / "feedback.js").read_text(encoding="utf-8")
    return ("(() => {\nconst feedbackMarkup = " + json.dumps(markup) + ";\n" +
            controller + "\n" + control + "\n})();").encode()


def attach_feedback(document, identifier):
    """Attach shared feedback at response time, including nested HTML pages."""
    if re.search(br"<script\b[^>]*\bsrc\s*=\s*[\"'][^\"']*/sdk/feedback\.js", document, re.I):
        return document
    # The SDK measures fixed bottom bars (such as the launcher's phone dock) itself; no per-application offset.
    script = f'<script src="/sdk/feedback.js" data-application="{html.escape(identifier, quote=True)}" defer></script>'.encode()
    end = re.search(br"</body\s*>", document, re.I)
    position = end.start() if end else len(document)
    return document[:position] + script + document[position:]


def manifest_bytes() -> bytes:
    payload = {
        "name": "Applications",
        "short_name": "Apps",
        "description": "Personal web application directory for this workstation.",
        # Preserve the original implicit identity while excluding installed applications.
        "id": "/",
        "start_url": "/open/",
        "scope": "/open/",
        "display": "standalone",
        "background_color": "#f6f5f1",
        "theme_color": "#f6f5f1",
        "icons": [
            {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
            {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")


def make_server(
    store: DirectoryStore,
    *,
    port: int = DEFAULT_PORT,
    public_url: str | None = None,
    operations: OperationsInventory | None = None,
    feedback_dispatcher_factory=FeedbackDispatcher,
) -> ThreadingHTTPServer:
    effective_public = public_url or store.saved_public_url()
    public = parse_public_origin(effective_public)
    if public and store.self_public_port is None:
        store.self_public_port = public[3]
    if store.self_port is None:
        store.self_port = port
    token = secrets.token_urlsafe(32)

    notifications = NotificationStore(store.root, public[0] if public else f"http://127.0.0.1:{port}")
    feedback = FeedbackStore(store.root)
    operations = operations or OperationsInventory(store)
    display = DisplayProfile()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self):
            super().setup()
            self.connection.settimeout(15)

        def end_headers(self):
            # A refusal can leave its request body unread. On a kept connection those bytes would be parsed
            # as another request, with whatever Host and Origin a page on another site wrote into them.
            headers = getattr(self, "headers", None)
            if headers and ((headers.get("Content-Length") or "0").strip() != "0" or headers.get("Transfer-Encoding")):
                self.send_header("Connection", "close")
            super().end_headers()

        def log_message(self, format_string, *args):
            if args and str(args[1] if len(args) > 1 else "").startswith(("4", "5")):
                super().log_message(format_string, *args)

        def local_hosts(self) -> set[str]:
            actual_port = self.server.server_port
            return {f"127.0.0.1:{actual_port}", f"localhost:{actual_port}"}

        def accepted_host(self) -> bool:
            host = self.headers.get("Host", "")
            if host in self.local_hosts():
                return True
            if public and host in {public[1], public[2]}:
                return True
            return False

        def trusted_origin(self) -> bool:
            origin = self.headers.get("Origin")
            if not origin:
                return False
            allowed = {f"http://{host}" for host in self.local_hosts()}
            if public:
                allowed.add(public[0])
            return origin in allowed

        def cross_site(self) -> bool:
            """Whether a browser reports that a page outside this workstation's own addresses sent the request."""
            origin = self.headers.get("Origin")
            if origin:
                return not trusted_notification_origin(origin, public)
            return self.headers.get("Sec-Fetch-Site") == "cross-site"

        def send_payload(
            self,
            status: int,
            body: bytes | object,
            content_type: str = "application/json; charset=utf-8",
            *,
            csp: str | None = DIRECTORY_CSP,
            frame_options: str | None = "DENY",
            cache_control: str = "no-store",
            location: str | None = None,
            reader_hint: bool | None = None,
        ) -> None:
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache_control)
            if reader_hint is not None:
                # Let the separate, same-host Ribbon Field workspace recognize
                # the reader without fetching resources from another origin.
                self.send_header("Vary", "Cookie, X-Forwarded-For")
                if reader_hint or "app_reader=" in self.headers.get("Cookie", ""):
                    self.send_header("Set-Cookie", "app_reader=1; Path=/; Secure; SameSite=Strict; Max-Age="
                                     + ("2592000" if reader_hint else "0"))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            resource = urlsplit(self.path).path
            if resource.startswith(("/api/notifications/", "/api/feedback", "/sdk/")) or resource.endswith(("/notification-settings","/notifications", "/feedback")):
                origin = self.headers.get("Origin", "")
                self.send_header("Vary", "Origin")
                if origin and trusted_notification_origin(origin, public):
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
                    self.send_header("Access-Control-Allow-Headers", "Content-Type")
            if csp:
                self.send_header("Content-Security-Policy", csp)
            if frame_options:
                self.send_header("X-Frame-Options", frame_options)
            if location:
                self.send_header("Location", location)
            self.transfer(body)

        def transfer(self, body: bytes, remainder=None) -> None:
            """Finish the headers, then send the body and any upstream remainder in blocks.

            The socket timeout covers one whole write, so a large body sent at once fails for a slow reader.
            Once the headers are sent, a failure can only end the connection: another response would become
            part of the body. The shortfall against Content-Length tells the client to retry.
            """
            expected = remainder.length if remainder is not None else 0
            previous_timeout = self.connection.gettimeout()
            self.connection.settimeout(CLIENT_WRITE_TIMEOUT_SECONDS)
            try:
                self.end_headers()
                if self.command == "HEAD":
                    return
                view = memoryview(body)
                for start in range(0, len(view), TRANSFER_BLOCK_BYTES):
                    self.wfile.write(view[start:start + TRANSFER_BLOCK_BYTES])
                while expected:
                    try:
                        block = remainder.read(min(expected, TRANSFER_BLOCK_BYTES))
                        if not block:
                            raise http.client.IncompleteRead(b"", expected)
                    except (OSError, http.client.HTTPException) as error:
                        self.report_upstream_failure(error, "relay response")
                        self.close_connection = True
                        return
                    self.wfile.write(block)
                    expected -= len(block)
            except (ConnectionError, TimeoutError):
                # The client left or stopped reading. That is not a fault of the application.
                self.close_connection = True
            finally:
                self.connection.settimeout(previous_timeout)

        def report_upstream_failure(self, error: Exception, operation: str) -> None:
            # LaunchAgent persists stderr. The query is omitted because it can carry credentials.
            print(json.dumps(dict(timestamp=time.time(), route=urlsplit(self.path).path, method=self.command,
                                  operation=operation, error=type(error).__name__, detail=str(error)[:200])),
                  file=sys.stderr, flush=True)

        def _serve_application_icon(self, application_id: str) -> None:
            if not application_id or len(application_id) > 200:
                self.send_payload(404, {"error": "Icon not found."})
                return
            if parse_qs(urlsplit(self.path).query).get("format") == ["png"]:
                raster = APPLICATION_ICON_RASTERS.get(application_id)
                if raster is None:
                    self.send_payload(404, {"error": "Icon not found."})
                    return
                self.send_payload(200, raster, "image/png", csp=ICON_RESPONSE_CSP,
                                  cache_control="public, max-age=86400")
                return
            icon = store.icon_bytes(application_id)
            if icon is None:
                fallback = parse_qs(urlsplit(self.path).query).get("fallback", [])
                if fallback == ["tile"]:
                    # The launcher paints its local monogram on an empty image response.
                    self.send_payload(204, b"", "image/png", cache_control="private, max-age=60")
                    return
                if fallback == ["application"]:
                    self.send_payload(200, render_pwa_icon_png(192), "image/png", cache_control="private, max-age=60")
                    return
                self.send_payload(404, {"error": "Icon not found."})
                return
            data, content_type = icon
            # Versioned URLs (?v=) change whenever the source changes, so responses may be cached for a week.
            self.send_payload(
                200,
                data,
                content_type,
                csp=ICON_RESPONSE_CSP,
                cache_control="public, max-age=604800",
            )

        def _application_manifest(self, identifier, prefix, entry):
            start = f"/{prefix}/{identifier}/"
            manifest = json.loads(manifest_bytes())
            manifest.update(id=start, name=entry.get("title") or identifier, short_name=entry.get("title") or identifier,
                            start_url=start, scope=start, description=entry.get("summary") or "")
            icon = store.icon_bytes(identifier)
            if icon:
                # Chrome prefers fixed-size launcher PNGs over an application's scalable icon.
                # Keep fallbacks for rasters that might be too small to install.
                if icon[1] == "image/svg+xml":
                    manifest["icons"] = []
                manifest["icons"].insert(0, {"src": f"/api/icons/{identifier}", "type": icon[1], "sizes": "any"})
            if identifier in APPLICATION_ICON_RASTERS:
                manifest["icons"].append({"src": f"/api/icons/{identifier}?format=png", "type": "image/png",
                                          "sizes": "180x180"})
            self.send_payload(200, manifest, "application/manifest+json")

        def _serve_hosted_application(self, raw_path: str) -> None:
            remainder = raw_path[len("/applications/"):]
            identifier, slash, rel = remainder.partition("/")
            if not IDENTIFIER_PATTERN.fullmatch(identifier):
                self.send_payload(404, {"error": "Application not found."})
                return
            if not slash:
                self.send_payload(308, b"", "text/plain; charset=utf-8", location=f"/applications/{identifier}/")
                return
            decoded_rel = unquote(rel)
            file_path = store.resolve_site_file(identifier, decoded_rel)
            if file_path is None and rel in ("manifest.webmanifest", "notification-worker.js"):
                entry = store.get_registered_application(identifier)
                if entry and entry.get("kind") == "hosted_static":
                    if rel == "manifest.webmanifest":
                        return self._application_manifest(identifier, "applications", entry)
                    return self.send_payload(200, (ASSETS_DIR / "notification-worker.js").read_bytes(), "text/javascript")
            if file_path is None:
                self.send_payload(404, {"error": "File not found in hosted application."})
                return
            guessed_type, _ = mimetypes.guess_type(str(file_path))
            content_type = guessed_type or "application/octet-stream"
            if content_type.startswith("text/") or content_type in ("application/javascript", "application/json", "image/svg+xml"):
                content_type += "; charset=utf-8"
            data = file_path.read_bytes()
            if content_type.startswith("text/html"):
                data = attach_manifest(data, "applications", identifier)
                data = attach_feedback(data, identifier)
                data = attach_display(data, identifier, store.get_registered_application(identifier) or {})
            # No restrictive CSP on hosted personal apps; origin isolation is enforced by port :8447.
            self.send_payload(
                200,
                data,
                content_type,
                csp=None,
                frame_options="SAMEORIGIN",
                cache_control="no-cache",
            )

        def _serve_proxied_application(self, method: str) -> None:
            parsed = urlsplit(self.path)
            remainder = parsed.path[len("/proxy/"):]
            identifier, slash, rest = remainder.partition("/")
            if not IDENTIFIER_PATTERN.fullmatch(identifier):
                self.send_payload(404, {"error": "Proxied application not found."})
                return
            entry = store.get_registered_application(identifier)
            if not entry or entry.get("kind") != "proxied_service" or not entry.get("port"):
                self.send_payload(404, {"error": "Proxied application is not registered."})
                return
            if not slash and method in ("GET", "HEAD"):
                self.send_payload(308, b"", "text/plain; charset=utf-8", location=f"/proxy/{identifier}/")
                return

            # Applications see a loopback Host whatever the caller used, so refuse foreign pages here for all of them.
            if method not in ("GET", "HEAD", "OPTIONS") and self.cross_site():
                self.send_payload(403, {"error": "Open this application from the launcher before changing anything."})
                return

            upstream_port = int(entry["port"])
            prefix = entry.get("path_prefix") or ""
            upstream_path = f"{prefix}/{rest}".replace("//", "/")
            if parsed.query:
                upstream_path = f"{upstream_path}?{parsed.query}"

            content_length = int(self.headers.get("Content-Length") or "0")
            if content_length > 16 * 1024 * 1024:
                self.send_payload(413, {"error": "Request body exceeds proxy limit."})
                return
            body = self.rfile.read(content_length) if content_length > 0 else None

            forward_headers = {}
            for key, value in self.headers.items():
                lower = key.lower()
                if lower in HOP_BY_HOP_HEADERS or lower == "host":
                    continue
                forward_headers[key] = value
            forward_headers["Host"] = f"127.0.0.1:{upstream_port}"
            if method in ("GET","HEAD"):
                forward_headers["Accept-Encoding"] = "identity"
            forward_headers["X-Forwarded-Prefix"] = f"/proxy/{identifier}"

            connection = http.client.HTTPConnection(
                "127.0.0.1", upstream_port, timeout=UPSTREAM_TIMEOUT_SECONDS
            )
            try:
                try:
                    connection.request(method, upstream_path, body=body, headers=forward_headers)
                    upstream_response = connection.getresponse()
                    mime = upstream_response.getheader("Content-Type", "").split(";")[0].lower()
                    # HTML may be modified and an unknown length must be measured, so both are read completely.
                    streamed = (method != "HEAD" and mime != "text/html"
                                and (upstream_response.length or 0) > PROXY_BUFFER_BYTES)
                    response_bytes = b"" if streamed else upstream_response.read()
                except TimeoutError as error:
                    # A slow application is running; reporting it as unreachable misdirects diagnosis.
                    self.report_upstream_failure(error, "await response")
                    self.send_payload(504, {"error": f"Upstream service for '{identifier}' on port {upstream_port} did not respond within {UPSTREAM_TIMEOUT_SECONDS} seconds."})
                    return
                except (OSError, http.client.HTTPException) as error:
                    self.report_upstream_failure(error, "await response")
                    self.send_payload(502, {"error": f"Upstream service for '{identifier}' on port {upstream_port} is unreachable."})
                    return
                fallback = (upstream_response.status == 404 or upstream_response.status == 200 and mime == "text/html")
                if rest == "notification-worker.js" and fallback and method in ("GET","HEAD"):
                    return self.send_payload(200, (ASSETS_DIR / "notification-worker.js").read_bytes(), "text/javascript")
                if rest == "manifest.webmanifest" and fallback and method in ("GET","HEAD"):
                    return self._application_manifest(identifier,"proxy",entry)
                modified = (method in ("GET", "HEAD") and upstream_response.status == 200 and mime == "text/html"
                            and not upstream_response.getheader("Content-Encoding"))
                if modified and method == "GET":
                    response_bytes = attach_manifest(response_bytes,"proxy",identifier)
                    response_bytes = attach_feedback(response_bytes, identifier)
                    response_bytes = attach_display(response_bytes, identifier, entry)
                if method == "HEAD":
                    # Report the length a GET would have; it is unknown for a page the launcher modifies.
                    length = None if modified else upstream_response.getheader("Content-Length")
                else:
                    length = str(upstream_response.length if streamed else len(response_bytes))
                self.send_response(upstream_response.status, upstream_response.reason)
                for key, value in upstream_response.getheaders():
                    lower = key.lower()
                    if (lower in HOP_BY_HOP_HEADERS or lower in ("content-length", "x-frame-options")
                            or modified and lower in ("etag","content-md5","digest")):
                        continue
                    self.send_header(key, value)
                self.send_header("X-Frame-Options", "SAMEORIGIN")
                if length is not None:
                    self.send_header("Content-Length", length)
                self.transfer(response_bytes, upstream_response if streamed else None)
            finally:
                connection.close()

        def _handle_state_read(self, identifier: str) -> None:
            try:
                record = store.read_application_state(identifier)
                self.send_payload(200, record)
            except DirectoryError as error:
                self.send_payload(400, {"error": str(error)})

        def _handle_state_write(self, identifier: str) -> None:
            # Accept same-origin browser calls or loopback/CLI calls without Origin header.
            if self.headers.get("Origin") and not self.trusted_origin():
                self.send_payload(403, {"error": "Cross-origin state writes are not permitted."})
                return
            try:
                length = int(self.headers.get("Content-Length") or "0")
                if not 0 < length <= MAX_STATE_BYTES + 1024:
                    raise DirectoryError(f"State payload must be between 1 and {MAX_STATE_BYTES} bytes.")
                if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                    raise DirectoryError("Content-Type must be application/json.")
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict) or "state" not in payload:
                    raise DirectoryError("Request JSON must include a 'state' key.")
                saved = store.write_application_state(identifier, payload["state"])
                self.send_payload(200, saved)
            except (DirectoryError, ValueError, UnicodeError) as error:
                self.send_payload(400, {"error": str(error)})

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if not self.accepted_host():
                self.send_payload(403, {"error": "Use the Personal Applications address configured for this workstation."})
                return
            if handle_notifications(self, notifications, public):
                return
            if handle_feedback(self, feedback, public):
                return
            if handle_operations(self, operations, token):
                return
            parsed = urlsplit(self.path)
            path = parsed.path

            if path in ("/", "/open/"):
                html_bytes = (ASSETS_DIR / "directory.html").read_bytes()
                html_bytes = attach_feedback(html_bytes, "personal-applications")
                html_bytes = attach_display(html_bytes, "personal-applications", {})
                self.send_payload(200, html_bytes, "text/html; charset=utf-8")
            elif path == "/operations":
                html_bytes = (ASSETS_DIR / "operations.html").read_bytes()
                html_bytes = attach_feedback(html_bytes, "personal-applications")
                html_bytes = attach_display(html_bytes, "personal-applications", {})
                self.send_payload(200, html_bytes, "text/html; charset=utf-8")
            elif path == "/feedback":
                form = attach_display((ASSETS_DIR / "feedback.html").read_bytes(), "personal-applications", {})
                self.send_payload(200, form, "text/html; charset=utf-8")
            elif path == "/sdk/feedback.js":
                self.send_payload(200, feedback_script(), "text/javascript; charset=utf-8", cache_control="no-cache")
            elif path == "/sdk/display.css":
                application = parse_qs(parsed.query).get("application", [""])[0]
                enabled, detected = display.select(self.headers)
                css = b""
                if enabled:
                    css = (ASSETS_DIR / "reader-tokens.css").read_bytes() + (ASSETS_DIR / "reader.css").read_bytes()
                    if application in {"personal-applications", "kitchen-music", "personal-feed", "status",
                                       "mandarin-acquisition", "morning-edition", "morning-edition-companion"}:
                        css += (ASSETS_DIR / "reader" / (application + ".css")).read_bytes()
                self.send_payload(200, css, "text/css; charset=utf-8", cache_control="private, no-store",
                                  reader_hint=detected)
            elif path in STATIC_ASSETS:
                filename, content_type = STATIC_ASSETS[path]
                self.send_payload(200, (ASSETS_DIR / filename).read_bytes(), content_type, cache_control="no-cache")
            elif path == "/manifest.webmanifest":
                self.send_payload(200, manifest_bytes(), "application/manifest+json; charset=utf-8", cache_control="no-cache")
            elif path == "/icon-192.png":
                self.send_payload(200, render_pwa_icon_png(192), "image/png", cache_control="public, max-age=86400")
            elif path == "/icon-512.png":
                self.send_payload(200, render_pwa_icon_png(512), "image/png", cache_control="public, max-age=86400")
            elif path == "/apple-touch-icon.png":
                self.send_payload(200, render_pwa_icon_png(180), "image/png", cache_control="public, max-age=86400")
            elif path == "/health":
                self.send_payload(
                    200,
                    {
                        "service": SERVICE_NAME,
                        "version": VERSION,
                        "state_home": str(store.root),
                        "public_url": public[0] if public else None,
                    },
                )
            elif path == "/api/config":
                self.send_payload(200, {"token": token, "public_url": public[0] if public else None})
            elif path == "/api/widgets" or path.startswith("/api/widgets/"):
                serve_widgets(self, store.root, path)
            elif path == "/api/catalog":
                fresh = "fresh=1" in parsed.query
                self.send_payload(200, store.catalog(base_origin="", fresh=fresh))
            elif path.startswith("/api/applications/") and path.endswith("/state"):
                identifier = path[len("/api/applications/"):-len("/state")]
                self._handle_state_read(identifier)
            elif path.startswith("/api/icons/"):
                self._serve_application_icon(unquote(path[len("/api/icons/"):]))
            elif path.startswith("/open/"):
                identifier = unquote(path[len("/open/"):].strip("/"))
                entry = store.get_registered_application(identifier)
                if not entry and (successor := store.successor(identifier)):
                    self.send_payload(302, b"", location=f"/open/{successor}")
                    return
                if not entry or entry.get("kind") not in ("hosted_static", "proxied_service"):
                    catalog = store.catalog(base_origin=public[0] if public else "")
                    target = next((item["url"] for group in ("active","pinned","inactive")
                                   for item in catalog[group] if item["id"] == identifier), "/")
                    self.send_payload(302, b"", location=target)
                    return
                store.record_open(identifier)
                target = f"/applications/{identifier}/" if entry["kind"] == "hosted_static" else f"/proxy/{identifier}/"
                # Android Chrome checks the top-level URL against installed scopes before
                # reading the manifest. A framed app under /open/ matches the launcher.
                if "Android" in self.headers.get("User-Agent", "") or self.headers.get("Sec-CH-UA-Platform") == '"Android"':
                    self.send_payload(302, b"", location=target)
                    return
                page = render_viewer_page(identifier, entry.get("title") or identifier, target)
                self.send_payload(200, page.encode("utf-8"), "text/html; charset=utf-8", csp=VIEWER_CSP)
            elif path.startswith("/applications/"):
                self._serve_hosted_application(path)
            elif path.startswith("/proxy/"):
                self._serve_proxied_application("HEAD" if self.command == "HEAD" else "GET")
            else:
                self.send_payload(404, {"error": "Page not found."})

        def do_PUT(self):
            if not self.accepted_host():
                self.send_payload(403, {"error": "Host not allowed."})
                return
            if handle_notifications(self, notifications, public):
                return
            path = urlsplit(self.path).path
            if path.startswith("/api/applications/") and path.endswith("/state"):
                identifier = path[len("/api/applications/"):-len("/state")]
                self._handle_state_write(identifier)
            elif path.startswith("/proxy/"):
                self._serve_proxied_application("PUT")
            else:
                self.send_payload(404, {"error": "Endpoint not found."})

        def do_DELETE(self):
            if not self.accepted_host():
                self.send_payload(403, {"error": "Host not allowed."})
                return
            if handle_notifications(self, notifications, public):
                return
            path = urlsplit(self.path).path
            if path.startswith("/proxy/"):
                self._serve_proxied_application("DELETE")
            else:
                self.send_payload(404, {"error": "Endpoint not found."})

        def do_PATCH(self):
            if not self.accepted_host():
                self.send_payload(403, {"error": "Host not allowed."})
                return
            if handle_feedback(self, feedback, public):
                return
            path = urlsplit(self.path).path
            if path.startswith("/proxy/"):
                self._serve_proxied_application("PATCH")
            else:
                self.send_payload(404, {"error": "Endpoint not found."})

        def do_OPTIONS(self):
            if not self.accepted_host():
                self.send_payload(403, {"error": "Host not allowed."})
                return
            if handle_notifications(self, notifications, public):
                return
            if handle_feedback(self, feedback, public):
                return
            path = urlsplit(self.path).path
            if path.startswith("/proxy/"):
                self._serve_proxied_application("OPTIONS")
            else:
                self.send_payload(405, {"error": "Method not allowed."})

        def do_POST(self):
            if not self.accepted_host():
                self.send_payload(403, {"error": "Host not allowed."})
                return
            if handle_notifications(self, notifications, public):
                return
            if handle_feedback(self, feedback, public, self.server.feedback_dispatcher):
                return
            if handle_operations(self, operations, token):
                return
            path = urlsplit(self.path).path
            if path.startswith("/proxy/"):
                self._serve_proxied_application("POST")
                return
            if path not in MUTATION_ROUTES:
                self.send_payload(404, {"error": "Action not found."})
                return
            if not self.trusted_origin() or not secrets.compare_digest(self.headers.get("X-Directory-Token", ""), token):
                self.send_payload(403, {"error": "Refresh the Applications page before modifying items."})
                return

            required, optional, max_bytes = MUTATION_ROUTES[path]
            try:
                length = int(self.headers.get("Content-Length") or "0")
                if not 0 < length <= max_bytes or self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                    raise DirectoryError("Expected a JSON payload within size limits.")
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict) or not required <= body.keys() or (body.keys() - required - optional):
                    raise DirectoryError("Unexpected or missing fields in request payload.")

                if path == "/api/pin":
                    result = store.set_pinned(body["id"], bool(body["pinned"]))
                elif path == "/api/archive":
                    result = store.set_archived(body["id"], bool(body["archived"]))
                elif path == "/api/rename":
                    result = store.rename_application(
                        body["id"],
                        title=body.get("title"),
                        summary=body.get("summary"),
                    )
                elif path == "/api/open":
                    result = store.record_open(body["id"])
                else:
                    raise DirectoryError("Unsupported action.")
                self.send_payload(200, {"ok": True, "result": result})
            except (DirectoryError, ValueError, UnicodeError) as error:
                self.send_payload(400, {"error": str(error)})
            except OSError:
                self.send_payload(503, {"error": "Directory storage is unavailable."})

    class DirectoryServer(ThreadingHTTPServer):
        feedback_dispatcher = None
        stop_delivery = None

        def handle_error(self, request, client_address):
            # A client closing a kept connection is routine; its traceback would bury real faults.
            if not isinstance(sys.exception(), ConnectionError):
                super().handle_error(request, client_address)

        def server_close(self):
            if self.stop_delivery is not None:
                self.stop_delivery.set()
            if self.feedback_dispatcher is not None:
                self.feedback_dispatcher.close()
            super().server_close()

    server = DirectoryServer(("127.0.0.1", port), Handler)
    if not public:
        notifications.origin = f"http://127.0.0.1:{server.server_port}"
    server.stop_delivery = notifications.start_worker()
    if feedback_dispatcher_factory is not None:
        server.feedback_dispatcher = feedback_dispatcher_factory(feedback)
        server.feedback_dispatcher.start()
    return server


def inspect_running_service(root: Path, port: int) -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as error:
        raise DirectoryError(f"Port {port} is occupied by another HTTP service.") from error
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
        return None
    except (ValueError, UnicodeError) as error:
        raise DirectoryError(f"Port {port} did not return a valid health payload.") from error
    if payload.get("service") != SERVICE_NAME or payload.get("state_home") != str(root):
        raise DirectoryError(f"Port {port} belongs to another service or state home.")
    return payload


def wait_for_service(root: Path, port: int, process: subprocess.Popen | None = None) -> dict:
    for _ in range(40):
        health = inspect_running_service(root, port)
        if health is not None:
            return health
        if process is not None and process.poll() is not None:
            break
        time.sleep(0.1)
    raise DirectoryError(f"Personal Applications service did not start. Check {root / 'service' / 'service.log'}.")


def start_detached(root: Path, port: int, public_url: str | None = None) -> dict:
    existing = inspect_running_service(root, port)
    if existing is not None:
        return existing
    log_dir = root / "service"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "service.log"
    command = [
        install_runtime(),
        "-B",
        str(Path(__file__).resolve()),
        "serve",
        "--state-home",
        str(root),
        "--port",
        str(port),
    ]
    if public_url:
        command.extend(["--public-url", public_url])
    with log_file.open("ab") as sink:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=sink, stderr=sink, start_new_session=True)
    return wait_for_service(root, port, process)


def install_launch_agent(root: Path, port: int, public_url: str | None = None) -> dict:
    store = DirectoryStore(root)
    if public_url:
        parse_public_origin(public_url)
        store.save_public_url(public_url)
    effective_public = public_url or store.saved_public_url()

    log_dir = root / "service"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "service.log"

    arguments = [
        install_runtime(),
        "-B",
        str(Path(__file__).resolve()),
        "serve",
        "--state-home",
        str(root),
        "--port",
        str(port),
    ]
    if effective_public:
        arguments.extend(["--public-url", effective_public])

    plist_path = Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    escaped_args = "\n".join(f"    <string>{html.escape(arg)}</string>" for arg in arguments)
    plist_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n'
        "<dict>\n"
        f"  <key>Label</key>\n  <string>{html.escape(LAUNCHD_LABEL)}</string>\n"
        f"  <key>ProgramArguments</key>\n  <array>\n{escaped_args}\n  </array>\n"
        "  <key>RunAtLoad</key>\n  <true/>\n"
        "  <key>KeepAlive</key>\n  <true/>\n"
        # Every application opens through this process. launchd slows the disk reads of a
        # job without this key, including those that restore it from swap.
        "  <key>ProcessType</key>\n  <string>Interactive</string>\n"
        f"  <key>StandardOutPath</key>\n  <string>{html.escape(str(log_path))}</string>\n"
        f"  <key>StandardErrorPath</key>\n  <string>{html.escape(str(log_path))}</string>\n"
        "  <key>EnvironmentVariables</key>\n  <dict>\n"
        "    <key>PATH</key>\n"
        "    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>\n"
        "    <key>TAILSCALE_BE_CLI</key>\n"
        "    <string>1</string>\n"
        "  </dict>\n"
        "</dict>\n"
        "</plist>\n"
    )
    plist_path.write_text(plist_xml, encoding="utf-8")

    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{LAUNCHD_LABEL}"], capture_output=True, check=False)
    time.sleep(0.2)
    subprocess.run(["launchctl", "bootstrap", domain, str(plist_path)], check=True)
    health = wait_for_service(root, port)
    return {"plist": str(plist_path), "health": health}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Personal Applications HTTP directory server.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    for name in ("serve", "start", "install", "status"):
        sub = subparsers.add_parser(name)
        sub.add_argument("--state-home", default=str(default_state_home()))
        sub.add_argument("--port", type=int, default=DEFAULT_PORT)
        sub.add_argument("--public-url", default=None)

    args = parser.parse_args(argv)
    root = Path(args.state_home).expanduser().resolve()

    if args.command == "serve":
        store = DirectoryStore(root, self_port=args.port)
        server = make_server(store, port=args.port, public_url=args.public_url)
        actual_port = server.server_port
        print(f"http://127.0.0.1:{actual_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0

    if args.command == "start":
        health = start_detached(root, args.port, args.public_url)
        print(json.dumps({"local_url": f"http://127.0.0.1:{args.port}/", "health": health}, indent=2))
        return 0

    if args.command == "install":
        result = install_launch_agent(root, args.port, args.public_url)
        print(json.dumps({"local_url": f"http://127.0.0.1:{args.port}/", **result}, indent=2))
        return 0

    if args.command == "status":
        health = inspect_running_service(root, args.port)
        print(json.dumps({"running": health is not None, "local_url": f"http://127.0.0.1:{args.port}/", "health": health}, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
