"""Serial admission, routing, receipt recovery and subscription-window tests."""
import json
from pathlib import Path
import plistlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import guard_subscription_capacity as guard

NOW = 1797298000
HOUR = guard.HOUR


def task(role, **fields):
    return {"assignee_role": role, "responsibility": "agent", "status": "pending", "title": "Private task", **fields}


def window(deadline, used=40, pool="codex:primary", label="Weekly"):
    return {"id": pool, "label": label, "resets_at": deadline, "used_percent": used}


def packet(provider, windows, **fields):
    return json.dumps({"status": "completed", "result": {"provider": {
        "provider": provider, "state": "ready", "observed_at": NOW, "windows": windows, **fields}}})


class GuardTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.queue = self.directory / "queue.json"
        self.queue.write_text("{}")
        self.bank = self.directory / "bank.json"
        self.bank.write_text('{"banked_resets":[]}')
        self.tasks = [task("Marshall")]
        self.targets = {"marshall": "first", "singleton": "second"}
        self.readings = {"codex": [window(NOW + 8 * HOUR)]}
        self.now = NOW
        self.sent = []
        self.receipts = {}
        self.addresses = []
        self.metrics = {"memory_free_percent": 40, "vm_stat": {"wired_bytes": 4 * guard.headroom.GIB},
                        "heavy_processes": {"metal-inference": [], "heavy-build": []},
                        "swap": {"total_bytes": 0, "free_bytes": 0, "used_percent": 0}}
        self.lost_receipt = False
        self.busy = False
        self.start_patch(patch.dict(guard.os.environ, {"AGENT_COORD_SESSION_ID": "test-sender"}))
        self.start_patch(patch.object(guard, "BANK", self.bank))
        self.start_patch(patch.object(guard, "QUEUE", self.queue))
        self.start_patch(patch.object(guard.time, "time", side_effect=lambda: self.now))
        self.start_patch(patch.object(guard.headroom, "measure", return_value=(self.metrics, [])))
        self.start_patch(patch.object(guard, "lookup", side_effect=self.lookup))
        self.transport = self.start_patch(patch.object(guard, "command", side_effect=self.command))

    def start_patch(self, change):
        self.addCleanup(change.stop)
        return change.start()

    def lookup(self, query, parameters):
        if "app_control_requests" in query:
            return None
        if "message_requests" in query:
            return self.receipts.get(parameters)
        if "turn_active" in query:
            return None if parameters[0] == "busy" else (1,)
        raise AssertionError(query)

    def command(self, *arguments):
        if "provider-limits" in arguments:
            provider = arguments[arguments.index("--client") + 1]
            if provider == "muse" and self.busy:
                raise guard.Unavailable("busy")
            return packet(provider, self.readings.get(provider, []), observed_at=self.now)
        if "inbox" in arguments:
            return json.dumps({"tasks": self.tasks})
        if arguments[2].endswith("standing_agents.py"):
            self.addresses.append(arguments[-1])
            return self.targets[arguments[-1]]
        if arguments[1] == "send":
            self.sent.append(arguments)
            request = arguments[arguments.index("--request-id") + 1]
            target = arguments[arguments.index("--session") + 1]
            if self.busy:
                raise guard.Unavailable("busy")
            self.receipts["test-sender", request] = (len(self.sent),)
            if self.lost_receipt:
                raise guard.Unavailable("timeout")
            return json.dumps({"id": len(self.sent), "sender_session_id": "test-sender",
                               "recipient_session_id": target, "request_id": request})
        raise AssertionError(arguments)

    def check(self, outcome, errors=(), apply=True):
        report = guard.execute(self.directory, apply)
        self.assertEqual(report["outcome"], outcome, report)
        self.assertEqual([row["status"] for row in report["errors"]], list(errors), report)
        return report

    def test_ordinary_expired_exhausted_and_undated_windows(self):
        self.readings["codex"] = [window(NOW + 13 * HOUR), window(NOW), window(NOW - 20),
                                   window(None), window(NOW + HOUR, 96), window(NOW + 5 * HOUR, 91)]
        self.check("no_expiring_capacity")
        self.assertFalse(self.sent or self.addresses)
        self.assertFalse(any("inbox" in call.args for call in self.transport.call_args_list))
        self.assertEqual([call.args[4] for call in self.transport.call_args_list],
                         ["codex", "claude", "antigravity", "muse"])

    def test_over_limit_or_unknown_current_window_blocks_weekly_wake(self):
        for used in (103, None):
            self.readings = {"muse": [window(NOW + 600, used, "current", "Current"),
                                      window(NOW + HOUR, 20, "weekly")]}
            self.check("no_expiring_capacity")
        self.assertFalse(self.sent)

    def test_reading_ages_out_or_expires_during_work_lookup(self):
        for duration, elapsed in ((8 * HOUR, 601), (20, 21), (2 * HOUR + 5, 10)):
            self.now = NOW
            self.readings["codex"] = [window(NOW + duration)]
            def delayed(*arguments):
                if "inbox" in arguments:
                    self.now += elapsed
                return self.command(*arguments)
            self.transport.side_effect = delayed
            self.check("deferred_or_already_sent")
        self.assertFalse(self.sent)

    def test_stage_deduplication_role_transfer_jitter_and_early_reset(self):
        self.readings = {"claude": [window(NOW + 8 * HOUR, pool="seven_day")]}
        self.check("dispatched")
        self.targets["marshall"] = "replacement"
        self.readings["claude"][0]["resets_at"] += 2
        self.check("deferred_or_already_sent")
        self.now += 7 * HOUR
        self.check("dispatched")
        self.assertIn("replacement", self.sent[-1])
        self.check("deferred_or_already_sent")
        self.readings["claude"] = [window(self.now + 7 * guard.DAY, 1, "seven_day")]
        self.check("no_expiring_capacity")
        self.now += 7 * guard.DAY - 9 * HOUR
        self.check("dispatched")
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(len(json.loads((self.directory / "state.json").read_text())["deliveries"]), 3)

    def test_deadline_moved_forward_within_stage(self):
        self.check("dispatched")
        self.readings["codex"][0]["resets_at"] += HOUR
        self.check("dispatched")
        self.assertNotEqual(self.sent[0], self.sent[1])

    def test_multiple_pools_are_batched_and_silent(self):
        self.readings["claude"] = [window(NOW + 6 * HOUR, pool="seven_day"),
                                   window(NOW + 6 * HOUR, pool="weekly:Fable")]
        self.check("dispatched")
        self.assertEqual(len(self.sent), 1)
        self.assertIn("--no-reply-required", self.sent[0])
        for text in ("agent-coord turn silent", "codex:primary", "seven_day", "weekly:Fable"):
            self.assertIn(text, self.sent[0][-1])
        self.assertNotIn("Private task", str(self.sent))
        self.assertEqual(len(json.loads((self.directory / "state.json").read_text())["deliveries"]), 3)

    def test_short_window_respects_weekly_cap_and_pool_boundaries(self):
        self.readings = {"antigravity": [window(NOW + guard.DAY, 100, "3p-weekly"),
                                         window(NOW + 1200, 0, "3p-5h", "5-hour"),
                                         window(NOW + guard.DAY, 25, "gemini-weekly"),
                                         window(NOW + 1200, 5, "gemini-5h", "5-hour")],
                         "muse": [window(NOW + 1200, 5, "current", "Current"),
                                  window(NOW + guard.DAY, 92, "weekly")]}
        self.check("dispatched")
        self.assertIn("gemini-5h", self.sent[0][-1])
        self.assertNotIn("3p-5h", self.sent[0][-1])
        self.assertNotIn("muse", self.sent[0][-1])

    def test_stale_provider_and_unavailable_data(self):
        for fields in ({"stale": True}, {"observed_at": NOW - 601}, {"state": "unsupported"}):
            data = json.loads(packet("codex", self.readings["codex"], **fields))
            with self.assertRaises(guard.Unavailable):
                guard.limits("codex", NOW, data["result"]["provider"])

    def test_provider_failures_explain_why_a_reading_was_refused(self):
        self.readings.clear()

        def read(provider, request):
            return json.loads(packet(provider, [], **fields))["result"]["provider"]

        with patch.object(guard, "read_packet", side_effect=read):
            for fields, status in [
                ({"state": "private text"}, "provider_not_ready"),
                ({"stale": True}, "provider_marked_stale"),
                ({"observed_at": None}, "missing_observation_time"),
                ({"observed_at": NOW - 601}, "observation_expired"),
                ({"observed_at": NOW + 61}, "observation_in_future"),
            ]:
                self.check("incomplete_check", [status] * len(guard.PROVIDERS))
                stored = (self.directory / "failures.json").read_text()
                self.assertNotIn("private text", stored)
                self.assertEqual(json.loads(stored)[-1]["status"], status)
        self.assertFalse(self.sent)

    def test_incomplete_check_is_distinct_from_no_deadlines(self):
        self.readings.clear()
        self.busy = True
        self.check("incomplete_check", ["busy"])

    def test_timeout_records_whether_the_completed_read_was_recovered(self):
        self.readings.clear()

        def read(provider, request):
            if provider in ("codex", "antigravity"):
                raise guard.Unavailable("timeout")
            return json.loads(packet(provider, []))["result"]["provider"]

        recovered = json.loads(packet("codex", []))["result"]
        with (patch.object(guard, "read_packet", side_effect=read),
              patch.object(guard, "lookup", side_effect=[(json.dumps(recovered),), None])):
            self.check("incomplete_check", ["timeout", "timeout"])
        stored = json.loads((self.directory / "failures.json").read_text())
        self.assertEqual([row["receipt_recovered"] for row in stored], [True, False])
        self.assertFalse(self.sent)

    def test_completed_provider_receipt_after_transport_failure(self):
        self.readings.clear()
        self.busy = True
        data = json.loads(packet("muse", [window(NOW + HOUR, pool="weekly")]))
        self.targets["marshall"] = "busy"
        with patch.object(guard, "lookup", return_value=(json.dumps(data["result"]),)) as lookup:
            result = self.check("deferred_or_already_sent", ["busy", "busy"])
            self.assertEqual(result["providers"]["muse"], 1)
            query, parameters = lookup.call_args_list[0].args
            self.assertIn("request_id=?", query)
            self.assertIn(parameters[0], next(call.args for call in self.transport.call_args_list
                                              if "muse" in call.args))

    def test_model_cap_cannot_override_exhausted_general_allowance(self):
        self.readings = {"claude": [window(NOW + HOUR, 100, "seven_day"),
                                    window(NOW + HOUR, 0, "weekly:Fable")]}
        report = self.check("no_expiring_capacity")
        self.assertEqual(report["windows"][1]["unused_percent"], 100)
        self.assertEqual(report["windows"][1]["remaining"], 0)

    def test_in_flight_task_identifier_excludes_renamed_assignment(self):
        self.tasks = [task("Marshall", id="same")]
        self.queue.write_text(json.dumps({"in_flight": [{"title": "Other name", "task_id": "same"}]}))
        self.check("no_ready_work")
        self.assertFalse(self.sent)

    def test_banked_reset_identity_quantity_and_expiration(self):
        self.readings.clear()
        record = {"provider": "claude", "quantity": 2, "label": "Fable reset",
                  "expires_at": guard.iso(NOW + 2 * guard.DAY), "notes": "private inventory note"}
        def inventory(count):
            self.bank.write_text(json.dumps({"banked_resets": [{**record, "quantity": count}],
                                             "loaded_credits": [record]}))
        inventory(2)
        self.check("dispatched")
        inventory(1)
        self.check("deferred_or_already_sent")
        self.now += 39 * HOUR
        self.check("dispatched")
        self.now += 8 * HOUR
        inventory(0)
        self.check("no_expiring_capacity")
        inventory(1)
        self.check("dispatched")
        self.now += HOUR
        self.check("no_expiring_capacity")
        self.assertEqual(len(self.sent), 3)
        self.assertNotIn("private inventory note", str(self.sent) + (self.directory / "state.json").read_text())

    def test_invalid_inventory_does_not_block_live_window(self):
        self.bank.write_text('{"banked_resets":[{"notes":"secret"}]}')
        self.check("dispatched", ["KeyError"])
        self.assertNotIn("secret", (self.directory / "failures.json").read_text())

    def test_banked_record_id_survives_label_change_and_live_outage(self):
        self.readings.clear()
        self.busy = True
        record = {"id": "private identifier", "provider": "codex", "quantity": 1,
                  "label": "Full reset", "expires_at": NOW + HOUR}
        self.bank.write_text(json.dumps({"banked_resets": [record]}))
        self.check("would_dispatch", ["busy"], apply=False)
        self.busy = False
        self.check("dispatched")
        record["label"] = "private text"
        self.bank.write_text(json.dumps({"banked_resets": [record]}))
        self.check("deferred_or_already_sent")
        self.assertNotIn("private", str(self.sent) + (self.directory / "state.json").read_text())

    def test_failure_ledger_bounds_distinct_failures(self):
        self.readings.clear()
        self.bank.write_text(json.dumps({"banked_resets": [{}] * 205}))
        self.check("incomplete_check", ["KeyError"] * 205)
        failures = json.loads((self.directory / "failures.json").read_text())
        self.assertEqual(len(failures), 200)
        self.assertEqual(failures[0]["operation"], "inventory/5")

    def test_host_pressure_retried_without_consuming_stage(self):
        self.metrics["memory_free_percent"] = 19
        self.check("host_pressure")
        self.metrics["memory_free_percent"] = 40
        self.metrics["swap"].update(total_bytes=30 * guard.headroom.GIB, used_percent=94,
                                    free_bytes=2 * guard.headroom.GIB)
        self.check("host_pressure")
        self.metrics["swap"]["used_percent"] = 70
        self.metrics["swap"]["free_bytes"] = 200
        self.check("host_pressure")
        self.metrics["swap"]["free_bytes"] = 4 * guard.headroom.GIB
        self.assertFalse(self.sent or self.addresses)
        self.check("dispatched")

    def test_missing_measurement_fails_closed(self):
        self.metrics["swap"] = None
        self.check("host_pressure", ["measurement_unavailable"])
        self.assertFalse(self.sent)

    def test_deteriorating_headroom_prevents_second_dispatch(self):
        self.tasks.append(task("Singleton"))
        def change_headroom(*arguments):
            receipt = self.command(*arguments)
            if arguments[1] == "send":
                self.metrics["memory_free_percent"] = 26
            return receipt
        self.transport.side_effect = change_headroom
        self.check("dispatched")
        self.assertEqual([action[4] for action in self.sent], ["first"])

    def test_missing_queue_does_not_treat_in_flight_work_as_ready(self):
        self.queue.unlink()
        self.check("incomplete_check", ["FileNotFoundError"])
        self.assertFalse(self.sent)

    def test_new_window_does_not_overstate_delivery_of_previous_one(self):
        self.check("dispatched")
        self.readings["muse"] = [window(NOW + HOUR, pool="weekly")]
        self.check("dispatched")
        history = json.loads((self.directory / "state.json").read_text())["windows"]
        self.assertEqual({row["provider"]: row["last_decision"] for row in history.values()},
                         {"codex": "deferred_or_already_sent", "muse": "dispatched"})

    def test_only_ready_work_counts(self):
        self.tasks = [task("Marshall", responsibility="user"), task("Marshall", held=1),
                      task("Marshall", status="in_progress"), task("Marshall", reminder=guard.iso(NOW + HOUR)),
                      task("Singleton", blocked=True), task("Marshall", title="Post-freeze: maintenance"),
                      task("Marshall", title="Existing"), task("Adjutant")]
        self.queue.write_text(json.dumps({"in_flight": [{"title": "Existing", "repository": "occupied"}],
                                          "queued_after_in_flight": ["Later"],
                                          "unattended_queue": [{"title": "Review", "repository": "occupied"}]}))
        self.check("no_ready_work")
        self.assertFalse(self.addresses)
        self.queue.write_text(json.dumps({"unattended_queue": ["Queued maintenance"]}))
        self.check("dispatched")

    def test_singleton_fallback_and_parallel_admission(self):
        self.tasks = [task("Singleton")]
        self.check("dispatched")
        self.assertIn("second", self.sent[-1])
        self.now += 7 * HOUR
        self.tasks.append(task("Marshall"))
        self.check("dispatched")
        self.assertEqual(len(self.sent), 3)
        self.check("deferred_or_already_sent")
        self.assertEqual(len(self.sent), 3)

    def test_waiting_assignment_in_stoic_cannot_bypass_queue(self):
        self.queue.write_text(json.dumps({"in_flight": ["Work in progress"],
                                          "queued_after_in_flight": [{"task_id": "waiting"}],
                                          "unattended_queue": ["   "]}))
        self.tasks = [task("Marshall", id="waiting"), task("Marshall", title="Work in progress")]
        self.check("no_ready_work")
        self.assertFalse(self.sent)

    def test_busy_marshall_cannot_authorize_extra_work_under_limited_headroom(self):
        self.targets["marshall"] = "busy"
        self.tasks.append(task("Singleton"))
        self.metrics["memory_free_percent"] = 30
        self.check("deferred_or_already_sent")
        self.assertFalse(self.sent)
        self.tasks = [task("Singleton")]
        self.check("dispatched")
        self.assertIn("second", self.sent[0])

    def test_parallel_requires_host_and_provider_reserve(self):
        self.tasks.append(task("Singleton"))
        self.metrics["memory_free_percent"] = 30
        self.check("dispatched")
        self.metrics["memory_free_percent"] = 40
        self.readings["codex"][0]["used_percent"] = 80
        self.now += 7 * HOUR
        self.check("dispatched")
        self.assertEqual([action[4] for action in self.sent], ["first", "first"])

    def test_busy_role_defers_without_sending(self):
        self.targets["marshall"] = "busy"
        self.check("deferred_or_already_sent")
        self.assertFalse(self.sent)
        self.targets["marshall"] = "new"
        self.check("dispatched")
        self.assertIn("new", self.sent[-1])

    def test_retry_identical_request_after_lock_and_no_receipt(self):
        self.busy = True
        self.check("deferred_or_already_sent", ["busy", "busy"])
        self.busy = False
        self.readings["codex"][0]["used_percent"] += 1
        self.check("dispatched")
        self.assertEqual(self.sent[0], self.sent[1])

    def test_receipt_survives_cli_timeout_and_role_transfer(self):
        self.lost_receipt = True
        self.check("deferred_or_already_sent", ["timeout"])
        self.targets["marshall"] = "replacement"
        self.lost_receipt = False
        self.check("deferred_or_already_sent")
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(json.loads((self.directory / "state.json").read_text())["pending"])

    def test_dry_run_cannot_send_or_record_delivery(self):
        self.check("would_dispatch", apply=False)
        self.assertFalse(self.sent)
        self.assertFalse((self.directory / "state.json").exists())
        self.check("dispatched")

    def test_corrupt_state_never_rearms_and_failures_are_deduplicated(self):
        (self.directory / "state.json").write_text("private corrupt text")
        for _ in range(3):
            self.check("failed", ["JSONDecodeError"])
        failures = (self.directory / "failures.json").read_text()
        self.assertNotIn("private", failures)
        self.assertEqual(json.loads(failures)[0]["count"], 3)
        self.assertFalse(self.sent)


class TransportTests(unittest.TestCase):
    def test_target_admission_uses_live_database_and_role_helper(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "coordination.sqlite3"
            connection = sqlite3.connect(database)
            connection.executescript("""
                CREATE TABLE sessions(session_id, ended_at, turn_active);
                CREATE TABLE work_threads(thread_id, attention, quiet, snoozed_until);
                CREATE TABLE browser_sessions(thread_id);
                CREATE TABLE browser_inbox_wake(thread_id, paused, dispatching, retry_at);
                CREATE TABLE browser_message_queue(thread_id);
                CREATE TABLE thread_close_requests(thread_id, status);
                CREATE TABLE asks(session_id, status, blocking);
                CREATE TABLE messages(recipient_session_id, classification, delivered_at, suppressed_at);
                INSERT INTO sessions VALUES ('current', 123, 0);
                INSERT INTO work_threads VALUES ('current', 'idle', 0, NULL);
                INSERT INTO browser_sessions VALUES ('current');
            """)
            try:
                with patch.object(guard, "DATABASE", database), patch.object(guard, "command",
                        return_value="current\n") as command:
                    self.assertEqual(guard.resolve("marshall"), "current")
                    command.assert_called_with(guard.PYTHON, "-B", str(guard.AGENTS / "shared/standing_agents.py"),
                                               "marshall")
                    connection.execute("INSERT INTO messages VALUES ('current','action_required',NULL,NULL)")
                    connection.commit()
                    self.assertIsNone(guard.resolve("marshall"))
                    connection.execute("UPDATE messages SET delivered_at=1")
                    connection.execute("INSERT INTO browser_inbox_wake VALUES ('current',1,0,NULL)")
                    connection.commit()
                    self.assertIsNone(guard.resolve("marshall"))
                    connection.execute("UPDATE browser_inbox_wake SET paused=0, retry_at=9999999999")
                    connection.commit()
                    self.assertIsNone(guard.resolve("marshall"))
                    connection.execute("UPDATE browser_inbox_wake SET retry_at=NULL")
                    connection.execute("INSERT INTO browser_message_queue VALUES ('current')")
                    connection.commit()
                    self.assertIsNone(guard.resolve("marshall"))
                    connection.execute("DELETE FROM browser_message_queue")
                    connection.execute("INSERT INTO thread_close_requests VALUES ('current','queued')")
                    connection.commit()
                    self.assertIsNone(guard.resolve("marshall"))
            finally:
                connection.close()

    def test_locked_database_then_success(self):
        arguments = ("agent-coord", "send", "--request-id", "constant")
        responses = [subprocess.CompletedProcess(arguments, 1, "", "database is locked"),
                     subprocess.CompletedProcess(arguments, 75, "", "busy"),
                     subprocess.CompletedProcess(arguments, 0, "ok", "")]
        with patch.object(guard.subprocess, "run", side_effect=responses) as run, patch.object(guard.time, "sleep"):
            self.assertEqual(guard.command(*arguments), "ok")
            self.assertEqual([call.args[0] for call in run.call_args_list], [arguments] * 3)

    def test_failure_never_exposes_cli_output(self):
        result = subprocess.CompletedProcess([], 1, "sensitive text", "sensitive error")
        with patch.object(guard.subprocess, "run", return_value=result):
            with self.assertRaisesRegex(guard.Unavailable, "^exit_1$"):
                guard.command("agent-coord")

    def test_launch_agent_uses_pinned_runtime_and_dedicated_identity(self):
        definition = plistlib.loads((ROOT / "launchd/com.rquinonez.subscription-capacity.plist").read_bytes())
        installed = Path("/opt/projects/workstation")
        self.assertEqual(definition["ProgramArguments"], [guard.PYTHON, "-B", str(installed / "scripts" /
                         "guard_subscription_capacity.py"), "--apply"])
        self.assertEqual(definition["EnvironmentVariables"]["AGENT_COORD_SESSION_ID"], guard.SERVICE)
        self.assertTrue(definition["RunAtLoad"])
        self.assertLessEqual(definition["StartInterval"], 600)


if __name__ == "__main__":
    unittest.main()
