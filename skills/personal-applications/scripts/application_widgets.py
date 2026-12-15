"""Publish bounded, declarative App Hub snapshots locally. HTTP clients only read them."""
from __future__ import annotations

import base64
import fcntl
import json
import math
import os
import re
import sqlite3
import struct
import sys
import time
import zlib
from contextlib import closing
from pathlib import Path

from directory_store import IDENTIFIER_PATTERN, DirectoryStore, validate_identifier

MAX_DOCUMENT_BYTES = 1024 * 1024
MAX_CATALOG_BYTES = 4 * MAX_DOCUMENT_BYTES
MAX_WIDGETS = 128
MAX_PNG_BYTES = 300 * 1024
FAMILIES = {"small", "medium", "large", "extraLarge", "rectangular"}
THEMES = ("paper", "ink", "cobalt", "forest", "plum")
BLOCK_FIELDS = {
    # Required and optional fields in addition to type and application.
    "text": ({"text"}, {"style"}),
    "metric": ({"value"}, {"label"}),
    "row": ({"label"}, {"value", "symbol"}),
    "progress": ({"fraction"}, {"label"}),
    "sparkline": ({"values"}, set()),
    "countdown": ({"timestamp"}, {"label"}),
    "elapsed": ({"timestamp"}, {"label"}),
    "divider": (set(), set()),
    "image": ({"data"}, set()),
}


class WidgetError(ValueError):
    """Only static messages and validated field paths may appear in diagnostics."""


def record_failure(root: Path, surface: str, operation: str, error: Exception, identifier=None) -> None:
    """Retain the last 128 errors independently of database availability, without payloads."""
    entry = {"timestamp": time.time(), "surface": surface, "operation": operation,
             "error": str(error) if isinstance(error, WidgetError) else type(error).__name__}
    if identifier and IDENTIFIER_PATTERN.fullmatch(identifier):
        entry["id"] = identifier
    if isinstance(error, OSError):
        entry["errno"] = error.errno
    try:
        root.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(root / "widget-failures.jsonl", os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(descriptor, "r+b") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            lines = stream.readlines()[-127:]
            stream.seek(0)
            stream.writelines(lines)
            stream.write(json.dumps(entry).encode() + b"\n")
            stream.truncate()
            stream.flush()
    except OSError:
        print(json.dumps(entry), file=sys.stderr)


def _text(value, field, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
        raise WidgetError(f"{field} requires 1–{limit} characters of text.")


def _number(value, field, minimum, maximum):
    if type(value) not in (int, float) or not minimum <= value <= maximum or not math.isfinite(value):
        raise WidgetError(f"{field} requires a finite number in [{minimum}, {maximum}].")


def _png(value, field):
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        raise WidgetError(f"{field} requires base64 PNG data.") from None
    if len(raw) > MAX_PNG_BYTES or not raw.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR") or len(raw) < 33:
        raise WidgetError(f"{field} requires a PNG of at most 300 KiB.")
    width, height = struct.unpack_from(">II", raw, 16)
    if not 1 <= width <= 1024 or not 1 <= height <= 1024:
        raise WidgetError(f"{field} dimensions must fit within 1024 × 1024 pixels.")
    # Bound decoded memory, reject animations, and catch truncated or corrupt chunks.
    offset = 8
    compressed = bytearray()
    while offset + 12 <= len(raw):
        size, kind = struct.unpack_from(">I4s", raw, offset)
        end = offset + size + 8
        if (end + 4 > len(raw) or zlib.crc32(raw[offset+4:end]) != int.from_bytes(raw[end:end+4], "big")
                or kind in (b"acTL", b"fcTL", b"fdAT") or (kind == b"IHDR" and offset != 8)):
            break
        if kind == b"IDAT":
            compressed.extend(raw[offset+8:end])
        if kind == b"IEND":
            if size == 0 and end + 4 == len(raw):
                try:
                    decoder = zlib.decompressobj()
                    pixels = decoder.decompress(compressed, (width * 8 + 16) * height)
                    if pixels and decoder.eof and not decoder.unused_data:
                        return
                except zlib.error:
                    pass
            break
        offset = end + 4
    raise WidgetError(f"{field} must contain one complete static PNG.")


def _references(item, path, applications):
    if "symbol" in item:
        _text(item["symbol"], f"{path}.symbol", 100)
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", item["symbol"]):
            raise WidgetError(f"{path}.symbol requires an SF Symbol name.")
    if "application" in item:
        _text(item["application"], f"{path}.application", 128)
        if not re.fullmatch(r"(?:tailnet:)?[a-z0-9][a-z0-9-]*", item["application"]):
            raise WidgetError(f"{path}.application requires a catalog ID.")
        applications.add(item["application"])


def _blocks(blocks, path, applications):
    if not isinstance(blocks, list) or not 1 <= len(blocks) <= 24:
        raise WidgetError(f"{path} requires an array of 1–24 blocks.")
    images = 0
    for index, block in enumerate(blocks):
        location = f"{path}[{index}]"
        kind = block.get("type") if isinstance(block, dict) else None
        if not isinstance(kind, str) or kind not in BLOCK_FIELDS:
            raise WidgetError(f"{location}.type must be one of {', '.join(BLOCK_FIELDS)}.")
        required, optional = BLOCK_FIELDS[kind]
        if not required <= block.keys() or block.keys() - required - optional - {"type", "application"}:
            raise WidgetError(f"{location} requires {sorted(required)} and allows {sorted(optional)} for {kind}.")
        _references(block, location, applications)
        for field, length in (("label", 160), ("text", 1000), ("value", 160)):
            if field in block:
                _text(block[field], f"{location}.{field}", length)
        if kind == "text" and block.get("style", "body") not in ("headline", "body", "caption"):
            raise WidgetError(f"{location}.style must be headline, body or caption.")
        if kind == "progress":
            _number(block["fraction"], f"{location}.fraction", 0, 1)
        if kind == "sparkline":
            if not isinstance(block["values"], list) or not 2 <= len(block["values"]) <= 256:
                raise WidgetError(f"{location}.values requires 2–256 samples.")
            for sample in block["values"]:
                _number(sample, f"{location}.values", -1e30, 1e30)
        if kind in ("countdown", "elapsed"):
            _number(block["timestamp"], f"{location}.timestamp (Unix seconds)", 0, 253402300799)
        if kind == "image":
            images += 1
            if images > 1:
                raise WidgetError(f"{path} allows at most one image.")
            _png(block["data"], f"{location}.data")
    if all(block["type"] == "divider" for block in blocks):
        raise WidgetError(f"{path} requires visible content.")


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise WidgetError("Duplicate JSON field.")
    return result


def read_document(source: str, directory: DirectoryStore) -> dict:
    if source == "-":
        content = sys.stdin.buffer.read(MAX_DOCUMENT_BYTES + 1)
    else:
        with Path(source).expanduser().open("rb") as stream:
            content = stream.read(MAX_DOCUMENT_BYTES + 1)
    if len(content) > MAX_DOCUMENT_BYTES:
        raise WidgetError("Widget JSON exceeds 1 MiB.")
    try:
        document = json.loads(content.decode("utf-8"), object_pairs_hook=_unique_fields)
        json.dumps(document, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except WidgetError:
        raise
    except (ValueError, RecursionError):
        raise WidgetError("Expected finite, well-formed UTF-8 JSON.") from None
    fields = {"title", "symbol", "theme", "application", "refresh_minutes", "stale_minutes", "blocks", "variants"}
    if not isinstance(document, dict) or document.keys() - fields:
        raise WidgetError(f"Supply a widget object with only these fields: {', '.join(sorted(fields))}.")
    _text(document.get("title"), "title", 80)
    if document.setdefault("theme", "paper") not in THEMES:
        raise WidgetError(f"theme must be one of {', '.join(THEMES)}.")
    document.setdefault("refresh_minutes", 30)
    if document.get("stale_minutes") is None:
        document.pop("stale_minutes", None)
    for field, maximum in (("refresh_minutes", 1440), ("stale_minutes", 525600)):
        if field in document and (type(document[field]) is not int or not 1 <= document[field] <= maximum):
            raise WidgetError(f"{field} requires an integer from 1 to {maximum}.")
    variants = document.get("variants", {})
    if not isinstance(variants, dict) or variants.keys() - FAMILIES:
        raise WidgetError(f"variants accepts only {', '.join(sorted(FAMILIES))}.")
    applications = set()
    _references(document, "widget", applications)
    _blocks(document.get("blocks"), "blocks", applications)
    for family, blocks in variants.items():
        _blocks(blocks, f"variants.{family}", applications)
    if applications:
        catalog = directory.catalog()
        available = {item["id"] for group in ("active", "pinned", "inactive") for item in catalog[group]}
        if applications - available:
            raise WidgetError("Unknown application. Use IDs from personal-applications list --json.")
    return document


class WidgetStore:
    def __init__(self, root: Path):
        self.path = root / "widgets.sqlite3"
        root.mkdir(parents=True, exist_ok=True)
        os.close(os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600))
        with closing(self.connect()) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS widgets (
                id TEXT PRIMARY KEY, created_at REAL NOT NULL, updated_at REAL NOT NULL,
                revision INTEGER NOT NULL, document TEXT NOT NULL)""")

    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def publish(self, identifier, document):
        validate_identifier(identifier)
        payload = json.dumps(document, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        with closing(self.connect()) as db, db:
            # Serialise the capacity check and replace across writers in different threads or processes.
            db.execute("BEGIN IMMEDIATE")
            count, used = db.execute("""SELECT COUNT(*), COALESCE(SUM(length(CAST(document AS BLOB))), 0)
                                         FROM widgets WHERE id != ?""", (identifier,)).fetchone()
            if count >= MAX_WIDGETS or used + len(payload.encode()) > MAX_CATALOG_BYTES:
                raise WidgetError("Widget capacity reached (128 widgets or 4 MiB). Remove unused widgets.")
            now = time.time()
            row = db.execute("""INSERT INTO widgets(id,created_at,updated_at,revision,document) VALUES(?,?,?,1,?)
                                ON CONFLICT(id) DO UPDATE SET updated_at=excluded.updated_at,
                                revision=widgets.revision+1,document=excluded.document
                                RETURNING id,created_at,updated_at,revision""", (identifier, now, now, payload)).fetchone()
            return dict(row)

    @staticmethod
    def _snapshot(row):
        result = dict(row)
        return {**json.loads(result.pop("document")), **result}

    def catalog(self):
        with closing(self.connect()) as db:
            rows = db.execute("SELECT * FROM widgets ORDER BY rowid DESC")
            return {"version": 1, "widgets": [self._snapshot(row) for row in rows]}

    def show(self, identifier):
        validate_identifier(identifier)
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM widgets WHERE id=?", (identifier,)).fetchone()
            return self._snapshot(row) if row else None

    def remove(self, identifier):
        validate_identifier(identifier)
        with closing(self.connect()) as db, db:
            return db.execute("DELETE FROM widgets WHERE id=?", (identifier,)).rowcount == 1


def widget_command(args, directory):
    operation = args.operation
    identifier = getattr(args, "identifier", None)
    try:
        if identifier is not None:
            validate_identifier(identifier)
        if operation in ("publish", "validate"):
            document = read_document(args.source, directory)
            if operation == "validate":
                return {"valid": True, "variants": list(document.get("variants", {}))}
        store = WidgetStore(directory.root)
        if operation == "publish":
            return store.publish(identifier, document)
        if operation == "list":
            return [{key: item[key] for key in ("id", "title", "revision", "created_at", "updated_at")}
                    for item in store.catalog()["widgets"]]
        if operation == "remove":
            if store.remove(identifier):
                return {"removed": True, "id": identifier}
        elif operation == "show":
            result = store.show(identifier)
            if result:
                return result
        raise WidgetError("Widget not found.")
    except Exception as error:
        record_failure(directory.root, "cli", operation, error, identifier)
        if isinstance(error, (OSError, sqlite3.Error)):
            raise WidgetError("Could not access widget input or storage. See widget-failures.jsonl.") from None
        raise


def serve_widgets(handler, root, path):
    """GET and HEAD only. Native URLSession requests have no browser Origin."""
    identifier = path.removeprefix("/api/widgets/") if path != "/api/widgets" else None
    if handler.headers.get("Origin") and not handler.trusted_origin():
        handler.send_payload(403, {"error": "Origin not allowed."})
        return
    try:
        if identifier is not None and not IDENTIFIER_PATTERN.fullmatch(identifier):
            handler.send_payload(404, {"error": "Widget not found."})
            return
        store = WidgetStore(root)
        result = store.catalog() if identifier is None else store.show(identifier)
        if result is None:
            handler.send_payload(404, {"error": "Widget not found."})
        else:
            handler.send_payload(200, result)
    except Exception as error:  # noqa: BLE001 — record unexpected request failures without leaking data.
        record_failure(root, "/api/widgets", handler.command, error, identifier)
        handler.send_payload(503, {"error": "Widget storage unavailable."})
