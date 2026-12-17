"""Run with unittest discovery from this directory. No real launches."""

import plistlib
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import present


class MacPresentation(unittest.TestCase):
    def setUp(self):
        self.options = SimpleNamespace(
            app=None, url=None, bundle_id=None, file=None, check=False
        )
        self.receipt = {"operation": "preflight", "target_type": "app"}

    @patch.object(present, "require_unlocked_console")
    @patch.object(
        present,
        "catalog_entry",
        return_value=(
            "https://host.example:8447",
            {"direct_url": "/applications/reading/?private", "url": "/open/reading"},
        ),
    )
    @patch.object(
        present, "workspace", side_effect=["org.example.Browser", "org.example.Browser"]
    )
    @patch.object(subprocess, "run")
    def test_catalog_opens_once_and_verifies_browser(
        self, run, workspace, lookup, console
    ):
        self.options.app = "reading"
        present.present(self.options, self.receipt)
        self.assertEqual(self.receipt["status"], "foreground")
        self.assertEqual(
            run.call_args.args[0],
            [
                "/usr/bin/open",
                "-b",
                "org.example.Browser",
                "https://host.example:8447/open/reading",
            ],
        )
        self.assertEqual(run.call_count, 1)

    @patch.object(present, "workspace", return_value="org.example.App")
    @patch.object(
        subprocess,
        "check_output",
        return_value=plistlib.dumps({"IOConsoleLocked": True}),
    )
    @patch.object(subprocess, "run")
    def test_lock_blocks_launch(self, run, output, workspace):
        self.options.bundle_id = "org.example.App"
        with self.assertRaises(present.Unavailable):
            present.present(self.options, self.receipt)
        run.assert_not_called()

    @patch.object(present, "require_unlocked_console")
    @patch.object(present, "workspace", return_value="org.example.App")
    @patch.object(subprocess, "run")
    def test_check_is_read_only(self, run, workspace, console):
        self.options.url = "https://example.org/"
        self.options.check = True
        present.present(self.options, self.receipt)
        self.assertEqual(self.receipt["status"], "ready")
        run.assert_not_called()

    def test_rejects_unsafe_targets(self):
        for url in [
            "http://example.org/",
            "file:///tmp/run",
            "javascript:alert(1)",
            "https://name:password@example.org/",
        ]:
            self.options.url = url
            with self.assertRaises(present.Unavailable):
                present.validate(self.options)
        self.options.file = __file__
        with self.assertRaises(present.Unavailable):
            present.present(self.options, self.receipt)
