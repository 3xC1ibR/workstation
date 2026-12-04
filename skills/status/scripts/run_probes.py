#!/usr/bin/env python3
"""Execute deterministic read-only probes for Status operations without LLM turns.

Each probe specification is a JSON document stored in `~/.local/state/agent-status/probes/*.json`
(or passed via `--spec`) with:
  {
    "operation": "holdco-1099-bridge",
    "label": "1099 Bridge funnel & CPA deadline",
    "workspace": "/opt/projects/holdco/autonomous-revenue-48h",
    "command": ["python3", "-c", "..."],  # stdout must be JSON: {"metrics": [{"label": "...", "value": "..."}], "alert": false, "summary": "..."}
    "timeout_seconds": 10
  }

`run_probes.py` resolves the operation identifier in the Status inbox, runs the
read-only command, writes the result atomically to `<inbox>/probes/<operation_id>.json`,
and outputs a summary including any probes whose `alert` flag is True so a
scheduler wakes an agent only when a threshold actually crosses.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

from register_status import OPERATION_KEY, inbox_directory
from status_store import StatusReports, operation_identity, write_json


def default_probes_directory(inbox: Path) -> Path:
    return inbox.parent / "probes"


def validate_spec(spec: dict, source: str = "probe") -> None:
    if not isinstance(spec, dict):
        raise ValueError(f"{source}: probe spec must be a JSON object")
    operation = spec.get("operation")
    if not isinstance(operation, str) or not OPERATION_KEY.fullmatch(operation):
        raise ValueError(f"{source}: 'operation' must be a valid operation key")
    command = spec.get("command")
    if not isinstance(command, list) or not command or not all(isinstance(part, str) and part for part in command):
        raise ValueError(f"{source}: 'command' must be a nonempty list of strings")
    timeout = spec.get("timeout_seconds", 10)
    if type(timeout) is not int or not 1 <= timeout <= 60:
        raise ValueError(f"{source}: 'timeout_seconds' must be an integer between 1 and 60")


def resolve_operation_id(reports: StatusReports, operation_key: str, workspace: str | None = None) -> str:
    for op in reports.operations()["operations"]:
        if (op.get("origin") or {}).get("operation") == operation_key:
            return op["id"]
    return operation_identity({"origin": {"operation": operation_key, "workspace": workspace or "/opt/projects"}, "title": operation_key})


def execute_probe(spec: dict, *, inbox: Path) -> dict:
    validate_spec(spec)
    reports = StatusReports(inbox)
    op_id = resolve_operation_id(reports, spec["operation"], spec.get("workspace"))
    now = datetime.now(timezone.utc).isoformat()
    cwd = spec.get("workspace") if spec.get("workspace") and Path(spec["workspace"]).is_dir() else None
    try:
        completed = subprocess.run(
            spec["command"],
            capture_output=True,
            text=True,
            timeout=spec.get("timeout_seconds", 10),
            stdin=subprocess.DEVNULL,
            cwd=cwd,
        )
        if completed.returncode != 0:
            record = {
                "operation": spec["operation"],
                "operation_id": op_id,
                "label": spec.get("label") or spec["operation"],
                "checked_at": now,
                "ok": False,
                "alert": True,
                "summary": (completed.stderr or completed.stdout or f"Probe exited {completed.returncode}").strip()[:240],
                "metrics": [],
            }
        else:
            payload = json.loads(completed.stdout)
            raw_metrics = payload.get("metrics") or []
            metrics = [
                {"label": str(m["label"])[:60], "value": str(m["value"])[:80]}
                for m in raw_metrics[:6]
                if isinstance(m, dict) and m.get("label") and m.get("value") is not None
            ]
            record = {
                "operation": spec["operation"],
                "operation_id": op_id,
                "label": spec.get("label") or spec["operation"],
                "checked_at": now,
                "ok": True,
                "alert": bool(payload.get("alert")),
                "summary": str(payload.get("summary") or "").strip()[:240] or None,
                "metrics": metrics,
            }
    except (subprocess.TimeoutExpired, ValueError, OSError) as error:
        record = {
            "operation": spec["operation"],
            "operation_id": op_id,
            "label": spec.get("label") or spec["operation"],
            "checked_at": now,
            "ok": False,
            "alert": True,
            "summary": f"Probe failed: {str(error)[:200]}",
            "metrics": [],
        }

    write_json(inbox / "probes" / f"{op_id}.json", record)
    return record


def run_all_probes(*, inbox: Path, probes_dir: Path | None = None, spec_paths: list[Path] | None = None) -> dict:
    directory = probes_dir or default_probes_directory(inbox)
    paths = list(spec_paths) if spec_paths else (sorted(directory.glob("*.json")) if directory.exists() else [])
    results = []
    alerts = []
    for path in paths:
        spec = json.loads(path.read_text(encoding="utf-8"))
        validate_spec(spec, str(path))
        result = execute_probe(spec, inbox=inbox)
        results.append(result)
        if result.get("alert"):
            alerts.append(result)
    return {"checked": len(results), "alert_count": len(alerts), "alerts": alerts, "probes": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inbox", type=Path, default=inbox_directory())
    parser.add_argument("--probes-dir", type=Path, default=None)
    parser.add_argument("--spec", type=Path, action="append", help="Specific probe JSON file(s) to run")
    args = parser.parse_args()
    summary = run_all_probes(
        inbox=args.inbox.expanduser().resolve(),
        probes_dir=args.probes_dir.expanduser().resolve() if args.probes_dir else None,
        spec_paths=[p.expanduser().resolve() for p in args.spec] if args.spec else None,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
