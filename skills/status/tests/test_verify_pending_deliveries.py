"""Exercise the pending verifier against real Status records and temporary Git repositories."""

from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from delivery_store import Deliveries, publish
from verify_pending_deliveries import Probes, Verifier, dated_windows, markdown, pending_records, read_project_states


OBSERVED = datetime.fromisoformat("2026-12-12T19:00:00+00:00")
RECEIVED = "2026-12-11T19:00:00+00:00"
ZONE = ZoneInfo("America/Chicago")
SLUG = "example/queue"
PULLS = [f"https://github.com/{SLUG}/pull/{number}" for number in (1, 2)]


class PendingVerifierTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = Deliveries(self.root / "inbox")
        self.probes = Probes(self.root / "failures.jsonl")
        self.verifier = Verifier(self.store, self.probes, self.root, OBSERVED, ZONE, 14, True, [])

    def publish(self, title="Queue readiness", *, agent="agent", workspace="/work", body=None,
                key=None, **extra):
        document = {"title": title, "summary": "Readiness of the queue.", **extra}
        identifier = publish(document, root=self.store.root, workspace=workspace, agent=agent, body=body, key=key)
        return self.store.version(identifier)

    def verify(self, record, **changes):
        return self.verifier.verify({**record, "received_at": RECEIVED, "asked_since": RECEIVED, **changes})

    def test_inventory_keeps_never_opened_latest_version_and_excludes_closed_and_withdrawn(self):
        first = self.publish(key="queue", recommended_default="Wait until Friday.")
        second = self.publish(key="queue", recommended_default="Wait until Saturday.")
        other = self.publish("Separate report", agent="other")
        withdrawn = self.publish("Withdrawn report")
        closed = self.publish("Closed report")
        self.store.withdraw(withdrawn["id"], "No longer applicable.")
        self.store.respond(closed["id"], "read")
        records, unreadable, total = pending_records(self.store)
        self.assertEqual((unreadable, total), (0, 4))
        self.assertEqual({record["id"] for record in records}, {second["id"], other["id"]})
        self.assertTrue(all(record["read_at"] is None for record in records))
        records, _, _ = pending_records(self.store, "agent", "/work")
        self.assertEqual([record["id"] for record in records], [second["id"]])
        historical = self.store.version(first["id"])
        self.assertFalse(self.verify(historical)["latest"])

    def test_response_since_keeps_its_activity_semantics(self):
        card = self.publish()
        args = [sys.executable, "-B", str(SCRIPTS / "read_responses.py"), "--inbox", str(self.store.root),
                "--deliveries", "--agent", "agent"]
        baseline = json.loads(subprocess.check_output(args, text=True))
        recent = json.loads(subprocess.check_output(args + ["--since", "2026-11-01T00:00:00Z"], text=True))
        self.assertEqual([item["id"] for item in baseline["deliveries"]], [card["id"]])
        self.assertEqual(recent["deliveries"], [])

    def test_expiry_can_use_timestamp_or_explicit_dates(self):
        for title, attributes in [
            ("Review deadline", {"deadline": "2026-12-12T18:59:59Z"}),
            ("Neighborhood shuttle Dec 9–11: timetable", {"domain": "life"}),
            ("Queue service", {"body": "**Window:** 2026-12-09 to 2026-12-11"}),
        ]:
            with self.subTest(title=title, attributes=attributes):
                row = self.verify(self.publish(title, **attributes))
                self.assertEqual((row["status"], row["recommended_action"]), ("stale_expired", "withdraw"))
        for title, attributes in [
            ("Queue service Dec 9–12: readiness", {}),
            ("Queue service", {"body": "Measurements from Dec 3–5, 2026."}),
            ("Queue service Dec 12–18: readiness", {}),
        ]:
            self.assertEqual(self.verify(self.publish(title, **attributes))["status"], "valid")
        historical = self.verify(self.publish("Research aggregate Dec 9–11: findings"))
        self.assertEqual(historical["status"], "needs_agent_judgment")
        record = {"title": "Holiday service Dec 30–Jan 2, 2027", "received_at": RECEIVED}
        window = next(dated_windows(record, "", ZONE))
        self.assertEqual(tuple(map(str, window[2:])), ("2026-12-30", "2027-01-02"))

    def test_age_is_a_review_signal_for_an_unacted_card(self):
        card = self.publish()
        row = self.verify(card, asked_since="2026-11-24T18:59:59Z")
        self.assertEqual((row["age_days"], row["status"], row["recommended_action"]), (18, "stale_unacted", "review"))

    def test_pr_states_separate_a_merge_ask_from_an_informational_link(self):
        decision = self.publish(recommended_default="Merge to main.", links=[{"label": "Pull request", "target": PULLS[0]}])
        informational = self.publish(body=f"Completed benchmark evidence: {PULLS[0]}")
        for status, expected in (("MERGED", "stale_merged"), ("CLOSED", "stale_closed_pr"), ("OPEN", "valid")):
            pull = {"url": PULLS[0], "state": status, "baseRefName": "main", "isDraft": status == "OPEN"}
            with self.subTest(status=status), patch.object(self.verifier, "fetch_pull", return_value=(pull, None)):
                self.assertEqual(self.verify(decision)["status"], expected)
                row = self.verify(informational)
                self.assertEqual(row["status"], "valid")
                self.assertEqual(row["evidence"][0]["observed_state"], "DRAFT" if status == "OPEN" else status)

    def test_mixed_change_plan_identifies_the_specific_pull_row(self):
        plan = {"changes": [{"action": "modify", "target": "Queue", "current": "Old", "proposed": "Merge PR 1"},
                            {"action": "remove", "target": "Separate job", "current": "Enabled", "effect": "Stops it"}]}
        card = self.publish(recommended_default="Carry out the checked rows.", plan_diff=plan,
                            links=[{"label": "Changes", "target": PULLS[0]}])
        with patch.object(self.verifier, "fetch_pull", return_value=({"state": "MERGED", "baseRefName": "main"}, None)):
            row = self.verify(card)
        self.assertEqual((row["stale_plan_rows"], row["recommended_action"]), ([1], "reversion"))

    def test_structurally_ambiguous_pull_references_require_review(self):
        card = self.publish(recommended_default="Review the prepared materials.",
                            body=f"Historical pull request {PULLS[0]}. Related pull request {PULLS[1]}.")
        with patch.object(self.verifier, "fetch_pull", return_value=({"state": "MERGED", "baseRefName": "main"}, None)):
            row = self.verify(card)
        self.assertEqual((row["status"], row["recommended_action"]), ("needs_agent_judgment", "review"))

    def test_stoic_get_and_dated_operational_decisions_keep_independent_evidence(self):
        card = self.publish("HoldCo: queue review", recommended_default="Start the trial.")
        discovery = {"items": [{"type": "project", "id": "project", "title": "HoldCo"}], "has_more": False}
        get = {"id": "project", "details": {"name": "HoldCo", "status": "paused"}}
        with patch.object(self.verifier, "stoic_get", side_effect=[(discovery, None), (get, None)]):
            self.assertEqual(self.verify(card)["status"], "stale_project_paused")
        file = self.root / "operational.json"
        declaration = {"project": "HoldCo", "status": "paused", "effective_at": "2026-12-08T12:00:00-06:00",
                       "source": "Dated operating record"}
        file.write_text(json.dumps([declaration]))
        self.verifier.project_states = read_project_states(file)
        get["details"]["status"] = "active"
        with patch.object(self.verifier, "stoic_get", side_effect=[(discovery, None), (get, None)]):
            row = self.verify(card)
        self.assertEqual(row["status"], "stale_project_paused")
        self.assertEqual([fact["status"] for fact in row["evidence"]], ["active", "paused"])

    def test_failure_log_omits_raw_process_diagnostics_and_bounds_retention(self):
        self.probes.log.write_text(" " * (120 * 1024))
        self.probes.delivery = "delivery-id"
        out, failure = self.probes.run("git", "check ancestry", "token-in-context",
                                      [sys.executable, "-c", "import sys; sys.exit('token-in-stderr')"])
        self.assertIsNone(out)
        self.assertEqual(failure["kind"], "probe_failed")
        entry = json.loads(self.probes.log.read_text())
        self.assertEqual((entry["surface"], entry["delivery"], entry["error"]), ("git", "delivery-id", "exit status 1"))
        self.assertNotIn("token-in-", self.probes.log.read_text())
        self.assertTrue(self.probes.log.with_suffix(".previous.jsonl").exists())
        self.assertEqual(self.probes.failures, 1)

    def test_missing_probe_is_a_review_signal(self):
        card = self.publish(recommended_default="Merge to main.", links=[{"label": "Pull request", "target": PULLS[0]}])
        with patch("verify_pending_deliveries.subprocess.run", side_effect=FileNotFoundError):
            row = self.verify(card)
        self.assertEqual(row["status"], "needs_agent_judgment")
        self.assertEqual(row["evidence"][0]["error"], "executable unavailable")
        self.assertEqual(self.probes.failures, 1)

    def test_real_git_patch_equivalence_ancestry_and_newer_paths(self):
        repository = self.root / "queue"
        repository.mkdir()
        seen_dates = {"GIT_AUTHOR_DATE": RECEIVED, "GIT_COMMITTER_DATE": RECEIVED}
        self.git(repository, "init", "-b", "main")
        (repository / "queue.txt").write_text("initial\n")
        self.git(repository, "add", ".")
        self.git(repository, "commit", "-m", "Initial", dates=seen_dates)
        self.git(repository, "checkout", "-b", "fix/queue")
        (repository / "queue.txt").write_text("fixed\n")
        self.git(repository, "commit", "-am", "Queue update", dates=seen_dates)
        ref = self.git(repository, "rev-parse", "HEAD").strip()
        self.git(repository, "checkout", "main")
        facts = []
        self.assertEqual(self.verifier.git_reference(repository, "fix/queue", RECEIVED, facts)["state"], "unmerged")
        self.git(repository, "cherry-pick", ref, dates={**seen_dates, "GIT_COMMITTER_DATE": OBSERVED.isoformat()})
        self.verifier.main_cache.clear()
        self.assertEqual(self.verifier.git_reference(repository, "fix/queue", RECEIVED, facts)["state"], "patch_equivalent")
        main = self.git(repository, "rev-parse", "HEAD").strip()
        self.assertEqual(self.verifier.git_reference(repository, main, RECEIVED, facts, commit=True)["state"], "ancestor")
        self.git(repository, "checkout", "fix/queue")
        (repository / "queue.txt").write_text("diverged\n")
        self.git(repository, "commit", "-am", "Different implementation", dates=seen_dates)
        overlap = self.verifier.git_reference(repository, "fix/queue", RECEIVED, facts)
        self.assertEqual((overlap["state"], overlap["overlapping_commits"]), ("overlap", [main]))
        self.assertEqual(facts, [])

    def git(self, directory, *args, dates=None):
        return subprocess.check_output(["git", "-C", str(directory), "-c", "user.name=Verifier Test",
                                        "-c", "user.email=verifier@example.test", "-c", "commit.gpgsign=false", *args],
                                       env={**os.environ, **(dates or {})}, text=True, stderr=subprocess.PIPE)

    def test_markdown_preserves_table_columns_for_card_titles(self):
        row = self.verify(self.publish("Queue | service"))
        report = {"observed_at": OBSERVED.isoformat(), "deliveries": [row], "unopened": 1,
                  "unreadable": 0, "failed_probes": 0, "counts": {"valid": 1}}
        self.assertIn(r"Queue \| service", markdown(report))


if __name__ == "__main__":
    unittest.main()
