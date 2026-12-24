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
# The same schedule as the agent writes it today: one plain summary per changing row.
SUMMARIZED = {**DELIVERY, "title": "Night shift, summarized", "plan_diff": {"title": "Review schedule", "changes": [
    {"action": "replace", "target": "Wake trigger", "current": "A fixed timer starts the review at 02:00 every night",
     "proposed": "The backup's completion event starts the review as soon as the backup is done",
     "effect": "Review starts as soon as the backup finishes.",
     "summary": "Start the review when the backup finishes instead of at 02:00."},
    {"action": "modify", "target": "Review start", "current": "Daily at 02:00 with a fallback page",
     "proposed": "Daily at 02:15 with a fallback page", "summary": "Start the review 15 minutes later."},
    {**ROWS[1], "summary": "Add a 06:00 check so a missed run is caught by morning."},
]}}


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

    def open(self, options, delivery=None):
        context = self.browser.new_context(**options, service_workers="block", reduced_motion="reduce")
        self.addCleanup(context.close)
        page = context.new_page()
        page.route("**/sdk/feedback.js", lambda route: route.abort())
        page.on("pageerror", lambda error: self.page_errors.append(str(error)))
        page.goto(f"{self.origin}/deliveries/{delivery or self.delivery}", wait_until="networkidle")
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

    def test_summaries_lead_and_close_revisions_are_marked_word_by_word(self):
        delivery = publish(SUMMARIZED, workspace="/project", agent="owner", provider="claude", key="night-shift-summarized",
                           root=self.root)
        changes = SUMMARIZED["plan_diff"]["changes"]
        saved = lambda: ((PlanEdits(self.root).read(delivery) or {}).get("plans") or {}).get("plan_diff", {})
        for label, options in (("phone", PHONE), ("desktop", DESKTOP)):
            with self.subTest(viewport=label):
                page = self.open(options, delivery)
                rows = {change["target"]: str(index) for index, change in enumerate(changes)}
                row = lambda target: page.locator(f'.plan-diff [data-row="{rows[target]}"]')
                marks = lambda target: row(target).locator("ins:visible, del:visible")
                # Every summary reads without a tap; the full values wait behind Details.
                for change in changes:
                    browser_tests.expect(row(change["target"]).get_by_text(change["summary"])).to_be_visible()
                # Two rewritten sentences are too different to mark: the summary carries them, Details holds both.
                self.assertEqual(marks("Wake trigger").count(), 0)
                browser_tests.expect(row("Wake trigger").get_by_text(changes[0]["current"])).to_be_hidden()
                row("Wake trigger").get_by_role("button", name="Details").click()
                browser_tests.expect(row("Wake trigger").get_by_text(changes[0]["current"])).to_be_visible()
                browser_tests.expect(row("Wake trigger").get_by_text(changes[0]["proposed"])).to_be_visible()
                # A changed time in an otherwise identical value is marked: the old time struck, the new one inserted.
                self.assertEqual(row("Review start").locator("del").all_inner_texts(), ["02:00"])
                self.assertEqual(row("Review start").locator("ins").all_inner_texts(), ["02:15"])
                # An addition has no current state, so it draws no comparison and no empty Now.
                self.assertEqual(marks("Fallback check").count(), 0)
                self.assertNotIn("Now", row("Fallback check").text_content())

                # The user's close rewrite is marked against the agent's words, live in the form and then in the row,
                # and the agent's summary is named as the agent's.
                page.get_by_role("button", name=re.compile("Edit.*Wake trigger")).click()
                field = page.get_by_role("textbox", name=re.compile("propos", re.I))
                field.fill("The backup's completion event starts the review, or 03:30 at the latest")
                form = page.locator(".plan-form")
                browser_tests.expect(form.get_by_text("Agent's version, with your changes")).to_be_visible()
                self.assertIn("03:30 at the latest", " ".join(form.locator("ins").all_inner_texts()))
                self.assertIn("as soon as the backup is done", " ".join(form.locator("del").all_inner_texts()))
                page.get_by_role("button", name="Done").click()
                for _ in range(200):
                    if "proposed" in saved().get("rows", {}).get("0", {}):
                        break
                    page.wait_for_timeout(25)
                self.assertIn("03:30 at the latest", " ".join(row("Wake trigger").locator("ins:visible").all_inner_texts()))
                self.assertIn("as soon as the backup is done", " ".join(row("Wake trigger").locator("del:visible").all_inner_texts()))
                self.assertIn("Your edit", row("Wake trigger").inner_text())
                browser_tests.expect(row("Wake trigger").get_by_text("Agent proposed")).to_be_visible()
                self.assertIn(changes[0]["summary"], row("Wake trigger").inner_text())

                # The comparison itself: the pairing rule, the short-value rule and the too-different case.
                compare = lambda before, after, rule="PROPOSAL_MARKING": page.evaluate(
                    "([b, a, r]) => window.StatusPlanEdits.compare(b, a, window.StatusPlanEdits[r])", [before, after, rule])
                unrelated = compare("Chromecast, previews and renders use presigned S3 URLs.",
                                    "Use signed CloudFront links to the private program and master origins after range and access checks.")
                self.assertEqual(unrelated["mode"], "whole")
                self.assertEqual(compare("$100 of impact", "$20 of impact")["mode"], "inline")
                self.assertEqual(compare("Timer", "Completion event")["mode"], "inline")
                self.assertEqual(compare("A timer at 02:00", "The backup's completion event")["mode"], "inline")
                self.assertEqual(compare("Every hour", "Every hour")["mode"], "same")
                rewrite = ("Sign CloudFront master reads and retain the Glacier storage class. Measure actual origin bytes "
                           "before any selective Standard copy.", "Keep master reads on S3 for one more month.")
                self.assertEqual(compare(*rewrite, "EDIT_MARKING")["mode"], "whole")
                close = compare("HoldCo Weekly Steward and Singleton's daily 07:15 wake still run while Cohort 1 is frozen",
                                "Pause HoldCo Weekly Steward and Singleton's daily 07:15 wake while keeping Singleton's weekly "
                                "Sunday check")
                self.assertEqual(close["mode"], "inline")
                self.assertIn({"del": "", "ins": "Pause "}, close["parts"])
                page.context.close()
                revision = (PlanEdits(self.root).read(delivery) or {}).get("revision", 0)
                PlanEdits(self.root).save(delivery, item_plans("delivery", SUMMARIZED), {}, revision)
        self.assertEqual(self.page_errors, [])


if __name__ == "__main__":
    unittest.main()
