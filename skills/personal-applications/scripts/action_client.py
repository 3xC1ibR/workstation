"""Local client for explicitly installed owners. Never run commands from discovery."""

import argparse
import json
import re
import sys
import uuid
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def validated(kind, value):
    if isinstance(kind, list):
        return any(type(value) is type(choice) and value == choice for choice in kind)
    if kind == "id":
        return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value)
    if kind == "uuid":
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    if kind == "set":
        return (
            isinstance(value, dict)
            and set(value) == {"value", "load", "unit"}
            and validated("int:1:999", value["value"])
            and (
                (value["load"] is None and value["unit"] is None)
                or (
                    validated("number:0.01:22044.02", value["load"])
                    and value["unit"] == "lb"
                )
            )
        )
    if kind == "bool":
        return type(value) is bool
    if kind.startswith("text:"):
        return (
            isinstance(value, str)
            and 0 < len(value.strip())
            and len(value) <= int(kind.split(":")[1])
        )
    name, low, high = kind.split(":")
    return (
        type(value) is int or (name == "number" and type(value) is float)
    ) and float(low) <= value <= float(high)


def prepare(spec, values, request_id):
    fields = spec.get("fields", {})
    if not isinstance(values, dict) or values.keys() - fields.keys():
        raise ValueError("Unexpected fields. See capabilities.")
    data = {**spec.get("defaults", {}), **values}
    for field, kind in fields.items():
        if not validated(kind, data.get(field)):
            raise ValueError("Invalid or missing " + field)
    path = spec["path"]
    for key in fields:
        marker = "{" + key + "}"
        if marker in path:
            path = path.replace(marker, str(data.pop(key)))
    data.update(spec.get("fixed", {}))
    if spec.get("identity"):
        data[spec["identity"]] = (
            request_id.hex if spec.get("compact") else str(request_id)
        )
    return path, data


def main(directory, port, transform=None):
    manifest = json.loads(
        (Path(directory).resolve().parent / "interfaces.json").read_text()
    )
    parser = argparse.ArgumentParser(description=manifest["owner"] + " actions")
    operations = manifest["actions"]["operations"]
    parser.add_argument("operation", choices=["capabilities", "history", *operations])
    parser.add_argument(
        "arguments", nargs="?", default="{}", help="JSON object or - for stdin"
    )
    parser.add_argument("--request-id", type=uuid.UUID, default=uuid.uuid4())
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--after", type=int, default=0)
    parser.add_argument(
        "--limit", type=int, choices=range(1, 201), metavar="1..200", default=50
    )
    args = parser.parse_args()
    if args.operation == "capabilities":
        print(json.dumps(manifest, indent=2))
        return
    key = str(args.request_id)
    try:
        if args.operation == "history":
            spec = {
                "method": "GET",
                "path": f"action-history?after={args.after}&limit={args.limit}",
            }
        else:
            spec = operations[args.operation]
        values = (
            json.load(sys.stdin)
            if args.arguments == "-"
            else json.loads(args.arguments)
        )
        path, data = prepare(spec, values, args.request_id)
        method = spec.get("method", "POST")
        if args.dry_run:
            print(
                json.dumps(
                    dict(
                        requestId=key,
                        operation=args.operation,
                        fields=list(data),
                        sent=False,
                    )
                )
            )
            return
        if transform:
            data = transform(data)
        headers = {
            "Content-Type": "application/json",
            "X-Action-Source": "agent",
            "X-Request-Id": key,
            **manifest["actions"].get("headers", {}),
        }
        base = f"http://127.0.0.1:{port}/"
        if manifest["owner"] == "film-recommender":
            headers["Origin"] = base.rstrip("/")
        request = Request(
            base + path,
            None if method == "GET" else json.dumps(data).encode(),
            headers,
            method=method,
        )
        with urlopen(request, timeout=125) as response:
            result = json.load(response)
            print(
                json.dumps(
                    dict(requestId=key, status=response.status, result=result),
                    ensure_ascii=False,
                )
            )
    except HTTPError as error:
        print(
            json.dumps(
                dict(
                    requestId=key,
                    status=error.code,
                    error="Check current state and action history.",
                )
            )
        )
        sys.exit(1)
    except (ValueError, TypeError, OSError) as error:
        print(
            json.dumps(
                dict(
                    requestId=key,
                    error=type(error).__name__,
                    operation=args.operation,
                    detail=str(error)
                    if type(error) is ValueError
                    else "Check input or owner availability.",
                )
            )
        )
        sys.exit(1)
