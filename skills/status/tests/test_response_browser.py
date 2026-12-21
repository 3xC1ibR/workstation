"""Optional real-browser regression test; run with Playwright and Chromium installed."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import http.client
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.parse import urlsplit

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_status import render
from register_status import register
from status_server import make_server
from delivery_store import Deliveries, publish as publish_delivery
from document_state import DocumentStates
from ribbon_field_queue_fixture import ConversationQueue
from ribbon_field_asks import AskReader
from status_store import StatusError, StatusReports
from test_responses import document
from usage_events import UsageEvents


def wait_until(page, read, accept, timeout=10_000):
    """Poll read() from the test until accept(value) holds, then return that value.

    page.wait_for_function does not poll an async predicate: it settles on the first promise, whatever it resolves
    to. A page with an installed clock also runs no timers of its own. A condition on what the service has stored is
    therefore polled from here, on real time.
    """
    waited = 0
    while True:
        value = read()
        if accept(value):
            return value
        if waited >= timeout:
            raise AssertionError(f"Not reached within {timeout} ms; last read: {value!r}")
        page.wait_for_timeout(50)
        waited += 50


@unittest.skipUnless(sync_playwright, "Install Playwright and Chromium to run the browser regression")
class ReviewPageBrowserTests(unittest.TestCase):
    def resolve(self, ask_id, body, *, snooze=False):
        """Stand in for Ribbon Field: a test must never reach the real one on this machine."""
        if self.refuse_resolution:
            raise StatusError("Option is not one of the offered choices.")
        self.resolutions.append((ask_id, body, snooze))
        return {"id": ask_id, "status": "resolved"}

    def reply(self, ask, text, *, request_id=None):
        """Stand in for Ribbon Field's message queue."""
        self.replies.append((ask["id"], ask["session_id"], text))
        return {"queued": True, "id": "queue-item"}

    def message(self, session_id, text):
        """Stand in for Ribbon Field's item-message queue."""
        self.messages.append((session_id, text))
        return {"queued": True, "id": "message-item"}

    def setUp(self):
        self.resolutions, self.refuse_resolution, self.replies, self.messages = [], False, [], []
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.asks = [
            {"id": 7, "session_id": "thread-a", "kind": "approval", "title": "Approve the payout", "blocking": True,
             "detail": "First paragraph.\n\nSecond paragraph with https://example.com/console and more.", "options": [],
             "resolutions": ["approved", "declined", "dismissed"],
             "unblocks": "Live payouts.", "created_at": "2026-11-22T09:00:00+00:00", "cwd": "/project", "thread_title": "Operator",
             "thread_link": "agentcoord://thread/thread-a"}]
        self.server = make_server(self.root, 0, ask_reader=AskReader(lambda: {"available": True, "reason": None, "asks": self.asks}),
            ask_resolver=self.resolve, ask_replier=self.reply,
            message_sender=self.message)
        worker = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        driver = sync_playwright().start()
        self.addCleanup(driver.stop)
        browser = driver.chromium.launch()
        self.addCleanup(browser.close)
        self.page = browser.new_page(viewport={"width": 390, "height": 844}, color_scheme="dark")
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.failures = []
        self.page.on("pageerror", lambda error: self.failures.append(str(error)))

    def fits(self):
        self.assertTrue(self.page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

    def test_reading_clock_stops_when_hidden_and_attributes_the_sheet_and_decision(self):
        self.asks.clear()
        report = document()
        report_id = register(report, render(report), workspace="/project", root=self.root)
        delivery_id = publish_delivery(
            {"title": "Measurement receipt", "summary": "The verification passed.",
             "recommended_default": "Accept the measurement."}, workspace="/project", root=self.root,
            body="The observed interval met the stated limit.")
        page = self.page
        page.set_viewport_size({"width": 1360, "height": 900})
        page.emulate_media(reduced_motion="reduce")
        page.route("**/*:8447/**", lambda route: route.abort())
        page.clock.install()
        page.goto(self.origin + "/", wait_until="domcontentloaded", timeout=60_000)
        expect(page.locator("#triage-card-host")).to_contain_text("Measurement receipt")
        page.locator(".inspect-toggle").click()
        frame = page.frame_locator(".split-sheet-frame")
        paragraph = frame.get_by_text("The observed interval met the stated limit.")
        expect(paragraph).to_be_visible()
        paragraph.click()
        page.clock.fast_forward(4500)
        page.evaluate("""() => {
            Object.defineProperty(document, "visibilityState", {configurable: true, value: "hidden"});
            document.dispatchEvent(new Event("visibilitychange"));
        }""")
        endpoint = self.origin + f"/api/reading/delivery/{delivery_id}"
        before = wait_until(page, lambda: page.request.get(endpoint).json(), lambda reading: reading["active_dwell_ms"] >= 4000)
        self.assertEqual(before["view_count"], 1)
        page.clock.fast_forward(8 * 60 * 60 * 1000)
        self.assertEqual(page.request.get(endpoint).json(), before)
        page.evaluate("""() => {
            delete document.visibilityState;
            document.dispatchEvent(new Event("visibilitychange"));
        }""")
        page.locator(".split-close-btn").click()
        page.get_by_role("button", name="Approve", exact=True).click()
        decided = wait_until(page, lambda: page.request.get(endpoint).json(),
                             lambda reading: reading["dwell_before_decision_ms"] is not None)
        self.assertEqual(decided["view_count"], 1)
        self.assertGreaterEqual(decided["dwell_before_decision_ms"], before["active_dwell_ms"])
        self.assertLess(decided["dwell_before_decision_ms"], 30_000)
        page.goto(self.origin + f"/reports/{report_id}", wait_until="domcontentloaded", timeout=60_000)
        page.clock.fast_forward(65_000)
        endpoint = self.origin + f"/api/reading/report/{report_id}"
        reading = wait_until(page, lambda: page.request.get(endpoint).json(), lambda reading: reading["active_dwell_ms"] >= 4000)
        self.assertLessEqual(reading["active_dwell_ms"], 30_000)
        page.goto(self.origin + "/preferences", wait_until="domcontentloaded", timeout=60_000)
        self.assertEqual(page.request.get(endpoint).json()["active_dwell_ms"], 30_000)
        self.assertEqual(self.failures, [])

    def test_close_reasons_keep_distinct_wire_outcomes_and_send_nothing(self):
        item = publish_delivery({"title": "Payout audit", "summary": "Payouts reconciled.", "recommended_default": "File the reconciliation."},
                                workspace="/project", thread_id="thread-a", root=self.root)
        doc = document()
        report = register(doc, render(doc), workspace="/project", root=self.root)
        reports = StatusReports(self.root)
        reports.triage(report, "absorb", reason="noted")
        page, sent = self.page, []
        page.on("request", lambda request: sent.append(request.url) if "/api/item-message" in request.url else None)
        page.goto(self.origin + "/reports/" + report)
        expect(page.locator("#operation-triage")).to_have_count(0)        # no response controls in the navigation bar
        expect(page.locator("#item-response .response-status")).to_have_text("ClosedNoted")
        page.goto(self.origin + "/deliveries/" + item)
        expect(page.get_by_role("button", name="Mark done", exact=True)).to_have_count(0)
        expect(page.get_by_role("button", name="Dismiss", exact=True)).to_have_count(0)
        menu = page.locator('#delivery-response details[data-menu="close"]')
        expect(menu.locator("summary")).to_have_text("Close")
        menu.locator("summary").click()
        expect(menu.locator("button[data-reason]")).to_have_text(["Noted", "Already handled", "Don't want this", "No longer relevant"])
        expect(menu.locator(".menu-note")).to_have_text("Nothing is sent to the agent.")
        menu.get_by_role("button", name="Already handled", exact=True).click()
        expect(page.locator(".response-outcome .response-status")).to_have_text("ClosedAlready handled")
        response = Deliveries(self.root).record(item)["response"]
        self.assertEqual((response["type"], response["reason"], response.get("notified_at")), ("absorbed", "handled", None))
        page.goto(self.origin + "/?mode=all&view=done")
        expect(page.locator("#mode-all .row .flag-state")).to_have_text(["Closed", "Closed"])
        command = [sys.executable, "-B", str(Path(__file__).resolve().parents[1] / "scripts" / "read_responses.py"),
                   "--inbox", str(self.root), "--delivery", item]
        saved = json.loads(subprocess.check_output(command))["deliveries"][0]
        self.assertEqual((saved["status"], saved["response"]["type"], saved["response"]["reason"], saved["place"]),
                         ("absorbed", "absorbed", "handled", "closed"))
        self.assertEqual(saved["history"][-1]["action"], "absorb")
        page.goto(self.origin + "/deliveries/" + item)
        page.get_by_role("button", name="Reopen").click()
        menu.locator("summary").click()
        menu.get_by_role("button", name="Don't want this", exact=True).click()
        expect(page.locator(".response-outcome .response-status")).to_have_text("ClosedDon't want this")
        response = Deliveries(self.root).record(item)["response"]
        self.assertEqual((response["type"], response["reason"]), ("dismissed", "unwanted"))
        self.assertEqual((sent, self.messages), ([], []))                  # closing an item tells the agent nothing
        self.assertEqual(self.failures, [])

    def test_not_now_takes_a_date_and_the_caption_names_what_reaches_the_agent(self):
        item = publish_delivery({"title": "Payout audit", "summary": "Payouts reconciled.", "recommended_default": "File the reconciliation."},
                                workspace="/project", agent="ledger", thread_id="thread-a", root=self.root)
        unlinked = publish_delivery({"title": "Ledger notes", "summary": "Notes only."}, workspace="/project", agent="ledger", root=self.root)
        page, deliveries = self.page, Deliveries(self.root)
        page.goto(self.origin + "/deliveries/" + item)
        panel = page.locator("#delivery-response")
        expect(panel.locator(".response-caption")).to_have_text("Approve and Reply go to ledger now. Not now and Close notify no one.")
        expect(panel.locator(".triage-commit")).to_have_css("position", "static")        # no strip is fixed to an item's page
        menu = panel.locator('details[data-menu="not-now"]')
        menu.locator("summary").click()
        expect(menu.locator(".menu-note")).to_have_text("Comes back on the date, or sooner if the ask changes.")
        expect(menu.locator(".ask-snooze-choices > button")).to_have_text(["Tomorrow", "This weekend", "Next week"])
        menu.get_by_role("button", name="Tomorrow", exact=True).click()
        expect(page.locator(".response-outcome .response-status")).to_contain_text("Not now until ")
        record = deliveries.record(item)
        self.assertEqual((record["response"]["type"], record["place"]), ("snoozed", "not_now"))
        self.assertTrue(record["response"]["snooze_until"])
        expect(panel.get_by_role("button", name="Approve", exact=True)).to_have_count(0)   # set aside: the choices return with Reopen
        self.fits()
        page.goto(self.origin + "/?mode=all")
        expect(page.locator("#decisions")).to_be_hidden()
        page.locator("#not-now summary").click()
        expect(page.locator("#not-now .row")).to_contain_text("Not now until ")
        page.goto(self.origin + "/deliveries/" + item)
        page.get_by_role("button", name="Reopen", exact=True).click()
        expect(panel.get_by_role("button", name="Approve", exact=True)).to_be_enabled()
        self.assertIsNone(deliveries.record(item)["response"])
        page.goto(self.origin + "/deliveries/" + unlinked)                # no conversation: the caption says so instead
        expect(page.locator("#delivery-response .response-caption")).to_have_text(
            "No conversation is linked to this item, so ledger sees your response the next time it checks.")
        self.assertEqual(self.messages, [])
        self.assertEqual(self.failures, [])

    def test_a_delivery_that_asks_nothing_is_cleared_by_reading_and_takes_marks(self):
        item = publish_delivery({"title": "Ledger notes", "summary": "Notes only."}, workspace="/project", agent="ledger",
                                thread_id="thread-a", root=self.root)
        page, deliveries = self.page, Deliveries(self.root)
        self.assertEqual(deliveries.record(item)["place"], "unread_report")
        page.goto(self.origin + "/deliveries/" + item)
        panel = page.locator("#delivery-response")
        expect(panel.locator(".response-caption")).to_have_text("Reply goes to ledger now. Like, Dislike and Save notify no one.")
        for absent in ("Approve", "Done", "Next"):
            expect(panel.get_by_role("button", name=absent, exact=True)).to_have_count(0)
        expect(panel.locator("details[data-menu]")).to_have_count(0)        # nothing to defer or close: reading clears it
        panel.get_by_role("button", name="Reply", exact=True).click()       # with nothing written, Reply moves to the field
        expect(panel.locator(".response-note")).to_be_focused()
        self.assertIsNone(deliveries.record(item)["response"])
        expect(panel.locator(".mark-toggle")).to_have_text(["Like", "Dislike", "Save"])
        page.wait_for_function("document.querySelector('#delivery-response .mark-toggle') && !document.querySelector('#delivery-response .mark-toggle').disabled")
        self.assertEqual(deliveries.record(item)["place"], "closed")       # opening the page was reading it
        panel.locator(".response-note").fill("The reconciliation table is what I needed.")
        panel.get_by_role("button", name="Like", exact=True).click()
        expect(panel.get_by_role("button", name="Like", exact=True)).to_have_attribute("aria-pressed", "true")
        panel.get_by_role("button", name="Save", exact=True).click()
        saved = panel.get_by_role("button", name="Saved", exact=True)
        expect(saved).to_have_attribute("aria-pressed", "true")
        record = deliveries.record(item)
        self.assertEqual((record["rating"]["value"], record["rating"]["note"], bool(record["saved_at"]), record["response"], record["place"]),
                         ("liked", "The reconciliation table is what I needed.", True, None, "closed"))
        page.reload()
        expect(panel.get_by_role("button", name="Like", exact=True)).to_have_attribute("aria-pressed", "true")
        expect(panel.get_by_role("button", name="Dislike", exact=True)).to_have_attribute("aria-pressed", "false")
        expect(panel.get_by_role("button", name="Saved", exact=True)).to_have_attribute("aria-pressed", "true")
        self.fits()
        page.goto(self.origin + "/?mode=all&view=saved")
        expect(page.locator("#reports .row")).to_contain_text("Ledger notes")
        self.assertEqual(self.messages, [])                                # a mark is never a message
        self.assertEqual(self.failures, [])

    def test_a_report_decision_is_approved_beside_the_decision_and_reopened(self):
        doc = document()
        del doc["response_fields"]
        doc["decisions"] = [{"question": "Release the audit?", "recommendation": "Release on Monday.", "why": "Review complete.",
                             "options": [{"label": "Release on Monday.", "recommended": True}, {"label": "Hold for the auditor"}]}]
        report = register(doc, render(doc), workspace="/project", agent="ledger", thread_id="thread-a", root=self.root)
        page, reports = self.page, StatusReports(self.root)
        self.assertEqual(reports.operation(reports.operations()["operations"][0]["id"])["place"], "needs_response")
        page.goto(self.origin + "/reports/" + report)
        beside = page.locator("#operation-decisions li[data-decision-item] .operation-decision-controls")
        expect(page.locator("#item-response")).to_be_hidden()              # the response stands beside the decision it answers
        expect(beside.get_by_role("radio", name="Release on Monday.", exact=True)).to_be_checked()      # only the recommendation starts chosen
        expect(page.locator("#operation-decisions .decision-options")).to_be_hidden()                    # the options are stated once, as choices
        expect(beside.locator(".response-caption")).to_have_text("Approve and Reply go to ledger now. Not now and Close notify no one.")
        beside.get_by_role("radio", name="Hold for the auditor", exact=True).check()
        beside.get_by_role("button", name="Approve", exact=True).click()
        outcome = beside.locator(".response-outcome")
        expect(outcome.locator(".response-status")).to_have_text("ApprovedSent to the agent")
        expect(outcome.locator(".response-choice")).to_have_text("Hold for the auditor")
        expect(beside.get_by_role("button", name="Approve", exact=True)).to_have_count(0)
        triage = reports.operations()["operations"][0]["triage"]
        self.assertEqual((triage["type"], triage["choice"], triage["version"], bool(triage["notified_at"])), ("accepted", "Hold for the auditor", report, True))
        self.assertEqual(len(self.messages), 1)
        self.assertEqual(self.messages[0][0], "thread-a")
        self.assertIn("Approved: Hold for the auditor", self.messages[0][1])
        self.fits()
        outcome.get_by_role("button", name="Reopen", exact=True).click()
        expect(beside.get_by_role("button", name="Approve", exact=True)).to_be_enabled()
        expect(beside.get_by_role("radio", name="Release on Monday.", exact=True)).to_be_checked()
        self.assertIsNone(reports.operations()["operations"][0]["triage"])
        self.assertEqual(self.failures, [])

    def test_read_context_and_return_to_the_exact_open_ask(self):
        doc = document()
        first = register(doc, render(doc), workspace="/ledger", operation="ledger", root=self.root)
        latest_doc = {**doc, "title": "Latest payout audit"}
        latest = register(latest_doc, render(latest_doc), workspace="/ledger", operation="ledger", root=self.root)
        old = publish_delivery({"title": "Payout totals", "summary": "Original totals.", "recommended_default": "Pay the totals."},
                               workspace="/ledger", thread_id="thread-a", root=self.root)
        new = publish_delivery({"title": "Revised totals", "summary": "Corrected totals.", "recommended_default": "Pay the totals."},
                               workspace="/ledger", replaces=old, thread_id="other-agent", root=self.root)
        self.asks[0]["context"] = f"Read the audit ({self.origin}/reports/{first})."
        self.asks.append({**self.asks[0], "id": 8, "title": "Unrelated question", "context": None, "session_id": "unrelated"})
        page = self.page
        for width in (390, 1280):
            with self.subTest(width=width):
                page.set_viewport_size({"width": width, "height": 844})
                page.goto(self.origin + "/?mode=all")
                row = page.locator('#asks [data-key="ask-7"]')
                expect(page.locator('#asks [data-key="ask-8"] .related-links')).to_have_count(0)
                expect(row.get_by_role("button").first).to_have_attribute("aria-expanded", "false")
                expect(row.locator(".related-links")).to_have_count(0)            # related reports belong to the opened ask
                row.locator(".ask-toggle").click()
                expect(page.locator('#asks [data-key="ask-8"] .related-links')).to_have_count(0)
                row.get_by_role("link", name="Read report: Latest payout audit").click()
                expect(page).to_have_url(self.origin + "/reports/" + latest)
                page.locator("#operation-asks").get_by_role("link", name="Open ask").click()
                expect(row.locator(".ask-toggle")).to_have_attribute("aria-expanded", "true")
                expect(row.get_by_role("button", name="Approve", exact=True)).to_be_visible()
                row.get_by_role("link", name="Read delivery: Revised totals").click()
                expect(page.locator("h1")).to_have_text("Revised totals")
                expect(page.locator(".version-history summary")).to_have_text("Version 2 of 2")
                page.get_by_role("link", name="Approve the payout").click()
                expect(row.locator(".ask-toggle")).to_have_attribute("aria-expanded", "true")
                self.fits()
                page.goto(self.origin + "/?mode=brief")
                # Brief lists the ask by title alone; opening it shows the related delivery beside the response.
                expect(page.locator(".overview-asks .related-links")).to_have_count(0)
                page.locator(".overview-asks").get_by_role("button", name="Approve the payout", exact=False).click()
                expect(page.locator("#triage-card-host").get_by_role("link", name="Read delivery: Revised totals")).to_be_visible()
        page.goto(self.origin + "/?mode=all")                            # the delivery asks something, so it stays in Open once read
        page.locator(f'[data-key="delivery-{old}"]').get_by_role("link", name="Open ask: Approve the payout").click()
        expect(page.locator('#asks [data-key="ask-7"] .ask-toggle')).to_have_attribute("aria-expanded", "true")
        row = page.locator('#asks [data-key="ask-7"]')
        row.locator(".ask-toggle").click()
        page.locator(f'[data-key="delivery-{old}"]').get_by_role("link", name="Open ask: Approve the payout").click()
        expect(row.locator(".ask-toggle")).to_have_attribute("aria-expanded", "true")
        self.assertIsNone(Deliveries(self.root).record(new)["response"])
        self.assertEqual(self.failures, [])

    def test_missing_report_keeps_the_ask_actionable_and_external_link_available(self):
        self.asks[0]["link"] = "https://example.com/payout"
        self.asks[0]["context"] = "Old report " + self.origin + "/reports/" + "0" * 64
        self.page.goto(self.origin + "/?mode=all#ask-7")
        row = self.page.locator('#asks [data-key="ask-7"]')
        expect(row.locator(".ask-toggle")).to_have_attribute("aria-expanded", "true")
        expect(row.locator(".related-links, .ask-context a")).to_have_count(0)
        expect(row.get_by_role("link", name=self.asks[0]["link"])).to_be_visible()
        expect(row.get_by_role("button", name="Approve", exact=True)).to_be_visible()
        row.locator(".ask-toggle").click()
        self.page.goto(self.origin + "/?mode=all#ask-999")
        expect(self.page.locator("#review-notice")).to_contain_text("This ask is no longer open.")
        expect(row.locator(".ask-toggle")).to_have_attribute("aria-expanded", "false")

    def test_review_titles_keep_their_click_target_when_actions_appear(self):
        title = "Review the deployment readiness report and confirm the rollback plan"
        identifier = publish_delivery({"title": title, "summary": "The rollout passed verification.",
                                       "recommended_default": "Approve the next stage.", "reversibility": "reversible"},
                                      workspace="/project", root=self.root)
        page, deliveries = self.page, Deliveries(self.root)
        for width in (390, 641, 1184, 1440):
            with self.subTest(width=width):
                page.set_viewport_size({"width": width, "height": 844})
                page.goto(self.origin + "/?mode=all")
                row = page.locator("#decisions .row")
                link = row.get_by_role("link", name=title, exact=False)
                actions = row.locator(".row-actions")
                link.hover()
                if width == 390:
                    expect(actions).to_be_hidden()
                else:
                    expect(actions).to_have_css("opacity", "1")
                    title_box = row.locator(".row-title").bounding_box()
                    self.assertGreaterEqual(actions.bounding_box()["y"], title_box["y"] + title_box["height"] - 2)
                    page.mouse.move(1, 1)
                    link.focus()
                    link.press("Tab")
                    expect(actions.get_by_role("button", name="Approve")).to_be_focused()
                link.click()
                expect(page).to_have_url(f"{self.origin}/deliveries/{identifier}")
                self.assertIsNone(deliveries.record(identifier)["response"])
                self.fits()

    def test_delivery_is_read_approved_with_a_note_and_reopened(self):
        identifier = publish_delivery({"title": "CI is green again", "summary": "Every run had failed since October.",
                                       "recommended_default": "Merge pull request 3.",
                                       "decision": {"question": "Merge it?", "options": ["Hold for changes"]}},
                                      workspace="/project", agent="proactive", thread_id="thread-a", body="# CI is green again\n\nDetails.", root=self.root)
        page, deliveries = self.page, Deliveries(self.root)
        page.goto(self.origin + "/?mode=all")
        row = page.locator("#decisions .row")
        expect(row).to_have_attribute("data-state", "unread")
        expect(row).to_contain_text("Merge pull request 3.")
        expect(page.locator("#asks .row")).to_contain_text("Approve the payout")
        expect(page.locator("#review-counts")).to_have_text("2 items need a response (1 blocking)")
        expect(page.locator("#mode-triage-count")).to_have_text("2")
        self.fits()
        row.locator(".row-title").click()
        approve = page.get_by_role("button", name="Approve", exact=True)
        expect(approve).to_be_visible()
        expect(page.locator(".document h2")).to_have_count(0)            # the repeated title heading is not shown twice
        expect(page.locator(".recommendation")).to_be_hidden()            # the recommendation is the first choice, stated once
        expect(page.get_by_role("radio", name="Merge pull request 3.", exact=True)).to_be_checked()
        expect(page.get_by_role("link", name="Open the agent's conversation in Ribbon Field")).to_have_attribute("href", "agentcoord://thread/thread-a")
        expect(page.locator("time").first).to_contain_text(",")
        self.assertTrue(deliveries.record(identifier)["read_at"])
        for removed in ("Send", "Send & Hold", "Mark done", "Later", "Snooze", "Dismiss"):
            expect(page.get_by_role("button", name=removed, exact=True)).to_have_count(0)
        expect(page.get_by_role("radio", name="Custom response", exact=True)).to_have_count(0)
        page.get_by_label("Note or reply for the agent").fill("After Tuesday")     # the note line is always present
        page.get_by_role("radio", name="Hold for changes", exact=True).check()   # an option is chosen, then sent
        approve.click()
        outcome = page.locator(".response-outcome")
        expect(outcome.locator(".response-status")).to_have_text("ApprovedSent to the agent")
        expect(outcome.locator(".response-choice")).to_have_text("Hold for changes")
        expect(outcome).to_contain_text("Your note: After Tuesday")
        response = deliveries.record(identifier)["response"]
        self.assertEqual((response["type"], response["choice"], response["note"]), ("accepted", "Hold for changes", "After Tuesday"))
        self.assertTrue(response["notified_at"])
        self.assertEqual(len(self.messages), 1)                            # an approval reaches the agent at once
        self.assertEqual(self.messages[0][0], "thread-a")
        for words in ('Approved on the Status review page: your delivery "CI is green again".', "Question: Merge it?",
                      "Approved: Hold for changes", "Note: After Tuesday"):
            self.assertIn(words, self.messages[0][1])
        self.fits()
        page.get_by_role("link", name="Review", exact=True).click()
        page.get_by_role("radio", name="All", exact=True).check()
        expect(page.locator("#decisions")).to_be_hidden()                  # responded items leave the Open view
        page.set_viewport_size({"width": 1440, "height": 844})
        page.get_by_role("radio", name="Closed", exact=True).check()
        done = page.locator("#decisions .row")
        expect(done).to_contain_text("Approved")
        done.get_by_role("button", name="Reopen", exact=True).focus()
        done.get_by_role("button", name="Reopen", exact=True).click()
        expect(page.locator("#decisions")).to_be_hidden()
        self.assertIsNone(deliveries.record(identifier)["response"])
        page.get_by_role("radio", name="Open", exact=True).check()
        expect(page.locator("#decisions .row")).to_have_count(1)           # reopened: it waits for a response again
        events = [(event["type"], event["action"]) for event in UsageEvents(self.root).read()]
        self.assertIn(("page_open", None), events)
        self.assertIn(("item_open", None), events)
        self.assertIn(("response", "accept"), events)
        self.assertEqual(self.failures, [])

    def test_ask_is_read_in_full_and_resolved_through_ribbon_field(self):
        page, row = self.page, self.page.locator("#asks .row")
        page.route("**/*:8447/**", lambda route: route.abort())
        page.goto(self.origin + "/?mode=all")
        expect(row.locator(".ask-detail")).to_be_hidden()
        row.locator(".ask-toggle").click()
        expect(row.locator(".ask-text").first).to_contain_text("Second paragraph with https://example.com/console")
        expect(row.locator(".ask-text a")).to_have_attribute("href", "https://example.com/console")
        note = row.locator(".ask-note")
        note.fill("Only after Tuesday")
        self.refuse_resolution = True
        row.get_by_role("button", name="Approve", exact=True).click()
        expect(row.get_by_role("alert")).to_contain_text("not one of the offered choices")
        expect(note).to_have_value("Only after Tuesday")                 # a refused resolution keeps the note
        self.refuse_resolution = False
        row.get_by_role("button", name="Approve", exact=True).click()
        expect(page.locator("#review-notice")).to_contain_text("Approved")
        self.assertEqual(self.resolutions, [(7, {"resolution": "approved", "note": "Only after Tuesday"}, False)])
        wait_until(page, lambda: [(event["item"], event["action"]) for event in UsageEvents(self.root).read()
                                 if event["type"] == "ask_resolution"], lambda events: events == [("7", "approved")])
        wait_until(page, lambda: page.request.get(self.origin + "/api/reading/ask/7").json(),
                   lambda reading: reading["dwell_before_decision_ms"] is not None and reading["view_count"] > 0)
        self.assertFalse((self.root / "asks").exists())
        self.fits()
        self.assertEqual(self.failures, [])

    def test_decision_requires_an_answer_before_send_and_preserves_reply(self):
        page = self.page
        def decision_response(route):
            response = route.fetch()
            data = response.json()
            data["asks"]["asks"][0].update(kind="decision", options=["Proceed", "Wait"],
                                           resolutions=["answered", "dismissed"])
            route.fulfill(response=response, json=data)
        page.route("**/api/review*", decision_response)
        page.goto(self.origin + "/?mode=all")
        row = page.locator("#asks .row")
        row.locator(".ask-toggle").click()
        send = row.get_by_role("button", name="Send", exact=True)
        expect(send).to_be_disabled()
        row.get_by_role("radio", name="Wait", exact=True).check()
        expect(send).to_be_enabled()
        self.assertEqual(self.resolutions, [])  # choosing alone sends nothing
        row.get_by_role("radio", name="Wait", exact=True).click()
        expect(send).to_be_disabled()
        row.locator(".ask-note").fill("Use the audit result.")
        expect(send).to_be_enabled()
        row.locator(".ask-note").fill("   ")
        expect(send).to_be_disabled()
        row.get_by_role("radio", name="Proceed", exact=True).check()
        send.click()
        expect(page.locator("#review-notice")).to_contain_text("Answered")
        self.assertEqual(self.resolutions, [(7, {"resolution": "answered", "option": "Proceed"}, False)])

    def test_ask_titles_remain_complete_across_widths_and_open_states(self):
        title = ("Create a restricted payment key (Checkout Sessions + Charges: Read) and save it to "
                 "/opt/projects/secrets/restricted_payment_key (0600) before the complete verification run.")
        def long_ask(route):
            response = route.fetch()
            data = response.json()
            data["asks"]["asks"][0]["title"] = title
            route.fulfill(response=response, json=data)
        page = self.page
        page.route("**/api/review*", long_ask)
        page.goto(self.origin + "/?mode=all")
        row = page.locator("#asks .row")
        expect(row).to_be_visible()
        for width in (320, 390, 479, 480, 640, 1024, 1440):
            with self.subTest(width=width):
                page.set_viewport_size({"width": width, "height": 844})
                page.evaluate("window.StatusControls.fitTitles()")
                for opened in (False, True):
                    expect(row.locator(".row-title")).to_have_text(title)
                    self.assertTrue(row.locator(".row-title").evaluate("n => n.scrollHeight <= n.clientHeight + 1"))
                    if width < 480:
                        expect(row.locator(".row-aside")).to_be_hidden()
                        expect(row.locator(".row-age")).to_be_visible()
                    self.fits()
                    row.locator(".ask-toggle").click()
        self.assertEqual(self.resolutions, [])
        self.assertEqual(self.replies, [])

    def test_review_and_report_metadata_show_ask_state_without_thread_lifecycle_labels(self):
        self.asks[0].update(blocking=False, thread_closed=True, stale=True)
        self.asks.extend([
            {**self.asks[0], "id": 8, "title": "Check the totals", "thread_closed": False},
            {**self.asks[0], "id": 9, "title": "Release the funds", "blocking": True},
        ])
        doc = document()
        report = register(doc, render(doc), workspace="/project", thread_id="thread-a", root=self.root)
        self.page.route("**/*:8447/**", lambda route: route.abort())
        for path, parent in (("/?mode=all", "#asks"), (f"/reports/{report}", "#operation-asks")):
            with self.subTest(path=path):
                self.page.goto(self.origin + path)
                for identifier, expected in ((7, "Approval"), (8, "Approval"), (9, "Blocking · Approval")):
                    row = self.page.locator(f'{parent} [data-key="ask-{identifier}"]')
                    expect(row.locator(".metadata-tokens")).to_have_text(expected)
                    expect(row.get_by_text("Thread closed", exact=True)).to_have_count(0)
                    expect(row.get_by_text("Agent inactive", exact=True)).to_have_count(0)
                    row.locator(".ask-toggle").click()
                    expect(row.get_by_role("button", name="Reply without resolving")).to_be_enabled()
        self.assertEqual(self.failures, [])

    def test_reply_keeps_the_ask_open_and_marks_it_replied(self):
        page, row = self.page, self.page.locator("#asks .row")
        page.goto(self.origin + "/?mode=all")
        row.locator(".ask-toggle").click()
        expect(row.get_by_role("link", name="Open conversation ↗")).to_have_attribute("href", "agentcoord://thread/thread-a")
        row.get_by_role("button", name="Reply without resolving", exact=True).click()
        expect(row.locator(".ask-note")).to_be_focused()                 # nothing to send yet: the field takes the cursor
        self.assertEqual(self.replies, [])
        row.locator(".ask-note").fill("None of these: wait for the audit.")
        row.get_by_role("button", name="Reply without resolving", exact=True).click()
        expect(page.locator("#review-notice")).to_contain_text("Replied in the conversation")
        self.assertEqual(self.replies, [(7, "thread-a", "None of these: wait for the audit.")])
        self.assertEqual(self.resolutions, [])                           # a reply resolves nothing
        expect(page.locator("#asks .row")).to_have_count(1)              # the ask stays open
        expect(page.locator("#asks .row .ask-replied")).to_contain_text("replied in the conversation")
        self.assertEqual([(event["item"], event["action"]) for event in UsageEvents(self.root).read() if event["type"] == "ask_resolution"],
                         [("7", "replied")])
        self.fits()
        self.assertEqual(self.failures, [])

    def test_operation_is_unread_until_its_latest_version_is_opened(self):
        first = {"title": "HoldCo bridge", "subject": "operator", "summary": "First version.", "generated_at": "2026-11-22T10:00:00Z"}
        second = {**first, "summary": "Second version."}
        register(first, render(first), workspace="/project", agent="operator", thread_id="thread-a", root=self.root)
        latest = register(second, render(second), workspace="/project", agent="operator", thread_id="thread-a", root=self.root)
        page, reports = self.page, StatusReports(self.root)
        page.goto(self.origin + "/?mode=all")
        row = page.locator("#reports .row")
        expect(row).to_have_count(1)
        expect(row).to_have_attribute("data-state", "unread")
        expect(row).to_contain_text("Second version.")
        expect(page.locator("#review-counts")).to_have_text("1 item needs a response (1 blocking) · 1 report to read")
        expect(page.locator("#mode-triage-count")).to_have_text("1")       # a report to read is never counted as waiting
        row.locator(".row-title").click()
        expect(page.locator(".version-history summary")).to_have_text("Version 2 of 2")
        expect(page.locator("#operation-asks")).to_contain_text("Approve the payout")
        self.fits()
        page.locator(".version-history summary").click()
        page.get_by_role("link", name="Version 1", exact=True).click()
        expect(page.locator(".version-notice")).to_contain_text("You are reading version 1 of 2")
        expect(page.locator(".assessment")).to_have_text("First version.")
        expect(page.locator("#item-response")).to_be_hidden()              # responses are given on the latest version
        page.get_by_role("link", name="Review", exact=True).click()
        page.get_by_role("radio", name="All", exact=True).check()
        expect(page.locator("#reports")).to_be_hidden()                    # reading the latest version cleared it; nothing to mark done
        self.assertEqual(reports.operations()["operations"][0]["place"], "closed")
        page.goto(self.origin + "/?mode=all&view=done")
        closed = page.locator("#reports .row")
        expect(closed).to_have_attribute("data-state", "read")
        expect(closed).to_contain_text("Read")
        page.goto(self.origin + "/reports/" + latest)
        panel = page.locator("#item-response")
        for absent in ("Approve", "Done", "Dismiss", "Mark done"):
            expect(panel.get_by_role("button", name=absent, exact=True)).to_have_count(0)
        expect(panel.locator("details[data-menu]")).to_have_count(0)        # a finished report offers nothing to defer or close
        panel.get_by_role("button", name="Save", exact=True).click()
        expect(panel.get_by_role("button", name="Saved", exact=True)).to_have_attribute("aria-pressed", "true")
        page.goto(self.origin + "/?mode=all&view=saved")
        expect(page.locator("#reports .row")).to_contain_text("HoldCo bridge")
        page.goto(self.origin + "/?mode=all")
        expect(page.locator("#reports")).to_be_hidden()                    # saving moves nothing back into Open
        self.assertEqual(self.failures, [])

    def test_quiet_operations_remain_reachable_and_search_opens_the_disclosure(self):
        for state in ("blocked", "at_risk", "on_track", "paused", "done"):
            report = {"title": "Operation " + state, "subject": "Operator", "summary": "Full context.",
                      "generated_at": "2026-11-22T10:00:00Z", "state": {"level": state}}
            register(report, render(report), workspace="/project", agent=state, root=self.root)
        page = self.page
        page.goto(self.origin + "/?mode=all")
        expect(page.locator("#ongoing .row")).to_have_count(4)             # work still running, whatever its state
        expect(page.locator("#reports .row")).to_contain_text("Operation done")      # finished work is a report to read
        group = page.locator(".operation-disclosure")
        expect(group.locator(":scope > summary")).to_have_text("On track and paused · 2")
        expect(group).not_to_have_attribute("open", "")
        expect(page.get_by_role("link", name="Unread: Operation blocked · Blocked · Full context.", exact=True)).to_be_visible()
        paused = page.locator('[data-operation-state="paused"]')
        expect(paused).to_be_hidden()
        page.get_by_role("searchbox").fill("Operation paused")
        expect(paused).to_be_visible()
        page.get_by_role("searchbox").fill("")
        expect(paused).to_be_hidden()
        page.locator(".operation-disclosure > summary").click()
        expect(paused).to_be_visible()
        paused.locator(".row-title").click()
        expect(page.locator("h1")).to_have_text("Operation paused")
        self.assertEqual(self.failures, [])

    def test_report_answers_detect_a_competing_edit_and_keep_unsaved_input(self):
        report = document()
        identifier = register(report, render(report), workspace="/project", agent="release-owner", root=self.root)
        page = self.page
        page.goto(self.origin + "/reports/" + identifier)
        owner = page.locator('input[name="owner"]')
        expect(owner).to_be_visible()
        expect(page.locator('.response-editor [role="status"]')).not_to_contain_text("Loading")
        page.get_by_role("button", name="Save responses", exact=True).click()
        expect(page.locator('.response-editor [role="alert"]')).to_contain_text("required")
        proceed = page.get_by_role("combobox", name="Proceed?")
        expect(proceed).to_be_focused()
        proceed.press("End")
        proceed.press("Enter")
        owner.fill("Release manager")
        page.get_by_role("button", name="Save responses", exact=True).click()
        expect(page.locator('.response-editor [role="status"]')).to_contain_text("The agent can read")
        owner.fill("Unsaved draft")
        StatusReports(self.root).save_responses(identifier, {"proceed": True, "owner": "Other page"}, 1)   # a second editor
        page.get_by_role("button", name="Save responses", exact=True).click()
        expect(page.locator('.response-editor [role="alert"]')).to_contain_text("another page")
        expect(owner).to_have_value("Unsaved draft")
        page.get_by_role("button", name="Discard edits and reload", exact=True).click()
        expect(owner).to_have_value("Other page")
        self.fits()
        self.assertEqual(self.failures, [])


    def interactive_document(self, other):
        """An agent-built document that uses the bridge and also tries what the sandbox must refuse."""
        return f"""<!doctype html><html><head><meta charset="utf-8"><title>Plan</title>
<script src="{self.origin}/document_bridge.js"></script></head><body>
<div id="content" style="height: 900px">Plan</div>
<p id="state">waiting</p><p id="attempts">running</p>
<button id="save">Save</button><button id="propose">Propose</button><button id="invent">Invent</button><button id="grow">Grow</button>
<a id="other" href="/deliveries/{other}">Other delivery</a><a id="scripted" href="javascript:void(document.title = 'ran')">Scripted</a>
<script>
const show = (id, text) => {{ document.getElementById(id).textContent = text; }};
const identifier = location.pathname.split("/")[2], service = "{self.origin}";
StatusDocument.loadState().then(({{state}}) => show("state", "loaded " + JSON.stringify(state)), error => show("state", "unavailable"));
document.getElementById("save").onclick = () => StatusDocument.saveState({{picked: "B"}}).then(() => show("state", "saved"), () => show("state", "refused"));
document.getElementById("propose").onclick = () => StatusDocument.propose({{action: "accept", choice: "Hold for changes", note: "From the plan"}});
document.getElementById("invent").onclick = () => {{
  parent.postMessage({{type: "status:propose", action: "accept", choice: "Invented option"}}, "*");
  parent.postMessage({{type: "status:record", action: "accept"}}, "*");
  parent.postMessage("status:propose", "*");
  show("state", "invented");
}};
document.getElementById("grow").onclick = () => {{ document.getElementById("content").style.height = "30000px"; }};
(async () => {{
  const results = [], attempt = async (name, action) => {{ try {{ results.push(name + ":" + await action()); }} catch {{ results.push(name + ":blocked"); }} }};
  const response = JSON.stringify({{id: identifier, action: "accept", choice: "recommended_default"}});
  await attempt("config", async () => (await (await fetch(service + "/api/config")).json()).token ? "read" : "empty");
  await attempt("respond", async () => (await fetch(service + "/api/delivery-response", {{method: "POST", headers: {{"Content-Type": "application/json"}}, body: response}})).status);
  await attempt("simple", async () => (await fetch(service + "/api/delivery-response", {{method: "POST", mode: "no-cors", body: response}})).type);
  await attempt("state", async () => (await fetch(service + "/api/document-state", {{method: "POST", mode: "no-cors", body: JSON.stringify({{kind: "delivery", id: identifier, state: 1}})}})).type);
  await attempt("page", async () => parent.document.title);
  await attempt("cookie", async () => document.cookie);
  await attempt("storage", async () => localStorage.length);
  await attempt("top", async () => {{ if (top === window) return "self"; top.location.href = service + "/"; return "navigated"; }});
  show("attempts", results.join(" "));
}})();
</script></body></html>"""

    def test_interactive_document_is_sandboxed_and_reaches_the_page_only_through_the_bridge(self):
        other = publish_delivery({"title": "Other delivery", "summary": "Linked from the plan."}, workspace="/project", root=self.root)
        identifier = publish_delivery({"title": "Thanksgiving plan", "summary": "Pick a menu.", "recommended_default": "Book the turkey.",
                                       "decision": {"question": "Which?", "options": ["Hold for changes"]}},
                                      workspace="/project", agent="proactive", interactive_document=self.interactive_document(other), root=self.root)
        page, deliveries, states = self.page, Deliveries(self.root), DocumentStates(self.root)
        refused = "config:blocked respond:blocked simple:blocked state:blocked page:blocked cookie:blocked storage:blocked top:blocked"
        page.goto(f"{self.origin}/deliveries/{identifier}")
        host = page.locator("#embedded-document")
        expect(host).to_have_attribute("sandbox", "allow-scripts allow-forms allow-modals allow-popups allow-downloads")
        expect(host).to_have_attribute("allow", "clipboard-write")
        document = page.frame_locator("#embedded-document")
        expect(document.locator("#state")).to_have_text("loaded null")              # nothing saved yet, answered by the page
        expect(document.locator("#attempts")).to_have_text(refused)
        self.assertEqual(page.url, f"{self.origin}/deliveries/{identifier}")         # the document could not navigate the page
        page.wait_for_function("document.getElementById('embedded-document').offsetHeight >= 900")      # sized to its content
        before = page.evaluate("document.getElementById('embedded-document').offsetHeight")
        page.evaluate("window.postMessage({type: 'status:resize', height: 5000}, '*')")                 # not from the item's frame: ignored
        page.evaluate("window.postMessage({type: 'status:propose', action: 'accept'}, '*')")
        document.locator("#grow").click()
        expect(host).to_have_css("height", "20000px")                               # clamped
        self.assertGreaterEqual(before, 900)
        self.assertLess(before, 5000)
        self.fits()
        document.locator("#save").click()
        expect(document.locator("#state")).to_have_text("saved")
        self.assertEqual(states.read(identifier)["state"], {"picked": "B"})
        self.assertEqual(states.read(identifier)["version"], identifier)
        document.locator("#invent").click()                                          # an option the delivery does not offer, an unknown type, a bare string
        expect(document.locator("#state")).to_have_text("invented")
        page.wait_for_timeout(300)
        expect(page.locator(".response-proposal")).to_have_count(0)
        page.wait_for_timeout(1000)                                                  # proposals are accepted at most once a second
        document.locator("#propose").click()
        proposal = page.locator(".response-proposal")
        expect(proposal).to_contain_text("The document proposes: approve “Hold for changes”.")
        expect(proposal).to_contain_text("With the note: From the plan")
        expect(proposal.get_by_role("button", name="Confirm", exact=True)).to_be_enabled()
        record = deliveries.record(identifier)
        self.assertIsNone(record["response"])                                        # the proposal alone recorded nothing
        self.assertEqual([event["action"] for event in record["history"]], ["read"])
        proposal.get_by_role("button", name="Ignore", exact=True).click()
        expect(page.locator(".response-proposal")).to_have_count(0)
        self.assertIsNone(deliveries.record(identifier)["response"])
        page.wait_for_timeout(1000)
        document.locator("#propose").click()
        page.locator(".response-proposal").get_by_role("button", name="Confirm", exact=True).click()
        expect(page.locator(".response-outcome")).to_contain_text("Approved")
        expect(page.locator(".response-outcome .response-choice")).to_have_text("Hold for changes")
        response = deliveries.record(identifier)["response"]
        self.assertEqual((response["type"], response["choice"], response["note"], response["version"]),
                         ("accepted", "Hold for changes", "From the plan", identifier))
        page.reload()
        document = page.frame_locator("#embedded-document")
        expect(document.locator("#state")).to_have_text('loaded {"picked":"B"}')    # saved state returns through the page
        document.locator("#scripted").click()                                        # a javascript: address is never handed to the page
        page.wait_for_timeout(200)
        self.assertEqual(page.title(), "Thanksgiving plan")
        document.locator("#other").click()                                           # a page of the review page opens in this tab
        expect(page.locator("h1")).to_have_text("Other delivery")
        self.assertEqual(page.url, f"{self.origin}/deliveries/{other}")
        self.assertEqual(len(page.context.pages), 1)
        page.goto(f"{self.origin}/deliveries/{identifier}/interactive")              # opened directly, it still has no origin
        expect(page.locator("#attempts")).to_contain_text("config:blocked respond:blocked simple:blocked state:blocked")
        expect(page.locator("#attempts")).to_contain_text("cookie:blocked storage:blocked")
        expect(page.locator("#state")).to_have_text("unavailable")
        record = deliveries.record(identifier)
        self.assertEqual([event["action"] for event in record["history"]], ["read", "accept"])
        self.assertEqual(states.read(identifier)["revision"], 1)
        events = [(event["type"], event["action"]) for event in UsageEvents(self.root).read()]
        self.assertIn(("item_open", "interactive_document"), events)
        self.assertEqual(self.failures, [])

    def test_a_document_that_loads_before_the_page_listens_is_still_sized_and_answered(self):
        other = publish_delivery({"title": "Other delivery", "summary": "Linked from the plan."}, workspace="/project", root=self.root)
        identifier = publish_delivery({"title": "Thanksgiving plan", "summary": "Pick a menu."}, workspace="/project",
                                      interactive_document=self.interactive_document(other), root=self.root)
        page = self.page
        def delayed(route):
            page.wait_for_timeout(1500)                                              # the document finishes loading first
            route.continue_()
        page.route("**/embedded_host.js", delayed)
        page.goto(f"{self.origin}/deliveries/{identifier}")
        document = page.frame_locator("#embedded-document")
        expect(document.locator("#state")).to_have_text("loaded null")
        page.wait_for_function("document.getElementById('embedded-document').offsetHeight >= 900")
        self.assertEqual(self.failures, [])

    def test_a_newer_version_returns_the_row_only_when_it_asks_something_new(self):
        first = publish_delivery({"title": "Thanksgiving plan", "summary": "First plan.", "recommended_default": "Book the turkey."},
                                 workspace="/project", agent="proactive", key="thanksgiving-plan", root=self.root)
        page, deliveries = self.page, Deliveries(self.root)
        page.goto(f"{self.origin}/deliveries/{first}")
        page.get_by_role("button", name="Approve", exact=True).click()
        expect(page.locator(".response-outcome")).to_contain_text("Approved")
        expect(page.locator(".response-outcome .response-status")).not_to_contain_text("Sent to the agent")     # no conversation is linked
        expect(page.locator(".version-history")).to_have_count(0)                    # a single version has no version menu
        # The same question and recommendation with new evidence: his approval stands and the row stays closed.
        second = publish_delivery({"title": "Thanksgiving plan", "summary": "Second plan.", "recommended_default": "Book the turkey."},
                                  workspace="/project", agent="proactive", key="thanksgiving-plan", root=self.root)
        page.goto(self.origin + "/?mode=all")
        expect(page.locator("#decisions")).to_be_hidden()
        self.assertEqual(deliveries.record(second)["place"], "closed")
        page.goto(self.origin + "/?mode=all&view=done")
        row = page.locator("#decisions .row")
        expect(row).to_have_count(1)                                                 # one row for the delivery
        expect(row).to_contain_text("Approved on version 1")
        expect(row).to_contain_text("Book the turkey.")
        self.fits()
        row.locator(".row-title").click()
        expect(page.locator(".version-history summary")).to_have_text("Version 2 of 2")
        expect(page.locator(".response-version")).to_have_text("You responded to version 1; this is version 2.")
        expect(page.get_by_role("button", name="Reopen", exact=True)).to_be_visible()
        expect(page.locator(".recommendation")).to_contain_text("Book the turkey.")
        self.fits()
        page.locator(".version-history summary").click()
        page.get_by_role("link", name="Version 1", exact=True).click()
        expect(page.locator(".version-notice")).to_contain_text("You are reading version 1 of 2")
        expect(page.get_by_role("button", name="Reopen", exact=True)).to_have_count(0)      # responses are given on the latest version
        expect(page.locator("#delivery-response")).to_contain_text("Responses are given on the latest version.")
        # A different recommendation is a new ask: the row returns, unread, with nothing answered.
        third = publish_delivery({"title": "Thanksgiving plan", "summary": "Third plan.", "recommended_default": "Book the ham."},
                                 workspace="/project", agent="proactive", key="thanksgiving-plan", root=self.root)
        self.assertEqual((deliveries.record(third)["place"], deliveries.record(third)["response"]), ("needs_response", None))
        page.goto(self.origin + "/?mode=all")
        row = page.locator("#decisions .row")
        expect(row).to_have_count(1)                                                 # the same row, back in Open
        expect(row).to_have_attribute("data-state", "unread")
        expect(row).to_contain_text("Book the ham.")
        expect(row).not_to_contain_text("Approved")
        row.locator(".row-title").click()
        expect(page.locator(".version-history summary")).to_have_text("Version 3 of 3")
        expect(page.locator(".response-version")).to_be_hidden()
        expect(page.get_by_role("radio", name="Book the ham.", exact=True)).to_be_checked()
        page.get_by_role("button", name="Approve", exact=True).click()
        expect(page.locator(".response-outcome")).to_contain_text("Approved")
        expect(page.locator(".response-version")).to_be_hidden()
        record = deliveries.record(third)
        self.assertEqual((record["response"]["version"], record["unread"]), (third, False))
        page.get_by_role("link", name="Review", exact=True).click()
        page.get_by_role("radio", name="All", exact=True).check()
        expect(page.locator("#decisions")).to_be_hidden()                            # answered and read: it leaves Open
        self.assertEqual(self.failures, [])

    def test_a_report_document_saves_state_for_its_operation_and_cannot_propose_a_response(self):
        content = f"""<!doctype html><html><head><meta charset="utf-8"><title>Explorer</title>
<script src="{self.origin}/document_bridge.js"></script></head><body><div style="height: 600px">Explorer</div><p id="state">waiting</p>
<button id="save">Save</button><button id="propose">Propose</button>
<script>
const show = text => {{ document.getElementById("state").textContent = text; }};
StatusDocument.loadState().then(({{state}}) => show("loaded " + JSON.stringify(state)), () => show("unavailable"));
document.getElementById("save").onclick = () => StatusDocument.saveState({{row: 3}}).then(() => show("saved"), () => show("refused"));
document.getElementById("propose").onclick = () => {{ StatusDocument.propose({{action: "dismiss"}}); show("proposed"); }};
</script></body></html>"""
        def build(summary):
            report = {"title": "Bridge explorer", "subject": "operator", "generated_at": "2026-11-22T10:00:00Z", "summary": summary}
            return register(report, render(report), root=self.root, workspace="/project", agent="operator", interactive_document=content)
        first = build("First version")
        page, reports, states = self.page, StatusReports(self.root), DocumentStates(self.root)
        operation = reports.operations()["operations"][0]["id"]
        page.goto(f"{self.origin}/reports/{first}")
        expect(page.locator("#embedded-document")).to_have_attribute("sandbox", "allow-scripts allow-forms allow-modals allow-popups allow-downloads")
        document = page.frame_locator("#embedded-document")
        expect(document.locator("#state")).to_have_text("loaded null")
        page.wait_for_function("document.getElementById('embedded-document').offsetHeight >= 600")
        self.fits()
        document.locator("#save").click()
        expect(document.locator("#state")).to_have_text("saved")
        saved = states.read(operation)
        self.assertEqual((saved["state"], saved["version"]), ({"row": 3}, first))    # kept for the operation, naming the version that saved
        document.locator("#propose").click()                                          # a report has no delivery response to propose
        expect(document.locator("#state")).to_have_text("proposed")
        page.wait_for_timeout(300)
        expect(page.locator(".response-proposal")).to_have_count(0)
        build("Second version")
        page.goto(f"{self.origin}/reports/{first}")                                   # now an earlier version
        document = page.frame_locator("#embedded-document")
        expect(document.locator("#state")).to_have_text('loaded {"row":3}')         # it still reads the operation's state
        document.locator("#save").click()
        expect(document.locator("#state")).to_have_text("refused")                   # and never overwrites it
        self.assertEqual(states.read(operation)["revision"], 1)
        self.assertEqual(self.failures, [])

    def test_a_report_with_an_interactive_document_folds_its_written_report(self):
        content = "<!doctype html><title>Explorer</title><div style=\"height: 640px\">Explorer</div>"      # loads no bridge of its own
        report = {"title": "Bridge explorer", "subject": "operator", "generated_at": "2026-11-22T10:00:00Z", "summary": "Explore the bridge loads.",
                  "sections": [{"title": "Method", "text": "Loads were sampled hourly."}]}
        plain = register({**report, "title": "Bridge notes"}, render({**report, "title": "Bridge notes"}), root=self.root, workspace="/project", agent="analyst")
        identifier = register(report, render(report), root=self.root, workspace="/project", agent="operator", interactive_document=content)
        page = self.page
        page.goto(f"{self.origin}/reports/{identifier}")
        expect(page.locator("#embedded-document")).to_have_attribute("sandbox", "allow-scripts allow-forms allow-modals allow-popups allow-downloads")
        # The service adds the bridge to a document that omits it, so the frame is as tall as the content and never a small window.
        page.wait_for_function("document.getElementById('embedded-document').offsetHeight >= 640")
        written = page.locator("details.written-report")
        expect(written).to_have_count(1)
        expect(written).not_to_have_attribute("open", "")                  # the page shows the summary, the response and the document
        expect(written.locator("summary")).to_have_text("Written report")
        expect(page.get_by_text("Loads were sampled hourly.")).to_be_hidden()
        self.assertTrue(page.evaluate("""() => {
            const frame = document.getElementById('embedded-document'), written = document.querySelector('details.written-report');
            return Boolean(frame.compareDocumentPosition(written) & Node.DOCUMENT_POSITION_FOLLOWING);
        }"""))                                                              # the written report follows the document
        written.locator("summary").click()
        expect(page.get_by_text("Loads were sampled hourly.")).to_be_visible()
        self.fits()
        page.goto(f"{self.origin}/reports/{plain}")                         # without a document the report reads as before
        expect(page.locator("details.written-report")).to_have_count(0)
        expect(page.get_by_text("Loads were sampled hourly.")).to_be_visible()
        self.assertEqual(self.failures, [])

    def test_triage_supports_a_written_reply_and_text_selection_annotations(self):
        identifier = publish_delivery({
            "title": "Proactive prompt calibration",
            "summary": "Week-one telemetry shows 3-item daily cap cuts noise in half.",
            "spine": {
                "what": "Calibrated proactive prompt from 92 days of local session telemetry.",
                "why": "Cuts low-signal nudges while preserving infra fixes.",
                "call": "Apply the v1.9 focus and 3-item cap.",
            },
            "recommended_default": "Apply the v1.9 focus and 3-item cap.",
            "decision": {"question": "How should the prompt change?", "options": ["Leave unchanged"]},
            "reversibility": "reversible",
            "confidence": "high",
        }, workspace="/project", agent="proactive", thread_id="thread-proactive", root=self.root)
        page, deliveries = self.page, Deliveries(self.root)
        page.set_viewport_size({"width": 1440, "height": 900})
        page.goto(self.origin + "/")
        # Select the delivery in the Triage rail (ask #7 is item 1, delivery is item 2)
        page.locator(".triage-rail-btn", has_text="Proactive prompt calibration").click()
        card = page.locator("#triage-card-host .triage-card")
        expect(card).to_have_attribute("data-asks", "true")
        expect(card.get_by_role("button", name="Do it")).to_have_count(0)
        expect(card.get_by_role("button", name="Approve", exact=True)).to_be_visible()
        expect(card.locator(".response-caption")).to_have_text("Approve and Reply go to proactive now. Not now and Close notify no one.")
        expect(card.locator('.spine-row[data-part="call"]')).to_have_count(0)      # the recommended choice states the call once

        # Highlight text inside the Triage card and send a selection annotation question
        page.evaluate("""() => {
            const dd = document.querySelector('#triage-card-host .spine-row[data-part="why"] dd');
            const range = document.createRange();
            range.selectNodeContents(dd);
            const sel = window.getSelection();
            sel.removeAllRanges();
            sel.addRange(range);
            document.dispatchEvent(new Event('selectionchange'));
        }""")
        panel = page.locator(".selection-panel")
        expect(panel).to_be_visible()
        expect(panel.get_by_role("button", name="Explain", exact=True)).to_be_visible()
        panel.get_by_role("button", name="Question…", exact=True).click()
        panel.locator("textarea").fill("Which nudges had zero engagement?")
        panel.get_by_role("button", name="Send", exact=True).click()
        expect(panel).to_contain_text("Sent your question")
        self.assertEqual(len(self.messages), 1)
        self.assertEqual(self.messages[0][0], "thread-proactive")
        self.assertIn('under "Why"', self.messages[0][1])
        self.assertIn("Which nudges had zero engagement?", self.messages[0][1])

        # A written reply needs no special choice: with no words Reply moves to the field, then sends them and holds the item.
        expect(card.get_by_role("radio", name="Custom response", exact=True)).to_have_count(0)
        for removed in ("Send", "Send & Hold"):
            expect(card.get_by_role("button", name=removed, exact=True)).to_have_count(0)
        reply = card.get_by_role("button", name="Reply", exact=True)
        reply.click()
        expect(card.locator(".response-note")).to_be_focused()
        self.assertIsNone(deliveries.record(identifier)["response"])
        card.locator(".response-note").fill("Cap at 2 items per day and skip the fallback branch")
        reply.click()

        expect(page.locator("#review-notice")).to_contain_text("Reply sent to proactive")
        expect(page.locator("#review-undo")).to_be_hidden()                # a sent reply cannot be taken back from here
        record = deliveries.record(identifier)
        self.assertEqual((record["response"]["type"], record["place"]), ("waiting", "with_agent"))
        self.assertEqual(record["response"]["note"], "Cap at 2 items per day and skip the fallback branch")
        self.assertTrue(record["response"]["notified_at"])
        self.assertEqual(len(self.messages), 2)
        self.assertEqual(self.messages[1][0], "thread-proactive")
        self.assertIn('Reply from the Status review page on your delivery "Proactive prompt calibration":', self.messages[1][1])
        self.assertIn("Cap at 2 items per day and skip the fallback branch", self.messages[1][1])
        self.assertIn("The item now waits for you.", self.messages[1][1])
        expect(page.locator("#review-counts")).to_contain_text("1 with an agent")
        page.goto(self.origin + "/?mode=all&view=waiting")
        expect(page.locator("#decisions .row")).to_contain_text("With the agent")
        self.fits()
        self.assertEqual(self.failures, [])


HOST = "machine.example.ts.net"
SHARED = "https://" + HOST


@unittest.skipUnless(sync_playwright, "Install Playwright and Chromium to run the browser regression")
class SharedHostBrowserTests(unittest.TestCase):
    """The tailnet host, where this page shares its origin with Ribbon Field (at /) and other applications.

    A stand-in for the Tailscale relay answers that host over HTTPS: /status goes to the Status service without
    its prefix, /api/browser/config is Ribbon Field's token for a paired browser, and /thanksgiving/ is an
    application another agent built. The browser reaches it by name, so origins, cookies and cross-origin rules
    are the browser's own; nothing is intercepted.
    """
    APPLICATION = f"""<!doctype html><html><head><meta charset="utf-8"><title>Thanksgiving</title>
<script src="/status/document_bridge.js"></script></head><body><div style="height: 700px">Menu</div><p id="attempts">running</p>
<a id="inside" href="/thanksgiving/menu.html">Menu page</a><a id="report" href="/status/deliveries/OTHER">Other delivery</a>
<a id="ribbon" href="/api/browser/asks/7?resolution=approved">Ribbon Field address</a>
<p id="kept">waiting</p><button id="keep">Keep</button><p id="copied">not copied</p><button id="copy">Copy</button>
<script>
const note = (id, text) => {{ document.getElementById(id).textContent = text; }};
StatusDocument.loadState().then(({{state}}) => note("kept", "kept " + JSON.stringify(state)), () => note("kept", "no state here"));
document.getElementById("keep").onclick = () => StatusDocument.saveState({{seats: 4}}).then(() => note("kept", "saved"), () => note("kept", "refused"));
document.getElementById("copy").onclick = () => navigator.clipboard.writeText("Table one").then(() => note("copied", "copied"), error => note("copied", "refused " + error.name + ": " + error.message));
(async () => {{
  const results = [], attempt = async (name, action) => {{ try {{ results.push(name + ":" + await action()); }} catch {{ results.push(name + ":blocked"); }} }};
  await attempt("ribbon-field", async () => (await (await fetch("/api/browser/config", {{credentials: "include"}})).json()).token);
  await attempt("status", async () => (await (await fetch("/status/api/config", {{credentials: "include"}})).json()).token);
  await attempt("cookie", async () => document.cookie);
  await attempt("page", async () => parent.document.title);
  document.getElementById("attempts").textContent = location.pathname + " " + results.join(" ");
}})();
</script></body></html>"""

    @staticmethod
    def refuse_resolution(ask_id, body, *, snooze=False):
        raise StatusError("Tests do not resolve asks in Ribbon Field.")

    def relay_handler(self):
        test = self

        class Relay(BaseHTTPRequestHandler):
            def log_message(self, *arguments):
                pass

            def answer(self, status, content_type, body, headers=()):
                self.send_response(status)
                for name, value in (("Content-Type", content_type), ("Content-Length", str(len(body))), *headers):
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                address = urlsplit(self.path)
                if address.path == "/status" or address.path.startswith("/status/"):
                    length = int(self.headers.get("Content-Length", "0"))
                    connection = http.client.HTTPConnection("127.0.0.1", test.server.server_port, timeout=5)
                    try:
                        headers = {name: self.headers[name] for name in ("Content-Type", "Origin", "X-Status-Token") if self.headers.get(name)}
                        connection.request(self.command, (address.path[len("/status"):] or "/") + ("?" + address.query if address.query else ""),
                                           body=self.rfile.read(length) if length else None, headers={**headers, "Host": HOST})
                        response = connection.getresponse()
                        body = response.read()
                        self.send_response(response.status)
                        for name, value in response.getheaders():
                            if name.lower() not in {"server", "date", "connection", "transfer-encoding"}:
                                self.send_header(name, value)
                        self.end_headers()
                        self.wfile.write(body)
                    finally:
                        connection.close()
                elif address.path == "/api/browser/config":             # Ribbon Field: no cross-origin access, as on the real host
                    test.ribbon_field_reads.append((self.headers.get("Origin"), "ribbon_field_session=paired" in self.headers.get("Cookie", "")))
                    self.answer(200, "application/json", json.dumps({"token": "ribbon-field-token", "askKinds": {}}).encode())
                elif address.path.startswith("/thanksgiving/"):
                    self.answer(200, "text/html; charset=utf-8", test.APPLICATION.replace("OTHER", test.other).encode())
                else:
                    test.unexpected.append(self.path)
                    self.answer(404, "text/plain", b"Not found")

            do_POST = do_GET

            def handle(self):
                try:
                    super().handle()
                except OSError:
                    pass                                                # the browser abandoned a request while leaving a page

        return Relay

    @classmethod
    def setUpClass(cls):
        openssl = shutil.which("openssl")
        if not openssl:
            raise unittest.SkipTest("openssl is required to give the stand-in tailnet host a certificate")
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.certificate, cls.key = Path(directory.name) / "certificate.pem", Path(directory.name) / "key.pem"
        subprocess.run([openssl, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "2",
                        "-keyout", str(cls.key), "-out", str(cls.certificate), "-subj", "/CN=" + HOST,
                        "-addext", "subjectAltName=DNS:" + HOST], check=True, capture_output=True, timeout=30)

    def serve(self, server):
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root, self.ribbon_field_reads, self.unexpected, self.failures = Path(temporary.name), [], [], []
        self.asks = []
        self.server = self.serve(make_server(self.root, 0, public_url=SHARED + "/status", ask_resolver=self.refuse_resolution, ask_replier=lambda ask, text: self.refuse_resolution(ask["id"], text),
                                             ask_reader=AskReader(lambda: {"available": True, "reason": None, "asks": self.asks})))
        relay = ThreadingHTTPServer(("127.0.0.1", 0), self.relay_handler())
        encryption = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        encryption.load_cert_chain(self.certificate, self.key)
        relay.socket = encryption.wrap_socket(relay.socket, server_side=True)
        self.serve(relay)
        driver = sync_playwright().start()
        self.addCleanup(driver.stop)
        browser = driver.chromium.launch(args=[f"--host-resolver-rules=MAP {HOST}:443 127.0.0.1:{relay.server_port}"])
        self.addCleanup(browser.close)
        context = browser.new_context(viewport={"width": 390, "height": 844}, ignore_https_errors=True)
        context.grant_permissions(["clipboard-write"])            # a headless browser refuses what a person's browser allows on a click
        context.add_cookies([{"name": "ribbon_field_session", "value": "paired", "domain": HOST, "path": "/",
                              "httpOnly": True, "secure": True, "sameSite": "Strict"}])
        self.page = context.new_page()
        self.page.on("pageerror", lambda error: self.failures.append(str(error)))
        self.other = publish_delivery({"title": "Other delivery", "summary": "Linked from the application."}, workspace="/project", root=self.root)

    def paired_queue(self, session, *, paused=(), ask=None):
        queue = ConversationQueue(session, paused=paused, ask=ask)

        def respond(route):
            request = route.request
            address = urlsplit(request.url)
            path = address.path + ("?" + address.query if address.query else "")
            status, result = queue.respond(request.method, path, request.headers, request.post_data_json)
            route.fulfill(status=status, content_type="application/json", body=json.dumps(result) if result is not None else "")

        self.page.route(SHARED + "/api/browser/**", respond)
        return queue

    def test_selected_passage_reply_and_approval_reopen_the_publisher(self):
        session = "publisher"
        queue = self.paired_queue(session)
        doc = document()
        del doc["response_fields"]
        doc["decisions"] = [{"question": "Release the audit?", "recommendation": "Release", "why": "Review complete."}]
        report = register(doc, render(doc), workspace="/project", thread_id=session, root=self.root)
        delivery = publish_delivery({"title": "Audit", "summary": "The discrepancy was resolved."},
                                    workspace="/project", thread_id=session, root=self.root)
        page = self.page
        page.goto(f"{SHARED}/status/deliveries/{delivery}")
        page.locator("article.sheet h1").evaluate("""element => {
            const range = document.createRange();
            range.selectNodeContents(element);
            getSelection().removeAllRanges();
            getSelection().addRange(range);
        }""")
        panel = page.locator(".selection-panel")
        panel.get_by_role("button", name="Explain", exact=True).click()
        expect(panel).to_contain_text("Asked the agent to explain")
        self.assertIn("Explain this", queue.messages[0]["message"])
        self.assertIn("> Audit", queue.messages[0]["message"])

        # A reply on a delivery that asks nothing, and an approval with a note on a report's decision.
        for path, action, outcome, words in [(f"deliveries/{delivery}", "Reply", "With the agent", "Reply from the Status review page"),
                                             (f"reports/{report}", "Approve", "Approved", "Approved: Release")]:
            with self.subTest(action=action):
                queue.attention, queue.quiet = "archived", True
                queue.rows = [{"state": "paused", "error": ConversationQueue.closure}]
                page.goto(f"{SHARED}/status/{path}")
                page.locator(".response-note").fill("Check the audit.")
                page.get_by_role("button", name=action, exact=True).click()
                status = page.locator(".response-outcome .response-status")
                expect(status).to_contain_text(outcome)
                expect(status).to_contain_text("Sent to the agent")       # recorded once this browser's own pairing delivered it
                self.assertIn(words, queue.messages[-1]["message"])
                self.assertIn("Check the audit.", queue.messages[-1]["message"])
                self.assertTrue(queue.messages[-1]["requestId"].startswith("review-page-response-"))
                self.assertEqual((queue.attention, queue.quiet), ("now", False))
                self.assertEqual(queue.rows, [{"state": "queued", "error": None}])
        self.assertEqual(queue.operations, ["reopen", "inspect", "enqueue"] + ["reopen", "inspect", "resume", "enqueue"] * 2)
        self.assertTrue(Deliveries(self.root).record(delivery)["response"]["notified_at"])
        self.assertTrue(StatusReports(self.root).operations()["operations"][0]["triage"]["notified_at"])
        self.assertEqual(self.failures, [])

    def test_ask_reply_resumes_closure_and_retries_the_same_submission(self):
        session = "asking thread/7"
        queue = self.paired_queue(session, paused=[ConversationQueue.closure], ask={"id": 7})
        queue.reject_first_submission = True
        self.asks.append({"id": 7, "session_id": session, "title": "Which format?", "kind": "decision",
                          "thread_closed": True, "stale": True,
                          "resolutions": ["answered"], "options": [], "created_at": "2026-11-22T09:00:00Z"})
        page = self.page
        page.goto(SHARED + "/status/?mode=all")
        row = page.locator("#asks .row")
        row.locator(".ask-toggle").click()
        row.locator(".ask-note").fill("Use plain text.")
        row.get_by_role("button", name="Reply without resolving").click()
        expect(page.locator("#review-notice")).to_contain_text("Replied in the conversation")
        expect(row.locator(".ask-replied")).to_be_visible()
        self.assertEqual(queue.operations, ["reopen", "inspect", "resume", "enqueue"])
        self.assertEqual(queue.attempts, queue.messages * 2)
        self.assertTrue(queue.messages[0]["requestId"].startswith("review-page-reply-"))
        self.assertIn("Use plain text.", queue.messages[0]["message"])
        self.assertFalse(queue.quiet)
        self.assertEqual(self.failures, [])

    def test_ask_approval_reopens_and_resumes_a_conversation_closed_after_page_load(self):
        session = "approving thread/7"
        ask = {"id": 7, "session_id": session, "title": "Release the audit?", "kind": "approval",
               "thread_closed": False, "resolutions": ["approved"], "created_at": "2026-11-22T09:00:00Z"}
        queue = self.paired_queue(session, ask=ask)
        queue.attention, queue.quiet = "now", False
        self.asks.append(ask)
        self.page.goto(SHARED + "/status/?mode=all")
        row = self.page.locator("#asks .row")
        row.locator(".ask-toggle").click()
        row.locator(".ask-note").fill("Proceed with the release.")
        queue.attention, queue.quiet = "archived", True
        queue.rows = [{"state": "paused", "error": ConversationQueue.closure}]
        row.get_by_role("button", name="Approve", exact=True).click()
        expect(self.page.locator("#review-notice")).to_contain_text("Approved")
        self.assertEqual((queue.attention, queue.quiet), ("now", False))
        self.assertEqual(queue.operations, ["reopen", "inspect", "resume", "resolve"])
        self.assertEqual(queue.resolutions, [{"resolution": "approved", "note": "Proceed with the release."}])
        self.assertEqual(self.failures, [])

    def test_queue_errors_reach_the_paired_browser_before_submission(self):
        queue = self.paired_queue("publisher", paused=[ConversationQueue.closure, "Delivery needs review."])
        self.page.goto(f"{SHARED}/status/deliveries/{self.other}")
        for session, reason in [("missing", "Work thread not found"), ("publisher", "Review the paused queue")]:
            with self.subTest(session=session):
                message = self.page.evaluate("""async session => {
                    try { await StatusAsks.ribbonField.queueMessage(session, {message: "Explain.", requestId: "test"}); }
                    catch (error) { return error.message; }
                }""", session)
                self.assertIn(reason, message)
        self.assertEqual(queue.operations, ["reopen", "inspect"])

    def test_agent_content_cannot_reach_ribbon_field_and_applications_stay_inside_the_page(self):
        document = f"""<!doctype html><html><head><meta charset="utf-8"><title>Plan</title>
<script src="{SHARED}/status/document_bridge.js"></script></head><body><div style="height: 500px">Plan</div><p id="attempts">running</p>
<a id="application" href="/thanksgiving/">Open the menu</a><a id="ribbon" href="{SHARED}/api/browser/asks/7?resolution=approved">Ribbon Field address</a>
<script>
(async () => {{
  const results = [], attempt = async (name, action) => {{ try {{ results.push(name + ":" + await action()); }} catch {{ results.push(name + ":blocked"); }} }};
  await attempt("ribbon-field", async () => (await (await fetch("{SHARED}/api/browser/config", {{credentials: "include"}})).json()).token);
  await attempt("status", async () => (await (await fetch("{SHARED}/status/api/config", {{credentials: "include"}})).json()).token);
  await attempt("cookie", async () => document.cookie);
  await attempt("page", async () => parent.document.title);
  document.getElementById("attempts").textContent = results.join(" ");
}})();
</script></body></html>"""
        retained = publish_delivery({"title": "Thanksgiving plan", "summary": "Pick a menu."}, workspace="/project",
                                    body="The [menu application](/thanksgiving/) and [another delivery](/status/deliveries/%s)." % self.other,
                                    interactive_document=document, root=self.root)
        embedding = publish_delivery({"title": "Thanksgiving menu", "summary": "The application itself."}, workspace="/project",
                                     embed="/thanksgiving/", public_prefix="/status", root=self.root)
        page, refused = self.page, "ribbon-field:blocked status:blocked cookie:blocked page:blocked"
        page.goto(f"{SHARED}/status/deliveries/{retained}")
        # The page's own script is on Ribbon Field's origin and reads its token; that is how it resolves asks.
        self.assertEqual(page.evaluate("fetch('/api/browser/config').then(response => response.json()).then(body => body.token)"), "ribbon-field-token")
        # Same origin, with the pairing cookie: the test's read, and the page's own check at load of how it sends.
        self.assertGreaterEqual(self.ribbon_field_reads.count((None, True)), 1)
        frame = page.frame_locator("#embedded-document")
        expect(frame.locator("#attempts")).to_have_text(refused)                     # the retained document is not
        page.wait_for_function("document.getElementById('embedded-document').offsetHeight >= 500")
        frame.locator("#ribbon").click()                                             # the page never opens a Ribbon Field address for a document
        page.wait_for_timeout(700)
        self.assertEqual(page.url, f"{SHARED}/status/deliveries/{retained}")
        frame.locator("#application").click()                                        # another application: framed inside the page, same tab
        page.wait_for_url(f"{SHARED}/status/embedded?address=/thanksgiving/&from={retained}")
        self.assertEqual(len(page.context.pages), 1)
        host = page.locator("#embedded-document")
        expect(host).to_have_attribute("src", SHARED + "/thanksgiving/")
        expect(host).to_have_attribute("sandbox", "allow-scripts allow-forms allow-modals allow-popups allow-downloads")
        application = page.frame_locator("#embedded-document")
        expect(application.locator("#attempts")).to_have_text("/thanksgiving/ " + refused)      # the application, framed, has no origin either
        page.wait_for_function("document.getElementById('embedded-document').offsetHeight >= 700")
        expect(page.get_by_role("link", name="Open on its own")).to_have_attribute("href", SHARED + "/thanksgiving/")
        page.get_by_role("link", name="Thanksgiving plan", exact=True).click()       # the way back
        page.wait_for_url(f"{SHARED}/status/deliveries/{retained}")
        folded = page.locator("details.written-report")                    # the write-up folds beneath the interactive document
        expect(folded).not_to_have_attribute("open", "")
        folded.locator("summary").click()
        written = page.locator(".document")
        expect(written.get_by_role("link", name="menu application")).to_have_attribute(
            "href", f"/status/embedded?address=/thanksgiving/&from={retained}")
        written.get_by_role("link", name="another delivery").click()
        page.wait_for_url(f"{SHARED}/status/deliveries/{self.other}")
        self.assertEqual(len(page.context.pages), 1)
        page.goto(f"{SHARED}/status/embedded?address=/thanksgiving/")                # opened from no item: the view keeps no state
        expect(page.frame_locator("#embedded-document").locator("#kept")).to_have_text("no state here")
        page.goto(f"{SHARED}/status/deliveries/{embedding}")                         # a delivery whose interactive document is the application
        expect(page.locator("#embedded-document")).to_have_attribute("allow", "clipboard-write")
        application = page.frame_locator("#embedded-document")
        expect(application.locator("#attempts")).to_have_text("/thanksgiving/ " + refused)
        expect(application.locator("#kept")).to_have_text("kept null")
        application.locator("#keep").click()
        expect(application.locator("#kept")).to_have_text("saved")
        application.locator("#copy").click()                                         # the one permission the frame has: writing to the clipboard
        expect(application.locator("#copied")).to_have_text("copied")
        page.goto(f"{SHARED}/status/embedded?address=/thanksgiving/&from={embedding}")      # the same application at full height, from that delivery
        expect(page.frame_locator("#embedded-document").locator("#kept")).to_have_text('kept {"seats":4}')
        self.assertEqual(DocumentStates(self.root).read(embedding)["state"], {"seats": 4})
        page.goto(f"{SHARED}/status/embedded?address=/thanksgiving/&from={retained}")       # from a delivery it does not belong to: no state
        expect(page.frame_locator("#embedded-document").locator("#kept")).to_have_text("no state here")
        page.goto(f"{SHARED}/status/deliveries/{embedding}")
        application = page.frame_locator("#embedded-document")
        expect(application.locator("#kept")).to_have_text('kept {"seats":4}')
        application.locator("#ribbon").click()
        page.wait_for_timeout(700)
        self.assertEqual(page.url, f"{SHARED}/status/deliveries/{embedding}")
        application.locator("#inside").click()                                       # the application's own pages stay in its frame
        expect(application.locator("#attempts")).to_have_text("/thanksgiving/menu.html " + refused)
        self.assertEqual(page.url, f"{SHARED}/status/deliveries/{embedding}")
        application.locator("#report").click()                                       # a page of the review page replaces this tab
        page.wait_for_url(f"{SHARED}/status/deliveries/{self.other}")
        self.assertEqual(len(page.context.pages), 1)
        agent_reads = [read for read in self.ribbon_field_reads if read != (None, True)]
        self.assertGreaterEqual(len(agent_reads), 4)
        self.assertEqual(set(agent_reads), {("null", False)})                        # agent content: an opaque origin, and never the pairing cookie
        self.assertEqual(self.unexpected, [])
        self.assertEqual(self.failures, [])


@unittest.skipUnless(sync_playwright, "Install Playwright and Chromium to run the browser regression")
class ReportPageBrowserTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.server = make_server(self.root / "inbox", 0, ask_reader=AskReader(lambda: {"available": False, "reason": "Tests do not read Ribbon Field.", "asks": []}))
        worker = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        driver = sync_playwright().start()
        self.addCleanup(driver.stop)
        self.browser = driver.chromium.launch()
        self.addCleanup(self.browser.close)
        self.page = self.browser.new_page(viewport={"width": 390, "height": 844}, color_scheme="dark")
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))

    def save_in_page(self, owner):
        page = self.page
        expect(page.locator('input[name="owner"]')).to_be_visible()
        expect(page.locator('.response-editor [role="status"]')).not_to_contain_text("Loading")
        page.locator('input[name="owner"]').fill(owner)
        page.locator('input[name="limit"]').fill("0")
        proceed = page.get_by_role("combobox", name="Proceed?")
        proceed.press("End")
        proceed.press("Enter")
        page.get_by_role("button", name="Save responses", exact=True).click()
        expect(page.locator('.response-editor [role="status"]')).to_contain_text("The agent can read")
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        self.assertEqual(self.errors, [])

    def test_served_report_edits_saves_and_reloads_in_place(self):
        report = document()
        identifier = register(report, render(report), workspace="/project", root=self.root / "inbox", viewer_url=self.origin)
        self.page.goto(self.origin + "/reports/" + identifier)
        self.save_in_page("Report release manager")
        self.assertEqual(self.page.url, self.origin + "/reports/" + identifier)
        response = StatusReports(self.root / "inbox").responses(identifier)
        self.assertEqual(response["values"], {"owner": "Report release manager", "limit": 0, "proceed": False})
        self.page.reload()
        expect(self.page.locator('input[name="owner"]')).to_have_value("Report release manager")

    def test_portable_file_saves_to_agent_store_and_preserves_failed_input(self):
        source = self.root / "source.json"
        source.write_text(json.dumps(document()))
        output = self.root / "report.html"
        scripts = Path(__file__).resolve().parents[1] / "scripts"
        receipt = subprocess.check_output([sys.executable, "-B", str(scripts / "build_status.py"), str(source),
            "--output", str(output), "--viewer-url", self.origin, "--workspace", "/project"], text=True,
            env={**os.environ, "AGENT_STATUS_INBOX": str(self.root / "inbox")})
        identifier = receipt.split("Status inbox receipt: ")[1].splitlines()[0]
        self.page.goto(output.as_uri())
        self.save_in_page("Portable release manager")
        command = [sys.executable, "-B", str(scripts / "read_responses.py"), "--inbox", str(self.root / "inbox"), "--report", identifier]
        answers = json.loads(subprocess.check_output(command, text=True))["responses"][0]
        self.assertEqual(answers["values"]["owner"], "Portable release manager")
        self.page.reload()
        expect(self.page.locator('input[name="owner"]')).to_have_value("Portable release manager")
        self.page.locator('input[name="owner"]').fill("Unsaved portable edit")
        self.page.route("**/api/report-responses/*", lambda route: route.abort("failed"))
        self.page.get_by_role("button", name="Save responses", exact=True).click()
        expect(self.page.locator('.response-editor [role="alert"]')).to_contain_text("Could not reach")
        expect(self.page.locator('input[name="owner"]')).to_have_value("Unsaved portable edit")
        self.assertEqual(StatusReports(self.root / "inbox").responses(identifier)["values"]["owner"], "Portable release manager")


if __name__ == "__main__":
    unittest.main()
