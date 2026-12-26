#!/usr/bin/env python3
"""Tests for the personal application definition-of-done checker."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import application_check
from application_check import ApplicationReport, MachineState


def machine(parents: dict[int, int], commands: dict[int, str]) -> MachineState:
    """A MachineState with a fixed process table and no live probing."""
    state = object.__new__(MachineState)
    state.parents = parents
    state.commands = commands
    state.listeners, state.jobs, state.routes = [], [], []
    state.registry = {"applications": {}, "preferences": {}}
    state.backup_sources = set()
    return state


class ApplicationCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = Path(self.tmp.name) / "example"
        self.app.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *arguments: str) -> None:
        subprocess.run(["git", "-C", str(self.app), *arguments], check=True, capture_output=True)

    def write(self, relative: str, text: str = "x") -> None:
        path = self.app / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_runtime_data_ignores_reproducible_and_disposable_paths(self):
        self.git("init", "-q")
        self.write(".gitignore", "data/\nnode_modules/\ndist-single/\nlogs/\nartifacts/\nstate.json\n.scratch/\n")
        self.write("data/goals.json", "{}")
        self.write("state.json", "{}")
        self.write("node_modules/package/index.js")
        self.write("dist-single/index.html")
        self.write("logs/server.log")
        self.write("artifacts/screens/home.png")
        self.write(".scratch/probe.json", "{}")
        found = application_check.runtime_data_in_repository(self.app)
        self.assertEqual(sorted(found), ["data/", "state.json"])

    def test_runtime_requires_lockfiles_for_declared_dependencies(self):
        state = machine({}, {})
        self.write("server/pyproject.toml", "[project]\nname='x'\n")
        self.write("tools/package.json", json.dumps({"scripts": {"build": "true"}}))
        report = ApplicationReport("example", str(self.app))
        application_check.check_runtime(report, state, self.app, [], [])
        self.assertEqual(report.status, "FAIL")
        self.assertIn("server/pyproject.toml has no lockfile", report.checks[0].detail)
        self.assertNotIn("package.json", report.checks[0].detail)

        self.write("server/uv.lock", "")
        report = ApplicationReport("example", str(self.app))
        application_check.check_runtime(report, state, self.app, [], [])
        self.assertEqual(report.status, "PASS")

    def test_feedback_inheritance_does_not_mask_missing_direct_integration(self):
        state = machine({}, {})
        state.registry["applications"] = {"example": {"kind": "hosted_static"}, "direct": {"kind": "external_service"}}
        self.git("init", "-q")
        report = ApplicationReport("example", str(self.app), launcher_ids=["example"])
        application_check.check_feedback(report, state, self.app)
        self.assertEqual(report.status, "PASS")
        report = ApplicationReport("example", str(self.app), launcher_ids=["example", "direct"])
        application_check.check_feedback(report, state, self.app)
        self.assertEqual(report.status, "FAIL")
        self.write("index.html", '<script src="https://hub.test/sdk/feedback.js" data-application="example"></script>')
        self.git("add", "index.html")
        report = ApplicationReport("example", str(self.app), launcher_ids=["example", "direct"])
        application_check.check_feedback(report, state, self.app)
        self.assertEqual(report.status, "PASS")

    def test_runtime_rejects_built_in_python(self):
        state = machine({}, {})
        job = {"label": "com.example.server", "program": "/usr/bin/python3"}
        report = ApplicationReport("example", str(self.app))
        application_check.check_runtime(report, state, self.app, [job], [])
        self.assertEqual(report.status, "FAIL")
        self.assertIn("built-in Python", report.checks[0].detail)

    def test_service_distinguishes_supervised_agent_started_and_orphaned_listeners(self):
        parents = {100: 1, 101: 100, 200: 1, 201: 200, 300: 1}
        commands = {100: "/usr/local/bin/example", 101: "python server.py",
                    200: "codex app-server", 201: "python -m http.server", 300: "node vite preview"}
        state = machine(parents, commands)
        job = {"label": "com.example.server", "pid": 100, "loaded": True, "continuous": True,
               "last_exit": "0", "plist_target": str(self.app / "launchd" / "server.plist")}
        listeners = [{"pid": 101, "port": 8801}, {"pid": 201, "port": 8802}, {"pid": 300, "port": 8803}]
        report = ApplicationReport("example", str(self.app))
        application_check.check_service(report, state, self.app, [job], listeners)
        detail = report.checks[0].detail
        self.assertEqual(report.status, "FAIL")
        self.assertIn("port 8803 (pid 300) is not run by a LaunchAgent", detail)
        self.assertIn("port 8802 (pid 201) was started by an agent session", detail)
        self.assertNotIn("8801", detail.split("com.example.server runs")[0])

    def test_background_job_that_serves_a_port_is_a_warning(self):
        state = machine({200: 1}, {200: "python server.py"})
        listeners = [{"pid": 200, "port": 8001, "cwd": str(self.app)}]
        for process_type, expected in (("Background", True), ("Interactive", False), (None, False)):
            job = {"label": "local.example", "pid": 200, "loaded": True, "continuous": True, "last_exit": "0",
                   "plist_target": str(self.app / "local.example.plist"), "process_type": process_type}
            report = ApplicationReport("example", str(self.app))
            application_check.check_service(report, state, self.app, [job], listeners)
            with self.subTest(process_type=process_type):
                self.assertEqual(report.status, "WARN" if expected else "PASS")
                self.assertEqual("ProcessType" in report.checks[0].detail, expected)

    def test_continuous_job_that_is_not_running_fails(self):
        state = machine({}, {})
        job = {"label": "com.example.server", "pid": None, "loaded": True, "continuous": True,
               "last_exit": "78", "plist_target": str(self.app / "server.plist")}
        report = ApplicationReport("example", str(self.app))
        application_check.check_service(report, state, self.app, [job], [])
        self.assertEqual(report.status, "FAIL")
        self.assertIn("is not running (last exit 78)", report.checks[0].detail)

    def test_directory_that_is_not_a_repository_fails(self):
        report = ApplicationReport("example", str(self.app))
        application_check.check_repository(report, self.app)
        self.assertEqual((report.status, report.checks[0].detail), ("FAIL", "not a git repository"))

    def test_recorded_exception_reports_exempt_with_reason(self):
        self.write("application.toml", '[exceptions]\nlauncher = "Native macOS application."\nsecurity = "x"\n')
        exceptions, problem = application_check.recorded_exceptions(self.app)
        self.assertEqual(exceptions, {"launcher": "Native macOS application."})
        self.assertIn("ignores security", problem)
        report = ApplicationReport("example", str(self.app))
        report.add("launcher", "FAIL", "port 8801 is not listed in the launcher")
        report.add("data", "WARN", "no state directory")
        report.apply_exceptions(exceptions)
        self.assertEqual(report.status, "WARN")
        self.assertEqual(report.checks[0].status, "EXEMPT")
        self.assertIn("Native macOS application. (check found: port 8801", report.checks[0].detail)

    def test_job_definition_generated_by_tracked_source_counts_as_in_repository(self):
        self.git("init", "-q")
        self.write("README.md", "Runs as com.example.documented.")
        self.write("scripts/install.sh", "LABEL=com.example.generated\n")
        self.git("add", ".")
        self.assertTrue(application_check.definition_in_repository(self.app, "com.example.generated"))
        self.assertFalse(application_check.definition_in_repository(self.app, "com.example.documented"))


if __name__ == "__main__":
    unittest.main()
