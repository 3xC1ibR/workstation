"""The user's edits to change plans: validation, optimistic atomic saves, the service, and read_responses output."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from build_status import render
from delivery_store import publish
from plan_edits import PlanEdits, item_plans, normalize, resolve, summary_lines
from register_status import register
from status_store import ResponseConflict, StatusError
from status_server import make_server

ROWS = [
    {"action": "add", "target": "Fallback check", "proposed": "Daily"},
    {"action": "modify", "target": "Review start", "current": "02:00", "proposed": "02:15"},
    {"action": "replace", "target": "Wake trigger", "current": "Timer", "proposed": "Completion event"},
    {"action": "remove", "target": "Hourly scan", "current": "Every hour"},
    {"action": "unchanged", "target": "Backup deadline"},
]
REPORT = {"title": "Night shift", "subject": "Operations", "generated_at": "2026-12-10T08:00:00Z",
          "summary": "Adjust the overnight review schedule.",
          "plan_diffs": [{"title": "Review schedule", "changes": ROWS}],
          "sections": [{"title": "Fallbacks", "plan_diff": {"changes": [ROWS[0]]}}]}
DELIVERY = {"title": "Night shift", "summary": "Adjust the overnight review schedule.", "recommended_default": "Apply the plan",
            "plan_diff": {"changes": ROWS[:3]}}
PLANS = item_plans("report", REPORT)


class NormalizeTests(unittest.TestCase):
    def test_plans_are_found_at_the_top_level_and_in_sections(self):
        self.assertEqual(list(PLANS), ["plan_diffs[0]", "sections[0].plan_diff"])
        self.assertEqual(list(item_plans("delivery", DELIVERY)), ["plan_diff"])

    def test_edits_that_match_the_agent_rows_are_not_kept(self):
        edits = {"plan_diffs[0]": {"rows": {"1": {"included": True, "target": "Review start", "proposed": " 02:15 ", "note": " "}},
                                   "added": []}}
        self.assertEqual(normalize(PLANS, edits), {})

    def test_valid_edits_are_kept_and_trimmed(self):
        edits = {"plan_diffs[0]": {"rows": {"1": {"proposed": " 02:30 ", "note": "Later is safer"}, "3": {"included": False}},
                                   "added": [{"id": "a1", "target": " Weekly audit ", "proposed": "Sundays"}]}}
        self.assertEqual(normalize(PLANS, edits), {"plan_diffs[0]": {
            "rows": {"1": {"proposed": "02:30", "note": "Later is safer"}, "3": {"included": False}},
            "added": [{"id": "a1", "target": "Weekly audit", "proposed": "Sundays"}]}})

    def test_invalid_edits_are_refused(self):
        cases = [
            {"sections[9].plan_diff": {"rows": {}}},
            {"plan_diffs[0]": {"rows": {"5": {"included": False}}}},
            {"plan_diffs[0]": {"rows": {"-1": {"included": False}}}},
            {"plan_diffs[0]": {"rows": {"3": {"proposed": "Something"}}}},          # a removal has no proposed state
            {"plan_diffs[0]": {"rows": {"0": {"target": ""}}}},
            {"plan_diffs[0]": {"rows": {"0": {"target": "x" * 201}}}},
            {"plan_diffs[0]": {"rows": {"0": {"included": "no"}}}},
            {"plan_diffs[0]": {"rows": {"0": {"colour": "red"}}}},
            {"plan_diffs[0]": {"added": [{"id": "a", "target": "One"}, {"id": "a", "target": "Two"}]}},
            {"plan_diffs[0]": {"added": [{"id": "Not valid!", "target": "One"}]}},
            {"plan_diffs[0]": {"added": [{"id": f"a{index}", "target": "One"} for index in range(21)]}},
            {"plan_diffs[0]": {"deleted": []}},
            [],
        ]
        for edits in cases:
            with self.subTest(edits=edits), self.assertRaises(StatusError):
                normalize(PLANS, edits)

    def test_resolution_lists_every_row_with_the_users_decision_and_the_agents_original(self):
        record = {"plans": normalize(PLANS, {"plan_diffs[0]": {
            "rows": {"1": {"proposed": "02:30", "note": "Later is safer"}, "3": {"included": False}},
            "added": [{"id": "a1", "target": "Weekly audit", "proposed": "Sundays"}]}})}
        plan, untouched = resolve(PLANS, record)
        self.assertTrue(plan["edited"])
        self.assertFalse(untouched["edited"])
        self.assertEqual(len(plan["changes"]), len(ROWS) + 1)
        changed = plan["changes"][1]
        self.assertEqual((changed["proposed"], changed["original"], changed["note"], changed["author"]),
                         ("02:30", {"proposed": "02:15"}, "Later is safer", "agent"))
        self.assertFalse(plan["changes"][3]["included"])
        self.assertNotIn("original", plan["changes"][3])
        self.assertEqual(plan["changes"][-1], {"index": None, "author": "user", "action": "add", "id": "a1",
                                               "target": "Weekly audit", "proposed": "Sundays", "included": True})
        self.assertEqual(summary_lines(PLANS, record), [
            "Changed Review start: 02:15 → 02:30", "Note on Review start: Later is safer", "Skipped: Hourly scan",
            "Added: Weekly audit → Sundays"])


class StoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = PlanEdits(self.root)
        self.version = "a" * 64

    def test_round_trip_and_revisions(self):
        self.assertEqual(self.store.read(self.version)["revision"], 0)
        self.assertIsNone(self.store.summary(self.version, PLANS))
        first = self.store.save(self.version, PLANS, {"plan_diffs[0]": {"rows": {"4": {"included": False}}}}, 0)
        self.assertEqual(first["revision"], 1)
        self.assertEqual(self.store.read(self.version), first)
        with self.assertRaises(ResponseConflict):
            self.store.save(self.version, PLANS, {}, 0)
        second = self.store.save(self.version, PLANS, {}, 1)
        self.assertEqual((second["revision"], second["plans"]), (2, {}))
        self.assertEqual(sorted(path.name for path in (self.root / "plan-edits").iterdir()),
                         [self.version + ".json", self.version + ".lock"])     # nothing half-written is left behind

    def test_concurrent_saves_from_one_revision_admit_exactly_one(self):
        def attempt(index):
            try:
                self.store.save(self.version, PLANS, {"plan_diffs[0]": {"rows": {str(index % 5): {"note": f"note {index}"}}}}, 0)
                return True
            except ResponseConflict:
                return False
        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(attempt, range(16)))
        self.assertEqual(outcomes.count(True), 1)
        self.assertEqual(self.store.read(self.version)["revision"], 1)

    def test_an_unreadable_record_is_reported_and_replaced_by_the_next_save(self):
        (self.root / "plan-edits").mkdir()
        (self.root / "plan-edits" / (self.version + ".json")).write_text("{broken")
        self.assertTrue(self.store.summary(self.version, PLANS)["unreadable"])
        self.assertEqual(self.store.save(self.version, PLANS, {}, 0)["revision"], 1)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.report = register(REPORT, render(REPORT), workspace="/project", agent="owner", provider="codex",
                               operation="night-shift", root=self.root)
        self.delivery = publish(DELIVERY, workspace="/project", agent="owner", provider="codex", key="night-shift",
                                root=self.root)
        self.server = make_server(self.root, 0, coord_db=self.root / "absent.sqlite3",
                                  ask_reader=mock.Mock(current=lambda: {"available": False, "reason": "test", "asks": []}))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.token = self.call("/api/config")[1]["token"]

    def call(self, path, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            headers = {"Content-Type": "application/json", "Origin": getattr(self, "origin", ""),
                       "X-Status-Token": getattr(self, "token", "")}
            connection.request("GET" if body is None else "POST", path, body=None if body is None else json.dumps(body), headers=headers)
            response = connection.getresponse()
            raw = response.read()
            return response.status, (json.loads(raw) if response.getheader("Content-Type", "").startswith("application/json") else raw.decode())
        finally:
            connection.close()

    def test_pages_name_each_plan_and_row_and_load_the_editor(self):
        status, page = self.call(f"/reports/{self.report}")
        self.assertEqual(status, 200)
        for marker in ('data-plan="plan_diffs[0]"', 'data-plan="sections[0].plan_diff"', 'data-row="4" data-action="unchanged"',
                       "/plan_edits.js", '"plan_edits"'):
            self.assertIn(marker, page)
        status, page = self.call(f"/deliveries/{self.delivery}")
        self.assertEqual(status, 200)
        self.assertIn('data-plan="plan_diff"', page)
        self.assertIn("/plan_edits.js", page)
        self.assertEqual(self.call("/plan_edits.js")[0], 200)

    def test_save_read_and_conflict_for_reports_and_deliveries(self):
        for kind, identifier, location in (("report", self.report, "plan_diffs[0]"), ("delivery", self.delivery, "plan_diff")):
            with self.subTest(kind=kind):
                status, initial = self.call(f"/api/plan-edits/{kind}/{identifier}")
                self.assertEqual((status, initial["editable"], initial["record"]["revision"]), (200, True, 0))
                edits = {location: {"rows": {"1": {"proposed": "02:30"}, "0": {"included": False}},
                                    "added": [{"id": "z9", "target": "Weekly audit"}]}}
                status, saved = self.call("/api/plan-edits", {"kind": kind, "id": identifier, "revision": 0, "plans": edits})
                self.assertEqual(status, 200)
                self.assertEqual(saved["record"]["revision"], 1)
                self.assertIn("Skipped: Fallback check", saved["summary"])
                self.assertEqual(self.call(f"/api/plan-edits/{kind}/{identifier}")[1]["record"]["plans"], saved["record"]["plans"])
                status, refused = self.call("/api/plan-edits", {"kind": kind, "id": identifier, "revision": 0, "plans": {}})
                self.assertEqual(status, 409)
                status, refused = self.call("/api/plan-edits", {"kind": kind, "id": identifier, "revision": 1,
                                                                "plans": {location: {"rows": {"99": {"included": False}}}}})
                self.assertEqual(status, 400)

    def test_only_the_latest_version_is_editable(self):
        newer = register({**REPORT, "summary": "A newer schedule."}, "<h1>Newer</h1>", workspace="/project", agent="owner",
                         provider="codex", operation="night-shift", root=self.root)
        self.assertFalse(self.call(f"/api/plan-edits/report/{self.report}")[1]["editable"])
        status, _ = self.call("/api/plan-edits", {"kind": "report", "id": self.report, "revision": 0, "plans": {}})
        self.assertEqual(status, 409)
        self.assertTrue(self.call(f"/api/plan-edits/report/{newer}")[1]["editable"])

    def test_edits_require_the_page_token(self):
        self.token = "wrong"
        status, _ = self.call("/api/plan-edits", {"kind": "report", "id": self.report, "revision": 0, "plans": {}})
        self.assertEqual(status, 403)

    def test_read_responses_reports_edits_and_stays_compatible(self):
        command = [sys.executable, "-B", str(SCRIPTS / "read_responses.py"), "--inbox", str(self.root)]
        before = json.loads(subprocess.run(command + ["--delivery", self.delivery], capture_output=True, text=True, check=True).stdout)
        self.assertIsNone(before["deliveries"][0]["plan_edits"])
        self.call("/api/plan-edits", {"kind": "delivery", "id": self.delivery, "revision": 0,
                                      "plans": {"plan_diff": {"rows": {"2": {"included": False, "note": "Keep the timer"}}}}})
        self.call("/api/plan-edits", {"kind": "report", "id": self.report, "revision": 0,
                                      "plans": {"sections[0].plan_diff": {"added": [{"id": "n1", "target": "Monthly drill"}]}}})
        delivery = json.loads(subprocess.run(command + ["--delivery", self.delivery], capture_output=True, text=True,
                                             check=True).stdout)["deliveries"][0]
        for key in ("id", "response", "history", "document_state", "place"):
            self.assertIn(key, delivery)
        edited = delivery["plan_edits"]
        self.assertEqual((edited["version"], edited["revision"]), (self.delivery, 1))
        wake = edited["plans"][0]["changes"][2]
        self.assertEqual((wake["target"], wake["included"], wake["note"]), ("Wake trigger", False, "Keep the timer"))
        report = json.loads(subprocess.run(command + ["--workspace", "/project"], capture_output=True, text=True,
                                           check=True).stdout)["responses"]
        listed = next(entry for entry in report if entry["id"] == self.report)
        added = listed["plan_edits"]["plans"][1]["changes"][-1]
        self.assertEqual((added["author"], added["target"]), ("user", "Monthly drill"))


if __name__ == "__main__":
    unittest.main()
