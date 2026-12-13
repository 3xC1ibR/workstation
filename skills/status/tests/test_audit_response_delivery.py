"""The audit of recorded Approve and Reply responses reports the ones that never reached their agent."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from audit_response_delivery import audit, markdown
from build_status import render
from delivery_store import publish
from register_status import register
from status_store import StatusReports
from usage_events import UsageEvents

DELIVERY = {"title": "Merge the queue patch", "summary": "Fixes a race in thread sync.",
            "recommended_default": "Merge and restart.", "decision": {"question": "Merge it?", "options": ["Hold for review"]}}
REPORT = {"title": "Nightly backup review", "subject": "operator", "generated_at": "2026-12-10T10:00:00Z",
          "summary": "The review trigger can move to the backup's completion event.",
          "decisions": [{"question": "Move the review trigger?", "recommendation": "Move it.", "why": "The backup finishes at varying times."}]}


class ResponseDeliveryAuditTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "inbox"
        self.database = Path(directory.name) / "state.sqlite3"
        connection = sqlite3.connect(self.database)
        connection.execute("CREATE TABLE thread_turns (thread_id TEXT, turn_seq INTEGER, started_at REAL)")
        connection.execute("INSERT INTO thread_turns VALUES ('thread-told', 1, ?)",
                           (datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc).timestamp(),))
        connection.commit()
        connection.close()

    def deliver(self, title, thread, at, *, notified=False, response="accepted"):
        identifier = publish({**DELIVERY, "title": title}, workspace="/project", thread_id=thread, root=self.root)
        recorded = {"type": response, "choice": "recommended_default" if response == "accepted" else None, "note": None,
                    "at": at, "version": identifier, **({"notified_at": at} if notified else {})}
        state = {"read_at": at, "read_version": identifier, "discussed_at": None, "response": recorded, "history": []}
        (self.root / "delivery-state").mkdir(exist_ok=True)
        (self.root / "delivery-state" / (identifier + ".json")).write_text(json.dumps(state), encoding="utf-8")
        return identifier

    def test_responses_are_counted_under_the_rule_in_force_and_only_broken_rules_are_stranded(self):
        early = self.deliver("Recorded only", "thread-early", "2026-12-02T07:13:25+00:00")
        middle = self.deliver("Sent after recording", "thread-middle", "2026-12-10T15:00:07+00:00", notified=True)
        stranded = self.deliver("Stranded approval", "thread-silent", "2026-12-13T08:34:11+00:00")
        told = self.deliver("Sent approval", "thread-told", "2026-12-12T16:08:06+00:00", notified=True)
        unlinked = self.deliver("No conversation", None, "2026-12-13T08:40:00+00:00")
        self.deliver("Closed, not sent by design", "thread-closed", "2026-12-13T08:32:29+00:00", response="absorbed")
        report = register(REPORT, render(REPORT), workspace="/project", thread_id="thread-told", root=self.root)
        operation = StatusReports(self.root)._manifest(report)["operation_id"]
        (self.root / "operation-triage").mkdir(exist_ok=True)
        (self.root / "operation-triage" / (operation + ".json")).write_text(json.dumps(
            {"type": "accepted", "at": "2026-12-13T08:33:40+00:00", "version": report, "choice": "recommended_default"}), encoding="utf-8")
        usage = UsageEvents(self.root)
        usage.record("response", item_kind="delivery", item=stranded, action="accept")
        # The page's event carries the time it was recorded; match the response to it.
        log = next((self.root / "usage").glob("*.jsonl"))
        event = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
        log.write_text(json.dumps({**event, "at": "2026-12-13T08:34:11.020000+00:00"}) + "\n", encoding="utf-8")

        result = audit(self.root, self.database)
        self.assertEqual(result["counts"]["delivery"]["recorded"], 5)
        self.assertEqual(result["counts"]["delivery"]["unsent"], 3)
        self.assertEqual(result["counts"]["delivery"]["by_rule"], {
            "recorded_only": {"recorded": 1, "unsent": 1}, "sent_after_recording": {"recorded": 1, "unsent": 0},
            "sent_before_recording": {"recorded": 3, "unsent": 2}})
        self.assertEqual(result["counts"]["report"], {"recorded": 1, "unsent": 1, "by_rule": {
            "recorded_only": {"recorded": 0, "unsent": 0}, "sent_after_recording": {"recorded": 0, "unsent": 0},
            "sent_before_recording": {"recorded": 1, "unsent": 1}}})
        entries = {entry["item"]: entry for entry in result["responses"]}
        self.assertEqual(set(entries), {early, middle, stranded, told, unlinked, report})
        self.assertEqual({entry["item"] for entry in result["stranded"]}, {stranded, report})
        self.assertIs(entries[stranded]["recorded_by_review_page"], True)
        self.assertEqual(entries[stranded]["conversation_turns_since"], 0)       # the agent has not run since
        self.assertIs(entries[report]["recorded_by_review_page"], False)
        self.assertEqual(entries[report]["conversation_turns_since"], 1)
        self.assertIs(entries[unlinked]["stranded"], False)                       # nothing to send to
        self.assertIs(entries[early]["stranded"], False)                          # recorded before anything was sent
        table = markdown(result)
        self.assertIn("Stranded approval", table)
        self.assertNotIn("Recorded only |", table)

    def test_a_response_on_a_superseded_version_is_not_stranded_and_an_unreadable_database_is_unknown(self):
        first = self.deliver("Plan", "thread-silent", "2026-12-13T08:34:11+00:00")
        publish({**DELIVERY, "title": "Plan", "summary": "Revised."}, workspace="/project", thread_id="thread-silent",
                replaces=first, root=self.root)
        entry = audit(self.root, self.database.with_name("absent.sqlite3"))["responses"][0]
        self.assertIs(entry["on_latest_version"], False)
        self.assertIs(entry["stranded"], False)
        self.assertIsNone(entry["conversation_turns_since"])


if __name__ == "__main__":
    unittest.main()
