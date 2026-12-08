"""The real Status frontend renders and submits the Daily Retro without losing optional state."""
import os
import subprocess
from pathlib import Path
import unittest

import test_response_browser as browser_tests
from daily_retro_schema import DAILY_RETRO, DAILY_VALUES


@unittest.skipUnless(browser_tests.sync_playwright, "Playwright is required for browser verification")
class StructuredAskBrowserTests(unittest.TestCase):
    setUp = browser_tests.ReviewPageBrowserTests.setUp
    resolve = browser_tests.ReviewPageBrowserTests.resolve
    reply = browser_tests.ReviewPageBrowserTests.reply
    message = browser_tests.ReviewPageBrowserTests.message

    def test_daily_retro_renders_and_submits_on_mobile_and_desktop(self):
        self.asks[0].update(kind="decision", title="Daily Retro", detail=None, unblocks=None, thread_title="Stoic", created_at="2026-12-08T16:00:00+00:00", fields=DAILY_RETRO["fields"], resolutions=["answered", "dismissed"])
        page = self.page
        for width, theme in ((390, "light"), (1280, "dark")):
            with self.subTest(width=width):
                page.set_viewport_size({"width": width, "height": 950}); page.emulate_media(color_scheme=theme)
                artifact = os.environ.get("STRUCTURED_ASK_ARTIFACTS")
                baseline = os.environ.get("STRUCTURED_ASK_BASELINE")
                if artifact and baseline:
                    source = subprocess.check_output(["git", "show", baseline + ":skills/status/assets/asks.js"], cwd=Path(__file__).resolve().parents[3])
                    page.route("**/asks.js*", lambda route: route.fulfill(body=source, content_type="text/javascript"))
                    page.goto(self.origin + "/?mode=all")
                    page.locator('[data-key="ask-7"] .ask-toggle').click()
                    page.screenshot(path=str(Path(artifact) / f"status-{width}-before.png"), full_page=True)
                    page.unroute("**/asks.js*")
                page.goto(self.origin + "/?mode=all")
                page.locator('[data-key="ask-7"] .ask-toggle').click()
                form = page.locator('[data-key="ask-7"] .ask-response')
                self.assertEqual(form.locator(".ask-field").count(), 10)
                self.assertTrue(form.get_by_role("link", name="Feedback", exact=True).is_visible())
                self.assertEqual(form.locator('input[type="range"]').count(), 1)
                self.assertEqual(form.get_by_label("Vyvanse dose mg", exact=True).input_value(), "50")
                self.assertEqual(form.get_by_label("Vyvanse % taken", exact=True).input_value(), "")
                for label, value in (("Went well", DAILY_VALUES["went_well"]), ("Vyvanse time", "08:30"), ("Notes / deliverable shipped", DAILY_VALUES["notes"])):
                    form.get_by_label(label, exact=True).fill(value)
                for name, value in (("Energy", 8), ("Focus", 7), ("Mood", 9)):
                    form.get_by_role("button", name=f"{name}: {value}", exact=True).click()
                form.get_by_label("Vyvanse % taken", exact=True).fill("100")
                form.get_by_role("button", name="Real food with Vyvanse: No", exact=True).click()
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                artifact = os.environ.get("STRUCTURED_ASK_ARTIFACTS")
                if artifact:
                    Path(artifact).mkdir(parents=True, exist_ok=True)
                    page.mouse.move(0, 0)
                    page.evaluate("window.scrollTo(0, 0)")
                    page.screenshot(path=str(Path(artifact) / f"status-{width}.png"), full_page=True, animations="disabled")
                form.get_by_role("button", name="Send", exact=True).click()
                page.wait_for_function("() => document.querySelector('.flash')?.textContent.includes('Answered') || !document.querySelector('.ask-response')")
                self.assertEqual(self.resolutions[-1], (7, {"resolution": "answered", "values": DAILY_VALUES}, False))
                self.assertFalse(self.failures)

    def test_all_field_types_and_required_numeric_feedback(self):
        self.asks[0].update(kind="decision", title="Typed response", resolutions=["answered", "dismissed"], fields=[
            {"id": "text", "type": "text", "required": True}, {"id": "textarea", "type": "textarea"},
            {"id": "number", "type": "number", "min": 0, "max": 2}, {"id": "rating", "type": "rating", "min": 1, "max": 10},
            {"id": "boolean", "type": "boolean", "required": True}, {"id": "select", "type": "select", "options": ["a", {"value": "b", "label": "Second"}]},
            {"id": "time", "type": "time"}, {"id": "date", "type": "date"}])
        page = self.page; page.goto(self.origin + "/?mode=all")
        page.locator('[data-key="ask-7"] .ask-toggle').click()
        form = page.locator('[data-key="ask-7"] .ask-response')
        send = form.get_by_role("button", name="Send", exact=True)
        send.click()
        self.assertEqual(len(self.resolutions), 0)
        self.assertEqual(form.locator('.ask-field-error:not([hidden])').count(), 2)
        for label, value in (("text", "Filled"), ("textarea", "Line 1\nLine 2"), ("number", "3"), ("time", "08:30"), ("date", "2026-12-08")):
            form.get_by_label(label, exact=True).fill(value)
        form.get_by_role("button", name="boolean: No", exact=True).click()
        form.get_by_role("button", name="rating: 8", exact=True).click()
        form.get_by_label("select", exact=True).select_option(label="Second")
        send.click(); self.assertEqual(len(self.resolutions), 0)
        form.get_by_label("number", exact=True).fill("0")
        send.click()
        page.wait_for_function("() => !document.querySelector('.ask-response button.primary:not(:disabled)')")
        self.assertEqual(self.resolutions[-1][1]["values"], dict(text="Filled", textarea="Line 1\nLine 2", number=0, rating=8, boolean=False, select="b", time="08:30", date="2026-12-08"))
