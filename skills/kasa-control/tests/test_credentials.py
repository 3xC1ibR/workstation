"""Verify credential handling without contacting or switching a real plug."""

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch


specification = importlib.util.spec_from_file_location(
    "kasa_control", Path(__file__).parents[1] / "scripts/kasa_control.py"
)
control = importlib.util.module_from_spec(specification)
specification.loader.exec_module(control)


class CredentialTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        environment = {key: value for key, value in os.environ.items() if key not in ("KASA_USERNAME", "KASA_PASSWORD")}
        environment["KASA_CONTROL_STATE_DIRECTORY"] = self.directory.name
        self.environment = patch.dict(os.environ, environment, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_storage_permissions_and_environment(self):
        control.save_credentials("example@example.invalid", "private-test-value")
        self.assertEqual(stat.S_IMODE(control.credentials_path().stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(control.state_directory().stat().st_mode), 0o700)
        environment = control.command_environment()
        self.assertEqual(environment["KASA_PASSWORD"], "private-test-value")
        self.assertNotIn("KASA_PASSWORD", os.environ)

    def test_insecure_permissions_are_rejected(self):
        control.save_credentials("example@example.invalid", "private-test-value")
        control.credentials_path().chmod(0o644)
        with self.assertRaisesRegex(ValueError, "mode 600"):
            control.load_credentials()

    def test_partial_environment_credentials_are_rejected(self):
        os.environ["KASA_USERNAME"] = "example@example.invalid"
        with self.assertRaisesRegex(ValueError, "both"):
            control.command_environment()

    def test_doctor_output_does_not_disclose_credentials(self):
        control.save_credentials("example@example.invalid", "private-test-value")
        output = io.StringIO()
        with patch.object(sys, "argv", ["kasa-control", "doctor"]), contextlib.redirect_stdout(output):
            self.assertEqual(control.main(), 0)
        self.assertTrue(json.loads(output.getvalue())["credentials_configured"])
        self.assertNotIn("private-test-value", output.getvalue())
        self.assertNotIn("example@example.invalid", output.getvalue())

    def test_run_passes_secrets_only_in_environment(self):
        control.save_credentials("example@example.invalid", "private-test-value")
        with patch.object(sys, "argv", ["kasa-control", "run", "--host", "192.0.2.1", "state"]), patch.object(control.os, "execve", side_effect=SystemExit) as execute:
            with self.assertRaises(SystemExit):
                control.main()
        _, arguments, environment = execute.call_args.args
        self.assertEqual(arguments[1:], ["-m", "kasa.cli", "--host", "192.0.2.1", "state"])
        self.assertNotIn("private-test-value", arguments)
        self.assertEqual(environment["KASA_PASSWORD"], "private-test-value")


if __name__ == "__main__":
    unittest.main()
