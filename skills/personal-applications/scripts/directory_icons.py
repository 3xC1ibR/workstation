#!/usr/bin/env python3
"""Application icon discovery, validation, and retrieval for the personal application directory.

Icons come from the declarations an application already makes in its own HTML
(`<link rel="apple-touch-icon">`, `<link rel="icon">`) or, for hosted static
sites, from conventional filenames at the site root. The directory serves every
icon from its own origin so the page Content-Security-Policy stays `img-src 'self'`.
"""
from __future__ import annotations

import base64
import re
from urllib.parse import unquote_to_bytes

MAX_ICON_BYTES = 1024 * 1024
ICON_FETCH_TIMEOUT_SECONDS = 2.0

LINK_TAG_PATTERN = re.compile(r"<link\b[^>]*>", re.IGNORECASE)
ATTRIBUTE_PATTERN = re.compile(r"""([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""")
SIZES_PATTERN = re.compile(r"(\d+)\s*[xX]\s*(\d+)")

# Conventional icon filenames checked at a hosted site root when index.html declares none.
CONVENTIONAL_ICON_FILES = (
    "apple-touch-icon.png",
    "icon.svg",
    "icon.png",
    "favicon.svg",
    "favicon.png",
    "favicon.ico",
)

ICON_RESPONSE_CSP = "default-src 'none'; style-src 'unsafe-inline'; sandbox"


def _attributes(tag: str) -> dict[str, str]:
    attributes: dict[str, str] = {}
    for match in ATTRIBUTE_PATTERN.finditer(tag):
        name = match.group(1).lower()
        value = next((group for group in match.groups()[1:] if group is not None), "")
        attributes.setdefault(name, value.strip())
    return attributes


def extract_icon_links(html_text: str) -> list[dict]:
    """Return icon declarations found in an HTML document head, in document order."""
    links: list[dict] = []
    for tag in LINK_TAG_PATTERN.findall(html_text or ""):
        attributes = _attributes(tag)
        rel_tokens = set(attributes.get("rel", "").lower().split())
        href = attributes.get("href", "")
        if not href:
            continue
        if "apple-touch-icon" in rel_tokens or "apple-touch-icon-precomposed" in rel_tokens:
            rel = "apple-touch-icon"
        elif "icon" in rel_tokens:
            rel = "icon"
        else:
            continue
        links.append(
            {
                "rel": rel,
                "href": href,
                "sizes": attributes.get("sizes", "").lower(),
                "type": attributes.get("type", "").lower(),
            }
        )
    return links


def _icon_rank(link: dict) -> tuple[int, int]:
    """Rank declarations so the sharpest artwork wins: touch icons, then scalable, then largest raster."""
    href = link["href"].lower()
    is_svg = "svg" in link.get("type", "") or href.startswith("data:image/svg") or href.split("?")[0].endswith(".svg")
    largest = 0
    if link.get("sizes") == "any":
        largest = 1024
    for width, height in SIZES_PATTERN.findall(link.get("sizes", "")):
        largest = max(largest, min(int(width), int(height)))
    if link["rel"] == "apple-touch-icon":
        return (3, largest or 180)
    if is_svg:
        return (2, largest or 1024)
    if largest >= 96:
        return (2, largest)
    return (1, largest)


def choose_icon_href(links: list[dict]) -> str | None:
    if not links:
        return None
    best = max(enumerate(links), key=lambda pair: (_icon_rank(pair[1]), -pair[0]))
    return best[1]["href"]


def decode_data_uri(uri: str) -> bytes | None:
    if not isinstance(uri, str) or not uri.lower().startswith("data:"):
        return None
    header, separator, payload = uri[5:].partition(",")
    if not separator:
        return None
    try:
        if header.lower().endswith(";base64"):
            return base64.b64decode(payload, validate=False)
        return unquote_to_bytes(payload)
    except (ValueError, TypeError):
        return None


def sniff_image_type(data: bytes) -> str | None:
    """Identify supported raster and vector icon formats from content, never from declared headers."""
    if not data:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:4] == b"\x00\x00\x01\x00":
        return "image/x-icon"
    head = data[:2048].lstrip(b"\xef\xbb\xbf").lstrip().lower()
    if head.startswith(b"<svg") or (head.startswith((b"<?xml", b"<!--", b"<!doctype svg")) and b"<svg" in head):
        return "image/svg+xml"
    return None
