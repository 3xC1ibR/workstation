"""The change-plan editor in a real browser: skip, edit, restore, add, remove and undo, failed saves, and the
edits travelling with a Reply, at phone and desktop widths. Controls are found by role and accessible name."""
import json
from pathlib import Path
import re
import tempfile
import threading
import unittest

import test_response_browser as browser_tests
from delivery_store import publish
from plan_edits import PlanEdits, item_plans
from status_server import make_server

ROWS = [
    {"action": "replace", "target": "Wake trigger", "current": "A timer at 02:00", "proposed": "The backup's completion event",
     "effect": "Review starts as soon as the backup finishes."},
    {"action": "add", "target": "Fallback check", "proposed": "A daily check at 06:00", "effect": "A missed run is caught by morning."},
    {"action": "remove", "target": "Hourly scan", "current": "Every hour", "effect": "Ends 24 redundant scans a day."},
    {"action": "unchanged", "target": "Backup deadline", "current": "03:00"},
]
DELIVERY = {"title": "Night shift", "summary": "Adjust the overnight review schedule.", "recommended_default": "Apply the plan",
            "thread": "agentcoord://thread/night-shift", "plan_diff": {"title": "Review schedule", "changes": ROWS}}
PHONE = {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True}
DESKTOP = {"viewport": {"width": 1280, "height": 900}}


@unittest.skipUnless(browser_tests.sync_playwright, "Playwright is required for browser verification")
class PlanEditorBrowserTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.messages, self.page_errors, self.fail_saves = [], [], False
        self.delivery = publish(DELIVERY, workspace="/project", agent="owner", provider="claude", key="night-shift", root=self.root)
        server = make_server(self.root, 0, coord_db=self.root / "absent.sqlite3",
                             message_sender=lambda session, text: self.messages.append(text) or {"queued": True, "id": "m"})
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

    def saved(self):
        record = PlanEdits(self.root).read(self.delivery) or {}
        return (record.get("plans") or {}).get("plan_diff", {})

    def wait_saved(self, page, accept):
        for _ in range(200):
            value = self.saved()
            if accept(value):
                return value
            page.wait_for_timeout(25)
        self.fail(f"Edit not saved; last saved: {self.saved()!r}")

    def open(self, options):
        context = self.browser.new_context(**options, service_workers="block", reduced_motion="reduce")
        self.addCleanup(context.close)
        page = context.new_page()
        page.route("**/sdk/feedback.js", lambda route: route.abort())
        page.on("pageerror", lambda error: self.page_errors.append(str(error)))
        page.goto(f"{self.origin}/deliveries/{self.delivery}", wait_until="networkidle")
        return page

    def include(self, page, target):
        boxes = page.get_by_role("checkbox", name=re.compile(target))
        return boxes if boxes.count() else page.get_by_role("switch", name=re.compile(target))

    def test_every_editing_path_saves_and_travels_with_the_reply(self):
        for label, options in (("phone", PHONE), ("desktop", DESKTOP)):
            with self.subTest(viewport=label):
                page = self.open(options)
                plan = page.locator(".plan-diff")
                self.assertEqual(page.locator(".plan-diff [data-row][data-action]").count(), len(ROWS))
                self.assertEqual(page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth"), 0)

                # Skip a change, then include it again.
                self.include(page, "Fallback check").first.click()
                self.wait_saved(page, lambda v: v.get("rows", {}).get("1", {}).get("included") is False)
                browser_tests.expect(plan.get_by_text(re.compile(r"Saved.*(Approve|Reply)"))).to_be_visible()
                self.include(page, "Fallback check").first.click()
                self.wait_saved(page, lambda v: "1" not in v.get("rows", {}))

                # Edit in place, then restore the agent's version.
                page.get_by_role("button", name=re.compile("Edit.*Wake trigger")).click()
                page.get_by_role("textbox", name=re.compile("propos", re.I)).fill("A completion event, with a 03:30 fallback timer")
                page.get_by_role("button", name=re.compile(r"^(Done|Save|Apply)", re.I)).click()
                self.wait_saved(page, lambda v: v.get("rows", {}).get("0", {}).get("proposed", "").startswith("A completion event"))
                row = page.locator(".plan-diff [data-row]").filter(has_text="Wake trigger").first
                self.assertIn("03:30 fallback timer", row.inner_text())
                self.assertIn("The backup's completion event", row.text_content())
                page.get_by_role("button", name=re.compile("Edit.*Wake trigger")).click()
                page.get_by_role("button", name=re.compile(r"agent.s version", re.I)).click()
                self.wait_saved(page, lambda v: "0" not in v.get("rows", {}))

                # Add waits for words; Remove offers Undo.
                page.get_by_role("button", name=re.compile("Add a change", re.I)).click()
                add = page.get_by_role("button", name=re.compile(r"^Add$"))
                browser_tests.expect(add).to_be_disabled()
                page.get_by_role("textbox", name=re.compile("target", re.I)).fill("Weekly audit")
                page.get_by_role("textbox", name=re.compile("propos", re.I)).last.fill("Sundays at 09:00")
                add.click()
                self.wait_saved(page, lambda v: len(v.get("added", [])) == 1)
                page.get_by_role("button", name=re.compile("Remove.*Weekly audit")).click()
                self.wait_saved(page, lambda v: not v.get("added"))
                page.get_by_role("button", name="Undo").click()
                self.wait_saved(page, lambda v: len(v.get("added", [])) == 1)

                # A failed save keeps the edit and offers Try again.
                page.route("**/api/plan-edits", lambda route: route.fulfill(status=500, body='{"error": "unavailable"}',
                                                                             content_type="application/json")
                           if route.request.method == "POST" else route.continue_())
                self.include(page, "Hourly scan").first.click()
                browser_tests.expect(plan.get_by_text("Not saved", exact=False)).to_be_visible()
                page.unroute("**/api/plan-edits")
                page.get_by_role("button", name="Try again").click()
                self.wait_saved(page, lambda v: v.get("rows", {}).get("2", {}).get("included") is False)

                # The saved edits travel with the Reply, in the plan's own words.
                if label == "phone":
                    page.get_by_role("textbox", name=re.compile("note or reply", re.I)).fill("See the plan changes")
                    page.get_by_role("button", name=re.compile("^Reply")).first.click()
                    for _ in range(200):
                        if self.messages:
                            break
                        page.wait_for_timeout(25)
                    self.assertTrue(self.messages, "Reply sent no message")
                    self.assertIn("Plan changes", self.messages[-1])
                    self.assertIn("Hourly scan", self.messages[-1])
                    self.assertIn("Weekly audit", self.messages[-1])
                page.context.close()
                # Clear the saved edits for the next width.
                revision = (PlanEdits(self.root).read(self.delivery) or {}).get("revision", 0)
                PlanEdits(self.root).save(self.delivery, item_plans("delivery", DELIVERY), {}, revision)
        self.assertEqual(self.page_errors, [])


if __name__ == "__main__":
    unittest.main()
