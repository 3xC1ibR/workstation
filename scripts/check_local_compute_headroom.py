#!/usr/bin/env python3
"""Measure local macOS capacity before admitting a heavy compute workload."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import subprocess
import time

GIB = 1024 ** 3
EX_TEMPFAIL = getattr(os, "EX_TEMPFAIL", 75)
DEFER_ACTION = "offload_remote_or_defer_to_sleep"
CACHE_DIRECTORY = Path.home() / ".local/state/agent-os"
SLEEP_CACHES = (CACHE_DIRECTORY / "transition-watcher/state.json",
                CACHE_DIRECTORY / "rook/transition_watcher_state.json",
                CACHE_DIRECTORY / "rook/day_frame.json")


@dataclass(frozen=True)
class Limits:
    minimum_idle_seconds: int
    minimum_memory_free_percent: int
    minimum_swap_free_bytes: int
    maximum_swap_used_percent: int
    maximum_wired_bytes: int


PROFILES = {
    "metal-inference": Limits(900, 35, 2 * GIB, 75, 7 * GIB),
    "browser-suite": Limits(0, 20, GIB, 90, 9 * GIB),
    "heavy-build": Limits(0, 25, GIB, 85, 8 * GIB),
}

PROCESS_PATTERNS = {
    "metal-inference": r"llama-server(?:-[\w.-]+)?|mlx(?:[_-][\w.-]+)?",
    "browser-suite": r"chromium(?:[_-][\w.-]+)?|chrome-headless-shell|playwright(?:[_-][\w.-]+)?",
    "heavy-build": r"swiftc|swift-frontend",
}


def required_match(pattern, output, flags=0):
    match = re.search(pattern, output, flags)
    if match is None:
        raise ValueError("Required counter absent")
    return match


def parse_vm_stat(output):
    page_size = int(required_match(r"page size of (\d+) bytes", output)[1])
    names = {
        "Pages free": "free_bytes",
        "Pages speculative": "speculative_bytes",
        "Pages occupied by compressor": "compressor_bytes",
        "Pages wired down": "wired_bytes",
    }
    return {key: int(required_match(rf"^{name}:\s*(\d+)\.?$", output, re.M)[1]) * page_size
            for name, key in names.items()}


def parse_swap(output):
    values = {}
    for key in ("total", "used", "free"):
        match = required_match(rf"\b{key}\s*=\s*([\d.]+)\s*([BKMGTP])", output, re.I)
        values[key + "_bytes"] = round(float(match[1]) * 1024 ** "BKMGTP".index(match[2].upper()))
    total = values["total_bytes"]
    if values["used_bytes"] > total or values["free_bytes"] > total:
        raise ValueError("Invalid swap counters")
    values["used_percent"] = 100 * values["used_bytes"] / total if total else 0.0
    return values


def parse_memory_pressure(output):
    percent = int(required_match(r"System-wide memory free percentage:\s*(\d+)%", output)[1])
    if not 0 <= percent <= 100:
        raise ValueError("Invalid memory pressure percentage")
    return percent


def parse_idle(output):
    return int(required_match(r'"HIDIdleTime"\s*=\s*(\d+)', output)[1]) / 1_000_000_000


def parse_processes(output):
    processes = {profile: [] for profile in PROCESS_PATTERNS}
    for line in output.splitlines():
        match = re.match(r"\s*(\d+)\s+(.+)", line)
        if not match:
            continue
        pid, command = match.groups()
        executable, _, arguments = command.partition(" ")
        name = Path(executable).name
        for profile, pattern in PROCESS_PATTERNS.items():
            direct = re.fullmatch(pattern, name, re.I)
            python_module = (profile == "metal-inference" and name.startswith("python")
                             and re.match(r"(?:-m\s+|(?:\S*/)?)(?:mlx(?:[_\.][\w.-]+)?)(?:\s|$)", arguments))
            browser_driver = (profile == "browser-suite" and name in {"node", "npx"}
                              and re.match(r"(?:\S*[/-])?playwright(?:/|\s|$)", arguments))
            test_chrome = (profile == "browser-suite" and name == "Google"
                           and "Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing" in command)
            if direct or python_module or browser_driver or test_chrome:
                processes[profile].append(int(pid))
    return processes


def read_sleep_cache(path, now=None):
    """Return a recent cached category when a local publisher supplies one."""
    now = now or datetime.now(timezone.utc)
    try:
        with path.open("rb") as stream:
            data = json.loads(stream.read(1024 * 1024 + 1))
        if not isinstance(data, dict):
            return None
        watcher = data.get("remote_cache")
        if isinstance(watcher, dict) and "entry" in watcher:
            current = watcher["entry"]
            observed = watcher.get("sampled_at")
        else:
            current = data.get("current_timer") or data.get("current_activity") or data.get("toggl") or data.get("current") or data
            observed = data.get("observed_at") or data.get("fetched_at") or data.get("updated_at")
        if current is not None and not isinstance(current, dict):
            return None
        if isinstance(observed, str):
            observed = datetime.fromisoformat(observed.replace("Z", "+00:00"))
        elif type(observed) in (int, float):
            observed = datetime.fromtimestamp(observed, timezone.utc)
        if not isinstance(observed, datetime) or observed.tzinfo is None:
            return None
        age = (now - observed).total_seconds()
        if not 0 <= age <= 600:
            return None
        if current is None:
            return {"state": "no_timer", "observed_at": observed.isoformat()}
        activity = current.get("project_name") or current.get("category") or current.get("description") or current.get("activity")
        if not isinstance(activity, str) or not activity.strip():
            return None
        return {"state": "sleep" if activity.strip().casefold() == "sleep" else "other",
                "observed_at": observed.isoformat()}
    except (OSError, ValueError, OverflowError):
        return None


def run_probe(command):
    return subprocess.run(command, capture_output=True, text=True, check=True, timeout=3,
                          env={**os.environ, "LC_ALL": "C"}).stdout


def measure(run=run_probe, sleep_cache=None):
    probes = {
        "vm_stat": (("/usr/bin/vm_stat",), parse_vm_stat),
        "swap": (("/usr/sbin/sysctl", "-n", "vm.swapusage"), parse_swap),
        "memory_free_percent": (("/usr/bin/memory_pressure", "-Q"), parse_memory_pressure),
        "hid_idle_seconds": (("/usr/sbin/ioreg", "-r", "-c", "IOHIDSystem", "-l", "-d", "1"), parse_idle),
        "heavy_processes": (("/bin/ps", "-ww", "-axo", "pid=,args="), parse_processes),
    }
    metrics = {}
    errors = []
    for key, (command, parse) in probes.items():
        try:
            metrics[key] = parse(run(command))
        except (OSError, subprocess.SubprocessError, ValueError):
            metrics[key] = None
            errors.append(key)
    candidates = (sleep_cache.expanduser(),) if sleep_cache else SLEEP_CACHES
    cached = [state for path in candidates if (state := read_sleep_cache(path))]
    metrics["cached_activity"] = max(cached, key=lambda state: datetime.fromisoformat(state["observed_at"]), default=None)
    return metrics, errors


def evaluate(profile, metrics, limits=None, *, errors=(), allow_interactive=False):
    """Evaluate one measurement using the selected profile and explicit limits."""
    limits = limits or PROFILES[profile]
    reasons = []
    idle_required = limits.minimum_idle_seconds > 0 and not allow_interactive
    required = ("vm_stat", "swap", "memory_free_percent", "heavy_processes")
    if idle_required:
        required += ("hid_idle_seconds",)
    missing = [key for key in required if metrics.get(key) is None]
    if missing:
        reasons.append("required_measurement_unavailable")
    idle = metrics.get("hid_idle_seconds")
    if idle_required and idle is not None and idle < limits.minimum_idle_seconds:
        reasons.append("interactive_activity")
    vm = metrics.get("vm_stat")
    if vm and vm["wired_bytes"] > limits.maximum_wired_bytes:
        reasons.append("wired_memory_limit")
    pressure = metrics.get("memory_free_percent")
    if pressure is not None and pressure < limits.minimum_memory_free_percent:
        reasons.append("memory_pressure")
    swap = metrics.get("swap")
    if swap and (swap["used_percent"] > limits.maximum_swap_used_percent or
                 (swap["total_bytes"] and swap["free_bytes"] < limits.minimum_swap_free_bytes)):
        reasons.append("swap_pressure")
    processes = metrics.get("heavy_processes")
    if processes and (processes["metal-inference"] or processes[profile]):
        reasons.append("heavy_workload_running")
    return {"profile": profile, "admitted": not reasons, "reason": reasons[0] if reasons else "headroom_available",
            "reasons": reasons, "recommended_action": DEFER_ACTION if reasons else None,
            "limits": asdict(limits), "measurements": metrics, "unavailable_measurements": sorted(set(errors) | set(missing))}


def await_admission(profile, limits, allow_interactive, sleep_cache, timeout, *,
                    collect=measure, clock=time.monotonic, pause=time.sleep):
    deadline = clock() + timeout
    delay = 1
    while True:
        metrics, errors = collect(sleep_cache=sleep_cache)
        result = evaluate(profile, metrics, limits, errors=errors, allow_interactive=allow_interactive)
        remaining = deadline - clock()
        if result["admitted"] or remaining <= 0:
            return result
        pause(min(delay, remaining))
        if clock() >= deadline:
            return result
        delay = min(60, 2 * delay)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=PROFILES, required=True)
    parser.add_argument("--allow-interactive", action="store_true", help="Bypass the HID idle requirement")
    parser.add_argument("--sleep-cache", type=Path, help="Optional read-only local watcher or frame cache")
    parser.add_argument("--wait", action="store_true", help="Repeat deferred checks with exponential backoff")
    parser.add_argument("--timeout", type=float, help="Wait limit in seconds (default: 300 with --wait)")
    for name in Limits.__dataclass_fields__:
        parser.add_argument("--" + name.replace("_", "-"), type=int)
    args = parser.parse_args(argv)
    if args.timeout is not None and (not args.wait or not math.isfinite(args.timeout) or args.timeout < 0):
        parser.error("--timeout requires --wait and a finite nonnegative value")
    overrides = {name: getattr(args, name) for name in Limits.__dataclass_fields__ if getattr(args, name) is not None}
    for name, value in overrides.items():
        if value < 0 or (name.endswith("_percent") and value > 100):
            parser.error("Invalid limit for --" + name.replace("_", "-"))
    limits = replace(PROFILES[args.profile], **overrides)
    timeout = (300 if args.timeout is None else args.timeout) if args.wait else 0
    result = await_admission(args.profile, limits, args.allow_interactive, args.sleep_cache, timeout)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["admitted"] else EX_TEMPFAIL


if __name__ == "__main__":
    raise SystemExit(main())
