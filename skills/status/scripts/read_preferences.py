#!/usr/bin/env python3
"""Read the approved instructions for a Status packet, with their original conditions."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
import re
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from status_store import ResponseConflict, StatusError, read_text, write_json
from triage_metadata import DOMAINS

PROJECT_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
EDITABLE = {"scope", "condition", "preference"}
MAX_BYTES = 4 * 1024 * 1024


def preferences_path(inbox=None):
    if configured := os.environ.get("AGENT_STATUS_PREFERENCES"):
        return Path(configured).expanduser()
    if inbox is None:
        from register_status import inbox_directory
        inbox = inbox_directory()
    return Path(inbox).parent / "preferences.json"


def bounded_text(value, limit, *, required=True):
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise ValueError(f"Provide text of at most {limit} characters.")
    return value.strip()


def editable_fields(fields):
    if not isinstance(fields, dict) or fields.keys() != EDITABLE:
        raise ValueError("Provide the scope, condition and preference.")
    scope = fields["scope"]
    if not isinstance(scope, dict) or scope.keys() != {"kind", "key"}:
        raise ValueError("Provide a scope kind and key.")
    kind, key = scope["kind"], scope["key"]
    if not isinstance(key, str) or not (
        (kind == "global" and key == "") or (kind == "domain" and key in DOMAINS)
        or (kind == "project" and PROJECT_KEY.fullmatch(key))
    ):
        raise ValueError("Choose a Status domain, a project key, or global scope.")
    return {"scope": scope, "condition": bounded_text(fields["condition"], 512, required=False),
            "preference": bounded_text(fields["preference"], 1800)}


def validate_record(record):
    if not isinstance(record, dict) or record.keys() != EDITABLE | {"id", "evidence_refs", "counterevidence", "status"}:
        raise ValueError("Unexpected preference fields.")
    editable_fields({k: record[k] for k in EDITABLE})
    if not isinstance(record["id"], str) or not PROJECT_KEY.fullmatch(record["id"]):
        raise ValueError("Invalid preference identifier.")
    if record["status"] not in ("active", "proposed", "dismissed"):
        raise ValueError("Invalid preference status.")
    for field in ("counterevidence", "evidence_refs"):
        if not isinstance(record[field], list) or len(record[field]) > 32:
            raise ValueError("Provide at most 32 evidence entries.")
    for note in record["counterevidence"]:
        bounded_text(note, 1400)
    for ref in record["evidence_refs"]:
        if (not isinstance(ref, dict) or ref.keys() - {"label", "url", "role"}
            or not {"label", "url"} <= ref.keys() or ref.get("role", "support") not in ("support", "counterevidence")):
            raise ValueError("Invalid evidence reference.")
        bounded_text(ref["label"], 400)
        url = bounded_text(ref["url"], 2048)
        parsed = urlsplit(url)
        if (any(c.isspace() or ord(c) < 32 or c == "\\" for c in ref["url"])
            or not (re.fullmatch(r"/(?:(?:reports|operations)/[0-9a-f]{64}|deliveries/[0-9a-f]{64}(?:\?version=[0-9a-f]{64})?)", url)
                    or (parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password))):
            raise ValueError("Use a Status item link or an HTTPS evidence address.")
    if record["status"] == "proposed" and not any(ref.get("role", "support") == "support" for ref in record["evidence_refs"]):
        raise ValueError("A proposal requires supporting evidence.")


def read_store(path):
    if not os.path.lexists(path):
        return {"version": 1, "revision": 0, "preferences": []}
    try:
        store = json.loads(read_text(path, MAX_BYTES))
        if (not isinstance(store, dict) or store.keys() != {"version", "revision", "preferences"}
            or type(store["version"]) is not int or store["version"] != 1 or type(store["revision"]) is not int
            or store["revision"] < 0 or not isinstance(store["preferences"], list)):
            raise ValueError("Invalid preference store.")
        for record in store["preferences"]:
            validate_record(record)
        ids = [r["id"] for r in store["preferences"]]
        if len(ids) != len(set(ids)):
            raise ValueError("Repeated preference identifier.")
    except (ValueError, RecursionError) as error:
        raise StatusError("The preference file could not be read. Check its schema before editing.") from error
    return store


@contextmanager
def locked_store(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(str(path) + ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield read_store(path)


def save_store(path, store):
    if len(json.dumps(store, ensure_ascii=False).encode()) > MAX_BYTES:
        raise ValueError("The preferences file has reached its size limit.")
    write_json(path, store)


def change_preference(path, body):
    revision, action = body["revision"], body["action"]
    if type(revision) is not int or revision < 0 or action not in ("add", "edit", "delete", "accept", "dismiss"):
        raise ValueError("Provide a valid revision and action.")
    if ("id" in body) != (action != "add") or ("fields" in body and action in ("delete", "dismiss")):
        raise ValueError("Unexpected fields for this preference action.")
    with locked_store(path) as store:
        if revision != store["revision"]:
            raise ResponseConflict("Preferences changed in another window. Reload to review the latest version.")
        records = store["preferences"]
        if action == "add":
            records.append({**editable_fields(body.get("fields")), "id": uuid.uuid4().hex,
                            "status": "active", "evidence_refs": [], "counterevidence": []})
        else:
            record = next((r for r in records if r["id"] == body["id"]), None)
            expected = "proposed" if action in ("accept", "dismiss") else "active"
            if not record or record["status"] != expected:
                raise ValueError(f"This action requires {'a proposed' if expected == 'proposed' else 'an active'} preference.")
            if action == "edit" or "fields" in body:
                record.update(editable_fields(body.get("fields")))
            if action == "delete":
                if record["evidence_refs"]:
                    record["status"] = "dismissed"  # A repeated import must respect this removal.
                else:
                    records.remove(record)
            elif action in ("accept", "dismiss"):
                record["status"] = "active" if action == "accept" else "dismissed"
        store["revision"] += 1
        save_store(path, store)
        return store


def active_preferences(path: Path, domain: str = "", project: str = "", operation: str = ""):
    """Keep the condition visible. A matching scope alone does not satisfy a condition."""
    applicable = {"global": {""}, "domain": {domain}, "project": {project, operation}}
    records = [r for r in read_store(path)["preferences"]
               if r["status"] == "active" and r["scope"]["key"] in applicable[r["scope"]["kind"]]]
    return [{k: r[k] for k in ("scope", "condition", "preference")}
            for r in sorted(records, key=lambda r: tuple(applicable).index(r["scope"]["kind"]))]


def profile_paths(workspace, agent):
    directory = workspace / ".status"
    candidates = [directory / "default.md"]
    if agent:
        if not PROJECT_KEY.fullmatch(agent):
            raise ValueError("Use a stable agent name without path separators.")
        candidates.append(directory / "agents" / (agent + ".md"))
    return [str(path) for path in candidates if path.is_file()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preferences", type=Path, default=preferences_path())
    parser.add_argument("--domain", choices=sorted(DOMAINS), default=None)
    parser.add_argument("--project", help="Exact project or operation key")
    parser.add_argument("--operation", help="Exact operation or delivery series key within the project")
    parser.add_argument("--workspace", type=Path, help="Find applicable .status profiles under this directory")
    parser.add_argument("--agent", help="Stable name for the workspace agent profile")
    args = parser.parse_args()
    if args.agent and not args.workspace:
        parser.error("--agent requires --workspace")
    try:
        project = args.project or (args.workspace.resolve().name if args.workspace else "")
        result = {"preferences": active_preferences(args.preferences, args.domain or "", project, args.operation or "")}
        if args.workspace:
            result["profiles"] = profile_paths(args.workspace, args.agent)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
