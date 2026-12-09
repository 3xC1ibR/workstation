"""Passive, supervised recording of aggregate smart-plug measurements."""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import importlib.metadata
import logging
import math
import os
from pathlib import Path
import plistlib
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from kasa import Credentials, Discover, Module
from kasa_control import load_credentials, state_directory

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
 id TEXT PRIMARY KEY, alias TEXT NOT NULL, started_at TEXT NOT NULL,
 planned_end TEXT NOT NULL, interval_seconds REAL NOT NULL, finished_at TEXT,
 status TEXT NOT NULL, metadata TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS samples (
 id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, sampled_at TEXT NOT NULL,
 monotonic_seconds REAL NOT NULL, query_seconds REAL NOT NULL, host TEXT,
 outlet_on INTEGER, power_watts REAL, voltage_volts REAL, current_amperes REAL,
 energy_today_kwh REAL, energy_month_kwh REAL, meter_data TEXT, error_kind TEXT
);
CREATE INDEX IF NOT EXISTS samples_session_time ON samples(session_id,sampled_at);
CREATE TABLE IF NOT EXISTS annotations (
 id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, at TEXT NOT NULL,
 text TEXT NOT NULL, source TEXT NOT NULL
);
"""


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def normalize_mac(value: str) -> str:
    return value.replace(":", "").replace("-", "").lower()


def finite(value):
    return float(value) if type(value) in (float, int) and math.isfinite(value) else None


def meter_values(energy) -> dict:
    def read(name):
        try:
            return finite(getattr(energy, name))
        except (AttributeError, ValueError, TypeError):
            return None
    # Restrict retained vendor data to numeric energy fields. Device info, Wi-Fi,
    # account hashes and Matter pairing credentials never enter the recording.
    raw = {}
    try:
        data = energy.data
        for key, value in data.items():
            if finite(value) is not None:
                raw[key] = value
            elif key in ("get_energy_usage", "get_current_power", "get_emeter_data") and isinstance(value, dict):
                raw[key] = {name: item for name, item in value.items() if finite(item) is not None}
    except (AttributeError, ValueError, TypeError):
        pass
    return {"power_watts": read("current_consumption"), "voltage_volts": read("voltage"),
            "current_amperes": read("current"), "energy_today_kwh": read("consumption_today"),
            "energy_month_kwh": read("consumption_this_month"), "meter_data": json.dumps(raw, allow_nan=False)}


def save_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(prefix=".recording-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as handle:
            json.dump(data, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def paths(alias: str) -> tuple[Path, Path, str, Path]:
    slug = alias.casefold()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", slug):
        raise ValueError("Use a recorder name containing lowercase letters, digits and hyphens.")
    root = state_directory() / "recordings"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root.chmod(0o700)
    label = f"com.workstation.kasa-power-recorder.{slug}"
    return root / f"{slug}.json", root / f"{slug}.sqlite3", label, Path.home() / "Library/LaunchAgents" / f"{label}.plist"


def connect_database(path: Path):
    connection = sqlite3.connect(path, timeout=10)
    path.chmod(0o600)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.executescript(SCHEMA)
    return connection


def add_sample(connection, configuration, started, values=None, error_kind=None):
    row = {"session_id": configuration["session_id"], "sampled_at": utc_now().isoformat(),
           "monotonic_seconds": time.monotonic(), "query_seconds": time.monotonic() - started,
           "host": configuration["host"], "outlet_on": None,
           "power_watts": None, "voltage_volts": None, "current_amperes": None,
           "energy_today_kwh": None, "energy_month_kwh": None, "meter_data": None,
           "error_kind": error_kind, **(values or {})}
    columns = list(row)
    with connection:
        connection.execute(f"INSERT INTO samples ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})", list(row.values()))


async def disconnect(device):
    if device is not None:
        try:
            async with asyncio.timeout(2):
                await device.disconnect()
        except Exception:
            pass


class MeterReader:
    """Read-only device access. This class has no relay or configuration methods."""

    def __init__(self, configuration, configuration_path):
        self.configuration, self.configuration_path = configuration, configuration_path
        self.device = None
        self.last_discovery = float("-inf")

    def matches(self, device):
        pinned = self.configuration.get("mac")
        return (normalize_mac(device.mac) == normalize_mac(pinned) if pinned
                else device.alias.casefold() == self.configuration["alias"].casefold())

    async def _connect(self):
        saved = load_credentials()
        if not saved:
            raise ValueError("Configure TP-Link credentials before recording.")
        account = Credentials(saved["username"], saved["password"])
        device = None
        try:
            device = await Discover.discover_single(self.configuration["host"], credentials=account, discovery_timeout=1, timeout=3)
            await device.update()
            if not self.matches(device):
                raise ValueError("Plug identity mismatch.")
            return device
        except asyncio.CancelledError:
            await disconnect(device)
            raise
        except Exception:
            await disconnect(device)
            if time.monotonic() - self.last_discovery < 30:
                raise
        self.last_discovery = time.monotonic()
        found = await Discover.discover(credentials=account, discovery_timeout=2, timeout=3)
        selected = None
        try:
            for host, candidate in found.items():
                try:
                    await candidate.update()
                    if self.matches(candidate):
                        selected = candidate
                        self.configuration["host"] = host
                        save_json(self.configuration_path, self.configuration)
                        break
                except Exception:
                    continue
            if selected is None:
                raise ConnectionError("Target plug not found.")
            return selected
        finally:
            for candidate in found.values():
                if candidate is not selected:
                    await disconnect(candidate)

    async def sample(self):
        if self.device is None:
            self.device = await self._connect()
        await self.device.update()
        if not self.matches(self.device):
            raise ValueError("Plug identity mismatch.")
        if not self.configuration.get("mac"):
            self.configuration["mac"] = self.device.mac
            save_json(self.configuration_path, self.configuration)
        energy = self.device.modules.get(Module.Energy)
        if energy is None:
            raise ValueError("Target has no energy meter.")
        return {"outlet_on": int(bool(self.device.is_on)), **meter_values(energy)}


async def collect(configuration_path: Path) -> int:
    configuration = json.loads(configuration_path.read_text())
    deadline = dt.datetime.fromisoformat(configuration["planned_end"])
    if utc_now() >= deadline:
        return 0
    database = Path(configuration["database"])
    connection = connect_database(database)
    stopped = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stopped.set())
    logging.getLogger("kasa").setLevel(logging.CRITICAL)
    reader = MeterReader(configuration, configuration_path)
    assertion = None
    try:
        if sys.platform == "darwin":
            assertion = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with connection:
            connection.execute("UPDATE sessions SET status='recording' WHERE id=?", (configuration["session_id"],))
        identity_saved = False
        while not stopped.is_set() and utc_now() < deadline:
            started = time.monotonic()
            try:
                async with asyncio.timeout(10):
                    values = await reader.sample()
                if not identity_saved:
                    info = reader.device.hw_info
                    metadata = {"mac": configuration["mac"], "model": reader.device.model,
                                "hardware_version": info.get("hw_ver"), "firmware_version": info.get("sw_ver"),
                                "python_kasa_version": importlib.metadata.version("python-kasa"),
                                "units": {"power_watts": "W", "voltage_volts": "V", "current_amperes": "A", "energy_today_kwh": "kWh", "energy_month_kwh": "kWh"},
                                "raw_meter_data": "Numeric vendor energy fields only; preserve their original field names and units."}
                    with connection:
                        connection.execute("UPDATE sessions SET metadata=? WHERE id=?", (json.dumps(metadata), configuration["session_id"]))
                    identity_saved = True
                add_sample(connection, configuration, started, values)
            except Exception as error:
                # Exception strings can contain authentication details; retain only
                # their class. Missing readings remain NULL instead of false zeroes.
                add_sample(connection, configuration, started, error_kind=type(error).__name__)
                await disconnect(reader.device)
                reader.device = None
            wait_until = started + configuration["interval_seconds"]
            while not stopped.is_set() and utc_now() < deadline and time.monotonic() < wait_until:
                await asyncio.sleep(min(0.5, max(0, wait_until - time.monotonic())))
    finally:
        await disconnect(reader.device)
        if assertion:
            assertion.terminate()
            assertion.wait(timeout=2)
        with connection:
            connection.execute("UPDATE sessions SET status=?,finished_at=? WHERE id=?",
                               ("stopped" if stopped.is_set() else "finished", utc_now().isoformat(), configuration["session_id"]))
        connection.close()
    return 0


def status(alias: str) -> dict:
    configuration_path, database, label, _ = paths(alias)
    if not configuration_path.exists():
        return {"configured": False, "alias": alias}
    configuration = json.loads(configuration_path.read_text())
    with connect_database(database) as connection:
        summary = dict(connection.execute("SELECT count(*) samples, coalesce(sum(error_kind IS NULL AND power_watts IS NOT NULL),0) successful_samples, min(sampled_at) first_sample_at, max(sampled_at) last_sample_at, min(power_watts) min_watts, max(power_watts) max_watts FROM samples WHERE session_id=?", (configuration["session_id"],)).fetchone())
        latest = connection.execute("SELECT sampled_at,power_watts,voltage_volts,current_amperes,error_kind FROM samples WHERE session_id=? ORDER BY id DESC LIMIT 1", (configuration["session_id"],)).fetchone()
        session = dict(connection.execute("SELECT * FROM sessions WHERE id=?", (configuration["session_id"],)).fetchone())
    service = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{label}"], capture_output=True, text=True)
    return {"configured": True, "running": service.returncode == 0 and "state = running" in service.stdout,
            "database": str(database), "session": session, **summary, "latest": dict(latest) if latest else None}


def start(args) -> dict:
    configuration_path, database, label, plist = paths(args.alias)
    if configuration_path.exists():
        prior = json.loads(configuration_path.read_text())
        if utc_now() < dt.datetime.fromisoformat(prior["planned_end"]):
            existing = status(args.alias)
            if existing["running"]:
                return existing
            configuration = prior
        else:
            configuration = None
    else:
        configuration = None
    if configuration is None:
        now = utc_now()
        configuration = {"session_id": str(uuid.uuid4()), "alias": args.alias, "host": args.host,
                         "started_at": now.isoformat(), "planned_end": (now + dt.timedelta(hours=args.hours)).isoformat(),
                         "interval_seconds": args.interval, "database": str(database), "mac": None}
        with connect_database(database) as connection:
            connection.execute("INSERT INTO sessions (id,alias,started_at,planned_end,interval_seconds,status) VALUES (?,?,?,?,?,'created')",
                               tuple(configuration[key] for key in ("session_id", "alias", "started_at", "planned_end", "interval_seconds")))
            if args.note:
                connection.execute("INSERT INTO annotations(session_id,at,text,source) VALUES (?,?,?,'user_report')",
                                   (configuration["session_id"], now.isoformat(), args.note))
        save_json(configuration_path, configuration)
    plist.parent.mkdir(parents=True, exist_ok=True)
    definition = {"Label": label, "ProgramArguments": [sys.executable, str(Path(__file__).resolve()), "collect", "--config", str(configuration_path)],
                  "RunAtLoad": True, "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": 30,
                  "EnvironmentVariables": {"HOME": str(Path.home()), "KASA_CONTROL_STATE_DIRECTORY": str(state_directory())},
                  "WorkingDirectory": str(state_directory()), "StandardOutPath": "/dev/null", "StandardErrorPath": "/dev/null", "ProcessType": "Background"}
    plist.write_bytes(plistlib.dumps(definition))
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{label}"], capture_output=True)
    subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist)], check=True, capture_output=True)
    return status(args.alias)


def main(arguments=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    begin = commands.add_parser("start")
    begin.add_argument("--alias", required=True)
    begin.add_argument("--host", required=True)
    begin.add_argument("--hours", type=float, default=48)
    begin.add_argument("--interval", type=float, default=2)
    begin.add_argument("--note")
    worker = commands.add_parser("collect")
    worker.add_argument("--config", type=Path, required=True)
    for name in ("status", "stop", "note"):
        command = commands.add_parser(name)
        command.add_argument("--alias", required=True)
        if name == "note":
            command.add_argument("--text", required=True)
    args = parser.parse_args(arguments)
    if args.command == "collect":
        return asyncio.run(collect(args.config))
    if args.command == "start":
        if not math.isfinite(args.hours) or args.hours <= 0 or not math.isfinite(args.interval) or args.interval < 1:
            raise ValueError("Choose a positive duration and an interval of at least one second.")
        result = start(args)
    elif args.command == "status":
        result = status(args.alias)
    elif args.command == "stop":
        _, _, label, plist = paths(args.alias)
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{label}"], capture_output=True)
        plist.unlink(missing_ok=True)
        result = status(args.alias)
    else:
        configuration_path, database, _, _ = paths(args.alias)
        configuration = json.loads(configuration_path.read_text())
        with connect_database(database) as connection:
            connection.execute("INSERT INTO annotations(session_id,at,text,source) VALUES (?,?,?,'user_report')",
                               (configuration["session_id"], utc_now().isoformat(), args.text))
        result = {"saved": True}
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f"Power recorder failed ({type(error).__name__}); use record status to inspect the recording.", file=sys.stderr)
        raise SystemExit(1) from None
