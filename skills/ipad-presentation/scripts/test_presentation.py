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
            app="reading", device=None, bundle_id=None, check=False, url=None
        )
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
