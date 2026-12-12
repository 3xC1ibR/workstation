"""Verify dismissal recovery through the review page and Status HTTP routes."""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest

import test_response_browser as browser_tests
from ribbon_field_asks import AskReader, AskReopenError
from status_server import make_server


@unittest.skipUnless(browser_tests.sync_playwright, "Playwright is required for browser verification")
class AskReopenBrowserTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.asks, self.calls, self.page_errors = {}, [], []
        self.reopen_failure, self.dismiss_failure = None, None
        server = make_server(self.root, 0, ask_reader=AskReader(self.listing), ask_resolver=self.dismiss,
                             ask_reopener=self.reopen)
        self.ask_reader = server.ask_reader
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.origin = f"http://127.0.0.1:{server.server_port}"
        driver = browser_tests.sync_playwright().start()
        self.addCleanup(driver.stop)
        self.browser = driver.chromium.launch()
        self.addCleanup(self.browser.close)

    def listing(self):
        asks, history = [], []
        for ask in self.asks.values():
            (asks if ask["status"] == "open" else history).append(dict(ask))
        return {"available": True, "reason": None, "asks": asks, "history": history}

    def dismiss(self, ask_id, body, *, snooze):
        self.calls.append(("dismiss", ask_id, body, snooze))
        if self.dismiss_failure:
            raise ValueError(self.dismiss_failure)
        self.asks[ask_id].update(status="resolved", resolution="dismissed", note=body.get("note"))
        return {"id": ask_id, "status": "resolved"}

    def reopen(self, ask_id):
        self.calls.append(("reopen", ask_id))
        if self.reopen_failure:
            raise self.reopen_failure
        self.assertEqual(self.asks[ask_id]["resolution"], "dismissed")
        self.asks[ask_id].update(status="open", resolution=None, note=None)
        return {"id": ask_id, "status": "open"}

    def populate(self, outcomes):
        self.asks.clear()
        for ask_id, outcome in enumerate(outcomes, 7):
            status = "open" if outcome is None else "withdrawn" if outcome == "withdrawn" else "resolved"
            self.asks[ask_id] = {
                "id": ask_id, "session_id": "release-review", "kind": "approval", "title": f"Review the release checklist {ask_id}",
                "detail": "The verification run has finished. Review the checklist before the release.",
                "options": [], "resolutions": ["approved", "declined", "dismissed"], "blocking": False,
                "status": status, "resolution": outcome, "created_at": "2026-12-12T09:00:00+00:00",
                "thread_title": "Release review", "thread_link": "agentcoord://thread/release-review",
            }
        self.ask_reader.invalidate()

    def open_page(self, width, path="/", color_scheme=None):
        page = self.browser.new_page(viewport={"width": width, "height": 844 if width == 390 else 900},
                                     color_scheme=color_scheme or ("light" if width == 390 else "dark"), reduced_motion="reduce",
                                     has_touch=width == 390, service_workers="block")
        page.route("https://rs-macbook-pro.tailffa31c.ts.net:8447/**", lambda route: route.abort())
        page.on("pageerror", lambda error: self.page_errors.append(str(error)))
        page.goto(self.origin + path)
        return page

    @staticmethod
    def capture(page, name):
        if directory := os.environ.get("STATUS_ASK_REOPEN_ARTIFACTS"):
            path = Path(directory) / (name + ".png")
            path.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(path), animations="disabled")

    def click(self, button, width):
        button.tap() if width == 390 else button.click()

    def test_dismiss_then_undo_restores_the_selected_ask_at_both_widths(self):
        expect = browser_tests.expect
        for width in (1440, 390):
            with self.subTest(width=width):
                self.populate([None, None])
                self.calls.clear()
                page = self.open_page(width)
                active = page.locator("#triage-card-host .row.ask")
                expect(active).to_have_attribute("data-key", "ask-7")
                dismiss = active.get_by_role("button", name="Dismiss", exact=True)
                snooze = active.locator(".ask-snooze summary")
                expect(snooze).to_have_text("Not now")
                expect(dismiss).to_have_accessible_description("Closes the ask and tells the agent.")
                self.assertEqual(dismiss.evaluate("node => Boolean(node.closest('.ask-buttons'))"), False)
                dismiss.scroll_into_view_if_needed()
                if width == 390:
                    geometry = dismiss.evaluate("""node => {
                      const dismiss = node.getBoundingClientRect();
                      const snooze = document.querySelector('#triage-card-host .ask-snooze summary').getBoundingClientRect();
                      return {dismissHeight: dismiss.height, snoozeHeight: snooze.height, gap: snooze.top - dismiss.bottom,
                        accessible: node.contains(document.elementFromPoint(dismiss.x + dismiss.width / 2, dismiss.y + dismiss.height / 2))};
                    }""")
                    self.assertGreaterEqual(geometry["dismissHeight"], 44)
                    self.assertGreaterEqual(geometry["snoozeHeight"], 44)
                    self.assertGreaterEqual(geometry["gap"], 24)
                    self.assertTrue(geometry["accessible"])
                self.capture(page, f"{width}-before-dismiss")
                self.click(dismiss, width)
                expect(active).to_have_attribute("data-key", "ask-8")
                expect(page.locator("#review-notice")).to_contain_text("Dismissed")
                undo = page.get_by_role("button", name="Undo", exact=True)
                expect(undo).to_be_visible()
                expect(undo).to_be_focused()
                if width == 390:
                    self.assertGreaterEqual(undo.bounding_box()["height"], 44)
                self.capture(page, f"{width}-undo")
                self.click(undo, width)
                expect(active).to_have_attribute("data-key", "ask-7")
                expect(page.locator("#review-notice")).to_contain_text("Ask reopened")
                expect(page.locator(".triage-position")).to_have_text("1 of 2")
                self.assertEqual(self.calls, [("dismiss", 7, {"resolution": "dismissed"}, False), ("reopen", 7)])
                page.close()
        self.assertEqual(self.page_errors, [])

    def test_closed_only_offers_reopen_for_dismissed_asks_at_both_widths(self):
        expect = browser_tests.expect
        for width in (1440, 390):
            with self.subTest(width=width):
                self.populate(["dismissed", "answered", "granted", "declined", "withdrawn"])
                page = self.open_page(width, "/?mode=all")
                if width == 390:
                    show = page.get_by_role("combobox", name="Show", exact=True)
                    expect(page.locator("#view-current")).to_have_text("Open")
                    show.select_option(label="Closed")
                    expect(page.locator("#view-current")).to_have_text("Closed")
                    self.assertGreaterEqual(show.bounding_box()["height"], 44)
                else:
                    page.get_by_role("radio", name="Closed", exact=True).check()
                closed = page.locator("#asks .row.ask")
                expect(closed).to_have_count(5)
                for index, outcome in enumerate(("dismissed", "answered", "granted", "declined", "withdrawn")):
                    row = closed.nth(index)
                    expect(row.locator(".row-meta")).to_contain_text(outcome.capitalize())
                    self.click(row.locator(".ask-toggle"), width)
                    expect(row.get_by_role("button", name="Reopen", exact=True)).to_have_count(int(outcome == "dismissed"))
                    if outcome != "dismissed":
                        self.click(row.locator(".ask-toggle"), width)
                page.evaluate("window.getSelection().removeAllRanges(); window.scrollTo(0, 0);")
                self.capture(page, f"{width}-closed")
                self.click(closed.first.get_by_role("button", name="Reopen", exact=True), width)
                expect(closed).to_have_count(4)
                expect(page.locator('#asks [data-key="ask-7"]')).to_have_count(0)
                expect(page.locator("#review-notice")).to_contain_text("Ask reopened")
                page.goto(self.origin + "/")
                expect(page.locator('#triage-card-host [data-key="ask-7"]')).to_be_visible()
                page.close()
        self.assertEqual(self.page_errors, [])

    def test_failures_preserve_the_ask_and_log_without_response_text(self):
        expect = browser_tests.expect
        self.populate([None])
        self.dismiss_failure = "Ribbon Field did not accept this dismissal."
        page = self.open_page(390)
        active = page.locator("#triage-card-host")
        active.locator(".ask-note").fill("Keep this draft private.")
        active.get_by_role("button", name="Dismiss", exact=True).tap()
        expect(active.get_by_role("alert")).to_have_text(self.dismiss_failure)
        expect(active.locator(".ask-note")).to_have_value("Keep this draft private.")
        expect(page.get_by_role("button", name="Undo", exact=True)).to_be_hidden()
        self.capture(page, "390-dismiss-error")
        self.dismiss_failure = None
        active.get_by_role("button", name="Dismiss", exact=True).tap()
        self.reopen_failure = AskReopenError(503, "Could not reach Ribbon Field. Try again.")
        page.get_by_role("button", name="Undo", exact=True).tap()
        expect(page.locator("#review-notice")).to_contain_text("Could not reach Ribbon Field")
        expect(page.get_by_role("button", name="Undo", exact=True)).to_be_visible()
        expect(active.locator(".row.ask")).to_have_count(0)
        page.goto(self.origin + "/?mode=all&view=done#ask-7")
        closed = page.locator('#asks [data-key="ask-7"]')
        self.reopen_failure = AskReopenError(400, "Only dismissed asks can be reopened.")
        closed.get_by_role("button", name="Reopen", exact=True).tap()
        expect(closed.get_by_role("alert")).to_have_text(str(self.reopen_failure))
        expect(closed.get_by_role("button", name="Reopen", exact=True)).to_be_enabled()
        self.capture(page, "390-reopen-error")
        log = (self.root / "viewer/ask-action-failures.jsonl").read_text()
        self.assertNotIn("Keep this draft private", log)
        self.assertEqual([(entry["operation"], entry["status"]) for entry in map(json.loads, log.splitlines())],
                         [("dismiss", 400), ("reopen", 503), ("reopen", 400)])
        self.assertEqual(self.page_errors, [])
