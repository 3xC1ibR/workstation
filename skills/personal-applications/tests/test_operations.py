#!/usr/bin/env python3
"""Tests for the Operations view: LaunchAgent inventory, control and HTTP contract.

launchctl is simulated by FakeLaunchctl; conftest.py additionally fails any test
that would reach the real launchctl with a mutating verb.
"""
from __future__ import annotations

import json
from pathlib import Path
import plistlib
import sys
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import launch_agents  # noqa: E402
from launch_agents import (  # noqa: E402
    CommandResult,
    ControlError,
    LaunchAgentManager,
    SourceDefaults,
    classify_state,
    describe_cadence,
    detect_language_model,
    display_name,
    job_kind,
    label_ownership,
    parse_launchctl_print,
    read_log_tail,
)
from directory_server import make_server  # noqa: E402
from directory_store import DirectoryStore  # noqa: E402
from operations_inventory import ComplianceMonitor, OperationsInventory  # noqa: E402

UID = 501
RUNNING_PRINT = """gui/501/{label} = {{
\tactive count = 1
\tpath = /Users/test/Library/LaunchAgents/{label}.plist
\tstate = running

\tprogram = /usr/bin/true
\tenvironment = {{
\t\tstate = nested-value-that-must-be-ignored
\t}}
\truns = 4
\tpid = {pid}
\tlast terminating signal = Terminated: 15
}}
"""
IDLE_PRINT = """gui/501/{label} = {{
\tpath = /Users/test/Library/LaunchAgents/{label}.plist
\tstate = not running
\truns = 3
\tlast exit code = {exit_code}
}}
"""


class FakeLaunchctl:
    """A launchd stand-in: tracks which jobs are loaded and running and records every command."""

    def __init__(self, jobs: dict[str, dict]):
        self.jobs = jobs
        self.calls: list[list[str]] = []
        self.failures: dict[str, CommandResult] = {}
        self.next_pid = 9000

    def __call__(self, arguments: list[str]) -> CommandResult:
        self.calls.append(list(arguments))
        assert arguments[0] == "launchctl", arguments
        verb = arguments[1]
        if verb in self.failures:
            return self.failures[verb]
        if verb == "print":
            label = arguments[2].split("/", 2)[2]
            job = self.jobs.get(label)
            if not job or not job.get("loaded"):
                return CommandResult(113, "", f'Could not find service "{label}" in domain for user gui: {UID}')
            if job.get("running"):
                return CommandResult(0, RUNNING_PRINT.format(label=label, pid=job["pid"]))
            return CommandResult(0, IDLE_PRINT.format(label=label, exit_code=job.get("exit", 0)))
        if verb == "bootstrap":
            label = Path(arguments[3]).stem
            job = self.jobs.setdefault(label, {})
            if job.get("loaded"):
                return CommandResult(5, "", "Bootstrap failed: 5: Input/output error")
            job["loaded"] = True
            if job.get("run_at_load"):
                self._start(job)
            return CommandResult(0, "")
        if verb == "bootout":
            label = arguments[2].split("/", 2)[2]
            self.jobs[label].update(loaded=False, running=False, pid=None)
            return CommandResult(0, "")
        if verb == "kickstart":
            label = arguments[-1].split("/", 2)[2]
            job = self.jobs[label]
            if not job.get("loaded"):
                return CommandResult(113, "", "Could not find service")
            self._start(job)
            return CommandResult(0, "")
        raise AssertionError(f"Unexpected launchctl verb {verb}")

    def _start(self, job):
        self.next_pid += 1
        job.update(running=True, pid=self.next_pid, exit=0)

    def mutations(self) -> list[list[str]]:
        return [call for call in self.calls if call[1] != "print"]


def write_plist(directory: Path, label: str, **definition) -> Path:
    path = directory / f"{label}.plist"
    with path.open("wb") as handle:
        plistlib.dump({"Label": label, **definition}, handle)
    return path


class CadenceAndKindTests(unittest.TestCase):
    def test_calendar_schedules_are_described_in_plain_language(self):
        self.assertEqual(describe_cadence({"StartCalendarInterval": [
            {"Hour": 6, "Minute": 30}, {"Hour": 14, "Minute": 0}, {"Hour": 19, "Minute": 30}]}),
            "Daily at 06:30, 14:00, 19:30")
        self.assertEqual(describe_cadence({"StartCalendarInterval": {"Hour": 8, "Minute": 30}}), "Daily at 08:30")
        self.assertEqual(describe_cadence({"StartCalendarInterval": {"Weekday": 3, "Hour": 9, "Minute": 0}}),
                         "Wed at 09:00")
        weekdays = [{"Weekday": day, "Hour": 7, "Minute": 5} for day in range(1, 6)]
        self.assertEqual(describe_cadence({"StartCalendarInterval": weekdays}), "Weekdays at 07:05")
        self.assertEqual(describe_cadence({"StartCalendarInterval": {"Minute": 15}}), "Hourly at :15")
        self.assertEqual(describe_cadence({"StartCalendarInterval": {"Day": 1, "Hour": 3, "Minute": 0}}),
                         "Monthly on day 1 at 03:00")

    def test_intervals_keepalive_and_on_demand(self):
        self.assertEqual(describe_cadence({"StartInterval": 300}), "Every 5 min")
        self.assertEqual(describe_cadence({"StartInterval": 10800}), "Every 3 h")
        self.assertEqual(describe_cadence({"StartInterval": 45}), "Every 45 s")
        self.assertEqual(describe_cadence({"StartInterval": 5400}), "Every 1 h 30 min")
        self.assertEqual(describe_cadence({"KeepAlive": True, "RunAtLoad": True}), "Always on")
        self.assertEqual(describe_cadence({"KeepAlive": {"SuccessfulExit": False}}), "Restarts on failure")
        self.assertEqual(describe_cadence({"RunAtLoad": True}), "At login")
        self.assertEqual(describe_cadence({}), "On demand")

    def test_kind_prefers_schedule_over_keepalive(self):
        self.assertEqual(job_kind({"KeepAlive": True}), "daemon")
        self.assertEqual(job_kind({"KeepAlive": True, "StartInterval": 60}), "scheduled")
        self.assertEqual(job_kind({"StartCalendarInterval": {"Hour": 1}}), "scheduled")
        self.assertEqual(job_kind({"RunAtLoad": True}), "on_demand")

    def test_display_names_and_ownership(self):
        self.assertEqual(display_name("com.rquinonez.personal-feed-editor"), "Personal feed editor")
        self.assertEqual(display_name("local.crt-channel"), "CRT channel")
        self.assertEqual(display_name("local.ramble-ipad-display"), "Ramble iPad display")
        self.assertEqual(label_ownership("com.workstation.status", {}), "user")
        self.assertEqual(label_ownership("com.google.keystone.agent", {}), "third_party")
        self.assertEqual(label_ownership("homebrew.mxcl.postgresql@15", {}), "third_party")
        # An unknown prefix is the user's when it runs the user's own code.
        self.assertEqual(label_ownership("net.example.reader", {
            "ProgramArguments": ["/usr/bin/python3", str(launch_agents.STATE_ROOT / "reader" / "serve.py")]}), "user")
        self.assertEqual(label_ownership("org.vendor.helper", {"Program": "/Library/Vendor/helper"}), "third_party")


class LiveStateTests(unittest.TestCase):
    def test_print_parsing_ignores_nested_blocks(self):
        running = parse_launchctl_print(RUNNING_PRINT.format(label="a", pid=42))
        self.assertTrue(running["running"])
        self.assertEqual(running["pid"], 42)
        self.assertEqual(running["runs"], 4)
        self.assertEqual(running["last_signal"], "Terminated: 15")
        failed = parse_launchctl_print(IDLE_PRINT.format(label="a", exit_code=2))
        self.assertFalse(failed["running"])
        self.assertEqual(failed["last_exit_code"], 2)

    def test_state_classification(self):
        self.assertEqual(classify_state("scheduled", {"loaded": False}), ("stopped", "Stopped"))
        self.assertEqual(classify_state("daemon", {"loaded": True, "running": True, "pid": 7}),
                         ("running", "Running · PID 7"))
        self.assertEqual(classify_state("scheduled", {"loaded": True, "last_exit_code": 1}),
                         ("failed", "Failed · exit 1"))
        self.assertEqual(classify_state("scheduled", {"loaded": True, "last_exit_code": 0}),
                         ("scheduled", "Scheduled"))
        self.assertEqual(classify_state("daemon", {"loaded": True, "last_signal": "Killed: 9"}),
                         ("failed", "Not running · Killed: 9"))
        self.assertEqual(classify_state("on_demand", {"loaded": True}), ("idle", "Idle"))


class LanguageModelDetectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Path(self.tmp.name) / "personal-feed"
        (self.project / "src" / "personal_feed").mkdir(parents=True)
        (self.project / "src" / "personal_feed" / "config.py").write_text(
            'import os\nEDITOR_MODEL = os.environ.get("PERSONAL_FEED_EDITOR_MODEL", "claude-sonnet-5-5")\n')
        (self.project / "tests").mkdir()
        (self.project / "tests" / "test_config.py").write_text(
            'os.environ.get("PERSONAL_FEED_EDITOR_MODEL", "fixture-model")\n')
        self.sources = SourceDefaults()

    def tearDown(self):
        self.tmp.cleanup()

    def test_source_default_matches_only_the_job_it_names(self):
        editor = detect_language_model("com.rquinonez.personal-feed-editor",
                                       {"ProgramArguments": ["feed", "run-editor"]}, str(self.project), self.sources)
        self.assertTrue(editor["detected"])
        self.assertEqual(editor["summary"], "claude-sonnet-5-5")
        self.assertEqual(editor["configurations"][0]["source"], "default in src/personal_feed/config.py")
        server = detect_language_model("com.rquinonez.personal-feed", {"ProgramArguments": ["feed", "serve"]},
                                       str(self.project), self.sources)
        self.assertFalse(server["detected"])

    def test_launchagent_environment_overrides_source_default(self):
        result = detect_language_model("com.rquinonez.personal-feed-editor", {
            "ProgramArguments": ["feed", "run-editor"],
            "EnvironmentVariables": {"PERSONAL_FEED_EDITOR_MODEL": "claude-opus-5-5"},
        }, str(self.project), self.sources)
        self.assertEqual(result["summary"], "claude-opus-5-5")
        self.assertEqual([item["source"] for item in result["configurations"]], ["LaunchAgent environment"])

    def test_arguments_agent_programs_and_credentials_never_expose_secrets(self):
        result = detect_language_model("local.digest", {
            "ProgramArguments": ["/usr/local/bin/codex", "exec", "--model", "gpt-6-astra", "--provider=openai"],
            "EnvironmentVariables": {"ANTHROPIC_API_KEY": "sk-ant-secret-value", "MANDARIN_PROVIDER": "claude"},
        }, None, self.sources)
        values = json.dumps(result)
        self.assertNotIn("sk-ant-secret-value", values)
        self.assertEqual(result["summary"], "gpt-6-astra")
        names = {item["name"] for item in result["configurations"]}
        self.assertEqual(names, {"ANTHROPIC_API_KEY", "MANDARIN_PROVIDER", "--model", "--provider", "program"})

    def test_deterministic_job_reports_nothing(self):
        result = detect_language_model("com.rquinonez.agent-data-backup",
                                       {"ProgramArguments": ["/bin/zsh", "backup.sh"]}, str(self.project), self.sources)
        self.assertEqual(result, {"detected": False, "summary": None, "configurations": []})


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.directory = Path(self.tmp.name) / "LaunchAgents"
        self.directory.mkdir()
        write_plist(self.directory, "com.rquinonez.feed-editor", ProgramArguments=["/usr/bin/true"],
                    StartCalendarInterval={"Hour": 6, "Minute": 30})
        write_plist(self.directory, "local.reader", ProgramArguments=["/usr/bin/true"], KeepAlive=True, RunAtLoad=True)
        write_plist(self.directory, "local.paused", ProgramArguments=["/usr/bin/true"], StartInterval=300)
        write_plist(self.directory, "com.workstation.status", ProgramArguments=["/usr/bin/true"], KeepAlive=True)
        write_plist(self.directory, "com.workstation.personal-applications", ProgramArguments=["/usr/bin/true"],
                    KeepAlive=True)
        write_plist(self.directory, "com.google.keystone.agent", Program="/Library/Google/agent")
        (self.directory / "broken.plist").write_text("not a property list")
        self.launchctl = FakeLaunchctl({
            "com.rquinonez.feed-editor": {"loaded": True, "exit": 0},
            "local.reader": {"loaded": True, "running": True, "pid": 101, "run_at_load": True},
            "local.paused": {"loaded": False},
            "com.workstation.status": {"loaded": True, "running": True, "pid": 102},
            "com.workstation.personal-applications": {"loaded": True, "running": True, "pid": 103},
            "com.google.keystone.agent": {"loaded": True},
        })
        self.detached: list[list[str]] = []
        self.manager = LaunchAgentManager(directory=self.directory, runner=self.launchctl,
                                          detached_launcher=self.detached.append, uid=UID)

    def tearDown(self):
        self.tmp.cleanup()

    def test_inventory_reads_live_state_without_mutating(self):
        jobs = {job["label"]: job for job in self.manager.inventory()}
        self.assertEqual(set(jobs), {"com.rquinonez.feed-editor", "local.reader", "local.paused",
                                     "com.workstation.status", "com.workstation.personal-applications",
                                     "com.google.keystone.agent"})
        self.assertEqual(self.launchctl.mutations(), [])
        self.assertEqual(jobs["local.reader"]["state_label"], "Running · PID 101")
        self.assertEqual(jobs["local.reader"]["actions"], ["restart", "stop"])
        self.assertEqual(jobs["local.paused"]["state"], "stopped")
        self.assertEqual(jobs["local.paused"]["actions"], ["run", "resume"])
        self.assertEqual(jobs["com.rquinonez.feed-editor"]["state"], "scheduled")
        self.assertEqual(jobs["com.rquinonez.feed-editor"]["cadence"], "Daily at 06:30")
        self.assertEqual(jobs["com.workstation.status"]["actions"], ["restart"])
        self.assertTrue(jobs["com.workstation.status"]["protected"])
        self.assertEqual(jobs["com.google.keystone.agent"]["ownership"], "third_party")
        self.assertEqual(jobs["com.google.keystone.agent"]["actions"], [])

    def test_run_loads_an_unloaded_job_then_starts_it(self):
        result = self.manager.control("local.paused", "run")
        self.assertEqual(self.launchctl.mutations(), [
            ["launchctl", "bootstrap", f"gui/{UID}", str(self.directory / "local.paused.plist")],
            ["launchctl", "kickstart", f"gui/{UID}/local.paused"],
        ])
        self.assertEqual(result["job"]["state"], "running")

    def test_run_on_idle_job_kickstarts_without_kill(self):
        self.manager.control("com.rquinonez.feed-editor", "run")
        self.assertEqual(self.launchctl.mutations(), [["launchctl", "kickstart", f"gui/{UID}/com.rquinonez.feed-editor"]])

    def test_restart_running_daemon_and_run_leaves_it_alone(self):
        self.manager.control("local.reader", "run")
        self.assertEqual(self.launchctl.mutations(), [])
        self.manager.control("local.reader", "restart")
        self.assertEqual(self.launchctl.mutations(), [["launchctl", "kickstart", "-k", f"gui/{UID}/local.reader"]])

    def test_stop_unloads_and_resume_loads(self):
        stopped = self.manager.control("local.reader", "stop")
        self.assertEqual(stopped["job"]["state"], "stopped")
        resumed = self.manager.control("local.reader", "resume")
        self.assertEqual(resumed["job"]["state"], "running")
        self.assertEqual(self.launchctl.mutations(), [
            ["launchctl", "bootout", f"gui/{UID}/local.reader"],
            ["launchctl", "bootstrap", f"gui/{UID}", str(self.directory / "local.reader.plist")],
        ])

    def test_protected_core_services_cannot_be_stopped(self):
        for label in ("com.workstation.status", "com.workstation.personal-applications"):
            with self.assertRaises(ControlError) as caught:
                self.manager.control(label, "stop")
            self.assertEqual(caught.exception.status, 403)
        self.assertEqual(self.launchctl.mutations(), [])

    def test_status_restart_is_immediate_and_self_restart_is_deferred(self):
        self.manager.control("com.workstation.status", "restart")
        self.assertEqual(self.launchctl.mutations(), [["launchctl", "kickstart", "-k", f"gui/{UID}/com.workstation.status"]])
        result = self.manager.control("com.workstation.personal-applications", "restart")
        self.assertTrue(result["deferred"])
        self.assertEqual(len(self.launchctl.mutations()), 1)
        self.assertEqual(len(self.detached), 1)
        self.assertIn(f"launchctl kickstart -k gui/{UID}/com.workstation.personal-applications", self.detached[0][-1])

    def test_unknown_invalid_and_third_party_labels_are_refused(self):
        cases = [("local.missing", "run", 404), ("../../etc/passwd", "run", 400),
                 ("local.reader; rm -rf ~", "stop", 400), ("com.google.keystone.agent", "stop", 403),
                 ("local.reader", "delete", 400)]
        for label, action, status in cases:
            with self.assertRaises(ControlError) as caught:
                self.manager.control(label, action)
            self.assertEqual(caught.exception.status, status, (label, action))
        self.assertEqual(self.launchctl.mutations(), [])

    def test_launchctl_failure_is_reported(self):
        self.launchctl.failures["kickstart"] = CommandResult(1, "", "Could not kickstart service: Operation not permitted")
        with self.assertRaises(ControlError) as caught:
            self.manager.control("com.rquinonez.feed-editor", "run")
        self.assertEqual(caught.exception.status, 502)
        self.assertIn("Operation not permitted", str(caught.exception))

    def test_property_lists_parse_without_the_xml_parser(self):
        import builtins
        real_import = builtins.__import__

        def without_plistlib(name, *arguments, **keywords):
            if name == "plistlib":
                raise ImportError("pyexpat cannot load")
            return real_import(name, *arguments, **keywords)

        with mock.patch("builtins.__import__", side_effect=without_plistlib):
            definition = launch_agents.read_property_list(self.directory / "local.reader.plist")
        self.assertEqual(definition["Label"], "local.reader")
        self.assertTrue(definition["KeepAlive"])
        self.assertIsNone(launch_agents.read_property_list(self.directory / "broken.plist"))

    def test_log_tail_reads_only_the_end(self):
        log = Path(self.tmp.name) / "job.log"
        log.write_text("".join(f"line {number}\n" for number in range(500)))
        self.assertEqual(read_log_tail(str(log), limit=3), ["line 497", "line 498", "line 499"])
        self.assertEqual(read_log_tail(str(log), limit=2, max_bytes=40)[-1], "line 499")
        self.assertEqual(read_log_tail(str(Path(self.tmp.name) / "missing.log")), [])


class ComplianceMonitorTests(unittest.TestCase):
    def test_concurrent_requests_share_one_run(self):
        started, release, calls = threading.Event(), threading.Event(), []

        def checker():
            calls.append(1)
            started.set()
            release.wait(5)
            return [{"name": "demo", "status": "PASS"}]

        monitor = ComplianceMonitor(checker)
        results = []
        first = threading.Thread(target=lambda: results.append(monitor.run()))
        first.start()
        started.wait(5)
        second = threading.Thread(target=lambda: results.append(monitor.run()))
        second.start()
        release.set()
        first.join(5)
        second.join(5)
        self.assertEqual(len(calls), 1)
        self.assertEqual([result["reports"] for result in results], [[{"name": "demo", "status": "PASS"}]] * 2)
        monitor.run()
        self.assertEqual(len(calls), 2)  # A later request runs the check again; results are never reused.

    def test_checker_failure_is_reported(self):
        def failing():
            raise RuntimeError("gh is not installed")
        result = ComplianceMonitor(failing).run()
        self.assertEqual(result["reports"], [])
        self.assertIn("gh is not installed", result["error"])


def http_request(url: str, *, method: str = "GET", data=None, headers: dict | None = None):
    encoded = json.dumps(data).encode() if data is not None else None
    merged = {"Content-Type": "application/json", **(headers or {})} if encoded is not None else dict(headers or {})
    request = urllib.request.Request(url, data=encoded, headers=merged, method=method)
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read() or b"null") if "json" in response.headers.get(
                "Content-Type", "") else response.read()
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"null")


class OperationsHTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.projects_root = mock.patch.object(launch_agents, "PROJECTS_ROOT", root)
        self.projects_root.start()
        self.directory = root / "LaunchAgents"
        self.directory.mkdir()
        self.applications_root = root / "apps"
        (self.applications_root / "reader").mkdir(parents=True)
        (self.applications_root / "menu-bar-tool").mkdir(parents=True)
        self.log = root / "reader.log"
        self.log.write_text("starting\nlistening on 8845\n")
        write_plist(self.directory, "local.reader", ProgramArguments=["/usr/bin/true"], KeepAlive=True,
                    WorkingDirectory=str(self.applications_root / "reader"), StandardErrorPath=str(self.log))
        write_plist(self.directory, "local.reader-digest", ProgramArguments=["/usr/bin/true"], StartInterval=3600,
                    WorkingDirectory=str(self.applications_root / "reader"))
        write_plist(self.directory, "com.workstation.personal-applications", ProgramArguments=["/usr/bin/true"],
                    KeepAlive=True)
        self.launchctl = FakeLaunchctl({
            "local.reader": {"loaded": True, "running": True, "pid": 4100, "run_at_load": True},
            "local.reader-digest": {"loaded": True},
            "com.workstation.personal-applications": {"loaded": True, "running": True, "pid": 4200},
        })
        self.detached: list[list[str]] = []
        self.store = DirectoryStore(root / "state", tailscale_reader=lambda: {})
        page = root / "menu.html"
        page.write_text("<!doctype html><title>Holiday Menu</title>")
        self.store.publish_static("holiday-menu", page, expires_on="2099-12-31")
        self.store.register_service("reader", port=8845, proxy=True, title="Reader")
        self.compliance_calls = 0

        def checker():
            self.compliance_calls += 1
            return [{"name": "reader", "path": str(self.applications_root / "reader"), "status": "PASS",
                     "checks": [], "launcher_ids": ["reader"]}]

        manager = LaunchAgentManager(directory=self.directory, runner=self.launchctl,
                                     detached_launcher=self.detached.append, uid=UID)
        self.operations = OperationsInventory(
            self.store, launch_agents=manager, compliance=ComplianceMonitor(checker),
            listener_reader=lambda: [{"pid": 4101, "port": 8845}],
            parent_reader=lambda: {4101: 4100, 4100: 1},
            applications_root=self.applications_root,
        )
        self.server = make_server(self.store, port=0, public_url="https://workstation.tailnet.ts.net:8447",
                                  operations=self.operations)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.projects_root.stop()
        self.tmp.cleanup()

    def token(self) -> str:
        return http_request(f"{self.base}/api/config")[1]["token"]

    def test_view_and_launcher_entry_are_served(self):
        status, body = http_request(f"{self.base}/operations")
        self.assertEqual(status, 200)
        self.assertIn(b"/operations.js", body)
        self.assertIn(b"/sdk/feedback.js", body)
        status, launcher = http_request(f"{self.base}/")
        self.assertIn(b'href="/operations"', launcher)
        for asset in ("/operations.js", "/operations.css"):
            self.assertEqual(http_request(f"{self.base}{asset}")[0], 200)

    def test_inventory_links_jobs_applications_and_repositories(self):
        status, inventory = http_request(f"{self.base}/api/operations/inventory")
        self.assertEqual(status, 200)
        self.assertEqual(self.launchctl.mutations(), [])
        jobs = {job["label"]: job for job in inventory["jobs"]}
        self.assertEqual(jobs["local.reader"]["ports"], [8845])
        self.assertEqual(jobs["local.reader"]["application_ids"], ["reader"])
        applications = {item["id"]: item for item in inventory["applications"]}
        self.assertEqual(applications["reader"]["kind"], "service")
        self.assertEqual(applications["reader"]["job_labels"], ["local.reader", "local.reader-digest"])
        self.assertEqual(applications["reader"]["repository"], str(self.applications_root / "reader"))
        self.assertEqual(applications["holiday-menu"]["kind"], "artifact")
        self.assertEqual(applications["holiday-menu"]["expires_on"], "2099-12-31")
        self.assertEqual(applications["menu-bar-tool"]["kind"], "local")
        self.assertEqual(inventory["counts"]["jobs"]["running"], 2)

    def test_compliance_job_and_log_reads(self):
        status, compliance = http_request(f"{self.base}/api/operations/compliance")
        self.assertEqual(status, 200)
        self.assertEqual(compliance["reports"][0]["status"], "PASS")
        status, job = http_request(f"{self.base}/api/operations/jobs/local.reader")
        self.assertEqual((status, job["state"]), (200, "running"))
        status, log = http_request(f"{self.base}/api/operations/jobs/local.reader/log")
        self.assertEqual(log["lines"], ["starting", "listening on 8845"])
        self.assertEqual(http_request(f"{self.base}/api/operations/jobs/local.missing")[0], 404)

    def test_control_requires_same_origin_and_session_token(self):
        payload = {"label": "local.reader", "action": "stop"}
        url = f"{self.base}/api/operations/jobs/control"
        self.assertEqual(http_request(url, method="POST", data=payload)[0], 403)
        self.assertEqual(http_request(url, method="POST", data=payload, headers={"Origin": self.base})[0], 403)
        self.assertEqual(http_request(url, method="POST", data=payload, headers={
            "Origin": "https://evil.example", "X-Directory-Token": self.token()})[0], 403)
        self.assertEqual(self.launchctl.mutations(), [])

        headers = {"Origin": self.base, "X-Directory-Token": self.token()}
        status, result = http_request(url, method="POST", data=payload, headers=headers)
        self.assertEqual((status, result["job"]["state"]), (200, "stopped"))
        status, result = http_request(url, method="POST", data={"label": "local.reader", "action": "resume"},
                                      headers={"Origin": "https://workstation.tailnet.ts.net:8447",
                                               "X-Directory-Token": self.token(),
                                               "Host": "workstation.tailnet.ts.net:8447"})
        self.assertEqual((status, result["job"]["state"]), (200, "running"))

    def test_control_guards_and_malformed_requests(self):
        url = f"{self.base}/api/operations/jobs/control"
        headers = {"Origin": self.base, "X-Directory-Token": self.token()}
        status, result = http_request(url, method="POST", headers=headers,
                                      data={"label": "com.workstation.personal-applications", "action": "stop"})
        self.assertEqual(status, 403)
        self.assertIn("protected", result["error"])
        status, _ = http_request(url, method="POST", headers=headers,
                                 data={"label": "local.reader", "action": "stop", "extra": 1})
        self.assertEqual(status, 400)
        status, result = http_request(url, method="POST", headers=headers,
                                      data={"label": "com.workstation.personal-applications", "action": "restart"})
        self.assertEqual((status, result["deferred"]), (200, True))
        self.assertEqual(len(self.detached), 1)
        self.assertEqual(self.launchctl.mutations(), [])
        self.assertEqual(http_request(f"{self.base}/api/operations/inventory", method="POST", headers=headers,
                                      data={})[0], 405)


if __name__ == "__main__":
    unittest.main()
