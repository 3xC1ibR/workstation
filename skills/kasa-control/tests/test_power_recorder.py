"""Validate read-only sampling and durable evidence without using real plugs."""
import asyncio
import datetime as dt
import importlib.util
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

SCRIPTS = Path(__file__).parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import power_recorder as recorder
from kasa import Module


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.configuration = {"session_id": "test-session", "alias": "daplug", "host": "192.0.2.10", "mac": None}
        self.configuration_path = self.root / "configuration.json"

    def test_numeric_measurements_exclude_private_data_and_nonfinite_values(self):
        energy = SimpleNamespace(current_consumption=6.031, voltage=121.2, current=0.08,
                                 consumption_today=0.02, consumption_this_month=None,
                                 data={"current_power": 6031, "token": "private-value", "invalid": math.nan,
                                       "get_emeter_data": {"power_mw": 6031, "account": "private-value"}})
        result = recorder.meter_values(energy)
        self.assertEqual(result["power_watts"], 6.031)
        self.assertIsNone(result["energy_month_kwh"])
        self.assertNotIn("private-value", result["meter_data"])
        self.assertNotIn("NaN", result["meter_data"])

    def test_network_errors_are_missing_values_not_zero_power(self):
        connection = recorder.connect_database(self.root / "samples.sqlite3")
        self.addCleanup(connection.close)
        recorder.add_sample(connection, self.configuration, time.monotonic(), error_kind="TimeoutError")
        row = connection.execute("SELECT * FROM samples").fetchone()
        self.assertIsNone(row["power_watts"])
        self.assertIsNone(row["outlet_on"])
        self.assertEqual(row["error_kind"], "TimeoutError")
        self.assertEqual((self.root / "samples.sqlite3").stat().st_mode & 0o777, 0o600)

    def test_status_counts_only_observed_power_including_true_zero(self):
        database = self.root / "samples.sqlite3"
        recorder.save_json(self.configuration_path, self.configuration)
        with recorder.connect_database(database) as connection:
            connection.execute("INSERT INTO sessions(id,alias,started_at,planned_end,interval_seconds,status) VALUES ('test-session','daplug','now','later',2,'recording')")
            recorder.add_sample(connection, self.configuration, time.monotonic(), error_kind="TimeoutError")
            recorder.add_sample(connection, self.configuration, time.monotonic())
            recorder.add_sample(connection, self.configuration, time.monotonic(), {"power_watts": 0.0})
        with patch.object(recorder, "paths", return_value=(self.configuration_path, database, "test-label", self.root / "test.plist")), patch.object(recorder.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="state = running")):
            result = recorder.status("daplug")
        self.assertEqual(result["samples"], 3)
        self.assertEqual(result["successful_samples"], 1)
        self.assertEqual(result["min_watts"], 0.0)

    def test_sampling_never_switches_power_and_pins_identity(self):
        energy = SimpleNamespace(current_consumption=5.5, voltage=120, current=0.07,
                                 consumption_today=0, consumption_this_month=0, data={})
        device = SimpleNamespace(alias="daplug", mac="00:11:22:33:44:55", is_on=True,
                                 modules={Module.Energy: energy}, update=AsyncMock(), turn_on=AsyncMock(), turn_off=AsyncMock())
        reader = recorder.MeterReader(self.configuration, self.configuration_path)
        reader.device = device
        sample = asyncio.run(reader.sample())
        self.assertEqual(sample["power_watts"], 5.5)
        self.assertEqual(self.configuration["mac"], device.mac)
        self.assertEqual(json.loads(self.configuration_path.read_text())["mac"], device.mac)
        device.turn_on.assert_not_awaited()
        device.turn_off.assert_not_awaited()

    def test_pinned_identity_rejects_another_device_even_with_same_name(self):
        self.configuration["mac"] = "00:11:22:33:44:55"
        reader = recorder.MeterReader(self.configuration, self.configuration_path)
        reader.device = SimpleNamespace(alias="daplug", mac="66:77:88:99:aa:bb", update=AsyncMock())
        with self.assertRaisesRegex(ValueError, "identity"):
            asyncio.run(reader.sample())

    def test_cancelled_connection_closes_unowned_device(self):
        reader = recorder.MeterReader(self.configuration, self.configuration_path)
        device = SimpleNamespace(update=AsyncMock(side_effect=asyncio.CancelledError), disconnect=AsyncMock())
        with patch.object(recorder, "load_credentials", return_value={"username": "example@example.invalid", "password": "test-only"}), patch.object(recorder.Discover, "discover_single", AsyncMock(return_value=device)):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(reader._connect())
        device.disconnect.assert_awaited_once()

    def test_expired_recording_does_not_access_network(self):
        recorder.save_json(self.configuration_path, {"planned_end": "2020-01-01T00:00:00+00:00"})
        with patch.object(recorder, "MeterReader") as reader:
            self.assertEqual(asyncio.run(recorder.collect(self.configuration_path)), 0)
            reader.assert_not_called()

    def test_recorder_names_cannot_escape_state_directory(self):
        for name in ("../credentials", "a/b", "", "/tmp/recording"):
            with self.assertRaises(ValueError):
                recorder.paths(name)


if __name__ == "__main__":
    unittest.main()
