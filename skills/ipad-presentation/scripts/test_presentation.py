"""Run with unittest discovery from this directory. No real launches."""

import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import present


def device(family, identifier):
    return {
        "hardwareProperties": {"productType": family},
        "identifier": identifier,
        "connectionProperties": {
            "pairingState": "paired",
            "tunnelState": "connected",
            "transportType": "localNetwork",
        },
        "deviceProperties": {"developerModeStatus": "enabled"},
    }


class IPadPresentation(unittest.TestCase):
    def setUp(self):
        self.tablet = device("iPad13,1", "tablet")
        self.phone = device("iPhone16,1", "phone")
        self.options = SimpleNamespace(
            app="reading", device=None, bundle_id=None, check=False, url=None, requested=False
        )
        self.home = patch.object(present, "home_use", return_value="unknown").start()
        self.addCleanup(patch.stopall)
        self.receipt = {"operation": "preflight"}
        self.commands = []
        self.locked = False

    def control(self, *args, **kwargs):
        self.commands.append(args)
        if args[:2] == ("list", "devices"):
            return {"devices": [self.phone, self.tablet]}
        self.assertEqual(args[args.index("--device") + 1], "tablet")
        if args[2] == "lockState":
            return {"passcodeRequired": self.locked, "unlockedSinceBoot": True}
        if args[2] == "apps":
            return {"apps": [{"bundleIdentifier": "com.rqm.apphub"}]}
        self.assertEqual(args[2], "launch")
        return {}

    def launches(self):
        return [args for args in self.commands if "launch" in args]

    def test_failed_lock_read_keeps_stage_and_safe_code(self):
        import io
        import json
        import sqlite3
        import sys
        import tempfile
        from contextlib import redirect_stdout
        from pathlib import Path

        devices = {"info": {"outcome": "success"}, "result": {"devices": [self.tablet]}}
        error = {"error": {"code": 4010, "description": "private"}}
        with (tempfile.TemporaryDirectory() as directory,
              patch.object(Path, "home", return_value=Path(directory)),
              patch.object(sys, "argv", ["present", "--check", "--app", "reading"]),
              patch.object(present, "catalog_entry", return_value=("", {})),
              patch.object(subprocess, "run", side_effect=[
                  subprocess.CompletedProcess([], 0, json.dumps(devices).encode(), b""),
                  subprocess.CompletedProcess([], 1, json.dumps(error).encode(), b"private"),
              ]) as command, redirect_stdout(io.StringIO()) as output):
            self.assertEqual(present.main(), 1)
            self.assertEqual(command.call_count, 2)
            receipt = json.loads(output.getvalue())
            self.assertEqual(receipt["operation"], "preflight")
            self.assertNotIn("private", output.getvalue())
            ledger = sqlite3.connect(Path(directory) / ".local/state/ipad-presentation/failures.sqlite3")
            try:
                reason, = ledger.execute("SELECT reason FROM failures").fetchone()
            finally:
                ledger.close()
            self.assertEqual(reason, receipt["reason"])
            self.assertIn("lock state", reason)
            self.assertIn("4010", reason)

    @patch.object(present, "control")
    def test_ambiguous_or_non_tablet_is_never_selected(self, call):
        call.return_value = {
            "devices": [self.phone, self.tablet, device("iPad14,1", "other")]
        }
        for choice in [None, "phone"]:
            with self.assertRaises(present.Unavailable):
                present.select_ipad(choice)
        self.assertEqual(present.select_ipad("tablet"), self.tablet)

    @patch.object(present, "catalog_entry", return_value=("", {}))
    def test_lock_reasons_remain_distinct_without_launching(self, catalog):
        for lock, reason in [
            ({"passcodeRequired": True}, "requires a passcode"),
            ({"unlockedSinceBoot": False}, "since startup"),
            ({}, "unknown"),
        ]:
            with (patch.object(present, "select_ipad", return_value=self.tablet),
                  patch.object(present, "control", return_value=lock) as command,
                  self.assertRaisesRegex(present.Unavailable, reason)):
                present.present(self.options, self.receipt)
            command.assert_called_once_with("device", "info", "lockState", "--device", "tablet")

    @patch.object(present, "catalog_entry", return_value=("", {}))
    def test_locked_and_check_never_launch(self, catalog):
        with patch.object(present, "control", self.control):
            self.locked = True
            with self.assertRaises(present.Unavailable):
                present.present(self.options, self.receipt)
            self.locked = False
            self.options.check = True
            present.present(self.options, self.receipt)
        self.assertEqual(self.receipt["status"], "ready")
        self.assertFalse(self.launches())

    @patch.object(present, "catalog_entry", return_value=("", {}))
    def test_home_in_use_keeps_the_screen_unless_requested(self, catalog):
        self.home.return_value = {"in_use": True, "home_in_front": True, "surface": "browser"}
        for check in (True, False):
            self.options.check = check
            with patch.object(present, "control", self.control):
                present.present(self.options, self.receipt)
            self.assertEqual(self.receipt["status"], "in_use")
            self.assertFalse(self.launches())
        self.options.app, self.options.bundle_id = None, "com.rqm.apphub"
        self.options.requested = True
        with patch.object(present, "control", self.control):
            present.present(self.options, self.receipt)
        self.assertEqual(self.receipt["status"], "accepted")
        self.assertEqual(len(self.launches()), 1)

    @patch.object(
        present,
        "catalog_entry",
        side_effect=[
            ("", {"open_count": 1}),
            ("", {"open_count": 2, "last_opened_at": "2026-01-01T00:00:04Z"}),
        ],
    )
    @patch.object(present.time, "time", return_value=1767225600)
    def test_launch_with_fresh_open(self, clock, catalog):
        with patch.object(present, "control", self.control):
            present.present(self.options, self.receipt)
        self.assertEqual(len(self.launches()), 1)
        self.assertIn("rqm-apphub://open/reading", self.launches()[0])
        self.assertEqual(self.receipt["status"], "opened")

    @patch.object(present, "catalog_entry", return_value=("", {"open_count": 3}))
    @patch.object(present.time, "monotonic", side_effect=[0, 1, 10])
    @patch.object(present.time, "sleep")
    def test_missing_receipt_never_relaunches(self, sleep, clock, catalog):
        with (
            patch.object(present, "control", self.control),
            self.assertRaises(present.Unavailable),
        ):
            present.present(self.options, self.receipt)
        self.assertEqual(len(self.launches()), 1)
        self.assertTrue(self.receipt["launch_accepted"])

    def test_unreadable_home_use_is_unknown(self):
        patch.stopall()
        for status, body in [(503, b"{}"), (200, b"<html>"), (200, b'{"in_use": null}'), (200, b"[]")]:
            with patch.object(present, "HTTPConnection") as connection:
                response = connection.return_value.getresponse.return_value
                response.status, response.read.return_value = status, body
                self.assertEqual(present.home_use(), "unknown")
        with patch.object(present, "HTTPConnection") as connection:
            connection.return_value.request.side_effect = ConnectionRefusedError
            self.assertEqual(present.home_use(), "unknown")

    @patch.object(
        subprocess,
        "run",
        return_value=subprocess.CompletedProcess(
            [], 0, b'{"info":{"outcome":"success"},"result":{}}', b""
        ),
    )
    def test_launch_environment(self, run):
        with patch.dict(present.os.environ, {"DEVICECTL_CHILD_SAMPLE": "private"}):
            present.control("list", "devices")
        self.assertNotIn("DEVICECTL_CHILD_SAMPLE", run.call_args.kwargs["env"])
