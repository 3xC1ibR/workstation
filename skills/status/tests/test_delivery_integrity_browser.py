"""In the browser: a response that cannot reach the agent keeps its card open, and is not offered when it cannot arrive."""
from pathlib import Path
import sys
import tempfile
import threading
import unittest

import test_response_browser as fixtures

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from delivery_store import Deliveries, publish
from ribbon_field_asks import AskReader
from status_server import make_server

DELIVERY = {"title": "Merge the queue patch", "summary": "Fixes a race in thread sync.", "work_type": "staff_work",
            "domain": "infra", "recommended_default": "Merge and restart.",
            "decision": {"question": "Merge it?", "options": ["Hold for review"]}}


@unittest.skipUnless(fixtures.sync_playwright, "Playwright is required for browser verification")
class DeliveryIntegrityBrowserTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.messages, self.failure, self.reachable = [], None, True
        self.delivery = publish(DELIVERY, workspace="/project", thread_id="thread-review", root=self.root)
        self.server = make_server(self.root, 0, ask_reader=AskReader(lambda: {"available": True, "reason": None, "asks": []}),
                                  message_sender=self.message, ribbon_field_check=lambda: self.reachable)
        worker = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        driver = fixtures.sync_playwright().start()
        self.addCleanup(driver.stop)
        browser = driver.chromium.launch()
        self.addCleanup(browser.close)
        self.page = browser.new_page(viewport={"width": 390, "height": 844}, color_scheme="dark")
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.failures = []
        self.page.on("pageerror", lambda error: self.failures.append(str(error)))

    def message(self, session_id, text):
        if self.failure:
            raise ValueError(self.failure)
        self.messages.append((session_id, text))
        return {"queued": True}

    def response(self):
        return next(entry for entry in Deliveries(self.root).list()["deliveries"] if entry["id"] == self.delivery)["response"]

    def open_card(self):
        self.page.goto(self.origin + "/")
        card = self.page.locator("#triage-card-host")
        fixtures.expect(card).to_contain_text("Merge the queue patch")
        return card

    def test_a_failed_approval_keeps_the_card_open_with_his_note_and_records_nothing(self):
        self.failure = "Review the paused queue in Ribbon Field before sending this message."
        card = self.open_card()
        card.locator(".response-note").fill("Merge after the nightly run.")
        card.get_by_role("button", name="Approve", exact=True).click()
        alert = self.page.locator("#review-error")
        fixtures.expect(alert).to_contain_text("Not sent to the agent, and nothing was recorded")
        fixtures.expect(alert).to_contain_text("paused queue")
        self.assertEqual(alert.get_attribute("role"), "alert")
        fixtures.expect(card).to_contain_text("Merge the queue patch")
        fixtures.expect(card.locator(".response-note")).to_have_value("Merge after the nightly run.")
        self.assertIsNone(self.response())
        self.assertEqual(self.messages, [])
        # Once Ribbon Field takes it, the same press sends and records it.
        self.failure = None
        card.get_by_role("button", name="Approve", exact=True).click()
        fixtures.expect(self.page.locator("#review-notice")).to_contain_text("sent to")
        self.assertEqual(self.response()["type"], "accepted")
        self.assertTrue(self.response()["notified_at"])
        self.assertEqual(len(self.messages), 1)
        self.assertIn("Note: Merge after the nightly run.", self.messages[0][1])
        self.assertEqual(self.failures, [])

    def test_responses_that_cannot_reach_the_agent_are_disabled_up_front(self):
        self.reachable = False
        card = self.open_card()
        fixtures.expect(card.get_by_role("status")).to_contain_text("Ribbon Field isn't answering on this Mac")
        fixtures.expect(card.get_by_role("button", name="Approve", exact=True)).to_be_disabled()
        fixtures.expect(card.get_by_role("button", name="Reply", exact=True)).to_be_disabled()
        self.assertEqual(self.messages, [])
        self.assertIsNone(self.response())
        self.assertEqual(self.failures, [])

    def test_report_recommended_choice_rationale_spans_full_text_column(self):
        from build_status import render
        from register_status import register
        report = {**fixtures.document(), "decisions": [{
            "question": "Launch the overnight evaluation?",
            "recommendation": "Launch full run",
            "why": "Settles the open benchmark question.",
            "reversibility": "reversible",
            "confidence": "high",
            "options": [
                {"label": "Launch full run", "recommended": True,
                 "summary": "Runs the local and hosted evaluation suite with zero public repository writes.",
                 "upside": "Delivers hard measurements by morning.",
                 "downside": "Uses about seven hours of background quota."},
                {"label": "Hold until morning", "summary": "Keeps background quota untouched tonight.",
                 "upside": "Saves overnight quota.", "downside": "Delays the benchmark."}
            ]
        }]}
        report_id = register(report, render(report), workspace="/project", operation="fellowship-eval",
                             thread_id="thread-review", root=self.root)
        self.page.set_viewport_size({"width": 1280, "height": 900})
        self.page.route("**/*:8447/**", lambda route: route.abort())
        self.page.goto(f"{self.origin}/reports/{report_id}")
        detail = self.page.locator(".choice-detail").first
        detail.wait_for(timeout=5000)
        box = detail.bounding_box()
        self.assertIsNotNone(box)
        self.assertGreater(box["width"], 300)
        self.assertLess(box["height"], 200)
        self.assertEqual(self.failures, [])


if __name__ == "__main__":
    unittest.main()
