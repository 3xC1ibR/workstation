"""The real Status frontend renders and submits the Daily Retro without losing optional state."""
import json
import os
import subprocess
from pathlib import Path
import unittest

import test_response_browser as browser_tests
from daily_retro_schema import DAILY_RETRO, DAILY_VALUES

# The shape of a reported `agent-coord ask --fields-json` decision: no preset options, 17 typed fields and a
# multi-paragraph rationale. Send is its only answer, so it must be offered, reachable and working everywhere.
STRUCTURED_DECISION = json.loads(Path(__file__).with_name("structured_decision_schema.json").read_text())

# Where a control sits, and whether anything clips, covers or disables it.
MEASURE_CONTROL = """control => {
  const rect = control.getBoundingClientRect();
  const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
  const clippedBy = [];
  for (let node = control.parentElement; node; node = node.parentElement) {
    const style = getComputedStyle(node);
    if (!/hidden|auto|scroll|clip/.test(style.overflowX + style.overflowY)) continue;
    const box = node.getBoundingClientRect();
    if (rect.top < box.top - 0.5 || rect.bottom > box.bottom + 0.5 || rect.left < box.left - 0.5 || rect.right > box.right + 0.5)
      clippedBy.push(node.id || node.className);
  }
  return {top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right, height: rect.height,
    viewportWidth: innerWidth, viewportHeight: innerHeight, hit: control.contains(hit), clippedBy,
    disabled: control.disabled, primary: control.classList.contains("primary"), position: getComputedStyle(control.parentElement).position};
}"""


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

    def assertControlUsable(self, control, state):
        measured = control.evaluate(MEASURE_CONTROL)
        with self.subTest(state=state):
            self.assertGreaterEqual(measured["top"], 0, measured)
            self.assertLessEqual(measured["bottom"], measured["viewportHeight"], measured)
            self.assertGreaterEqual(measured["left"], 0, measured)
            self.assertLessEqual(measured["right"], measured["viewportWidth"], measured)
            self.assertEqual(measured["clippedBy"], [], measured)
            self.assertTrue(measured["hit"], measured)
            self.assertFalse(measured["disabled"], measured)
        return measured

    def fill_structured_decision(self, scope, prefix):
        for index, field in enumerate(STRUCTURED_DECISION["fields"]):
            value = STRUCTURED_DECISION["values"][field["id"]]
            if field["type"] == "boolean" or field["type"] == "rating" and field["max"] - field["min"] <= 12:
                text = ("Yes" if value else "No") if field["type"] == "boolean" else str(value)
                scope.get_by_role("button", name=f"{field['label']}: {text}", exact=True).click()
            elif field["type"] == "select":
                scope.locator(f"[id='{prefix}-field-{index}']").select_option(label=value)
            else:
                scope.locator(f"[id='{prefix}-field-{index}']").fill(str(value))

    def test_seventeen_field_decision_sends_from_triage_and_all_streams(self):
        page, artifact, measurements = self.page, os.environ.get("STRUCTURED_ASK_ARTIFACTS"), {}
        # A listing from a Ribbon Field that predates ask kinds carries no resolutions.
        for resolutions in (["answered", "dismissed"], None):
            for name, viewport in (("desktop", {"width": 1280, "height": 800}), ("phone", {"width": 390, "height": 844})):
                for mode, address in (("triage", "/"), ("all", "/?mode=all")):
                    label = f"{mode}-{name}-{'listed' if resolutions else 'unlisted'}"
                    with self.subTest(case=label):
                        self.resolutions.clear()
                        self.asks[0].update(kind="decision", title=STRUCTURED_DECISION["question"], detail=None, unblocks=None,
                                            context=STRUCTURED_DECISION["context"], options=[], resolutions=resolutions,
                                            fields=STRUCTURED_DECISION["fields"], thread_title="Planning", link=None)
                        page.set_viewport_size(viewport)
                        page.goto(self.origin + address)
                        if mode == "triage":
                            scope = page.locator("#triage-card-host .triage-ask-mount")
                        else:
                            page.locator('[data-key="ask-7"] .ask-toggle').click()
                            scope = page.locator('[data-key="ask-7"]')
                        form = scope.locator(".ask-response")
                        form.locator(".ask-field").last.wait_for()
                        self.assertEqual(form.locator(".ask-field").count(), 17)
                        send = form.get_by_role("button", name="Send", exact=True)
                        self.assertEqual(send.count(), 1)
                        self.assertEqual(form.get_by_role("button", name="Dismiss", exact=True).count(), 1)
                        send.scroll_into_view_if_needed()
                        measured = self.assertControlUsable(send, label + " empty")
                        self.assertTrue(measured["primary"], measured)
                        # Required fields are reported in place and nothing is sent.
                        send.click()
                        self.assertEqual(form.locator(".ask-field-error:not([hidden])").count(), 3)
                        self.assertEqual(self.resolutions, [])
                        self.fill_structured_decision(form, "ask-7")
                        # The last field and the note stay clear of a fixed action strip at the end of the page.
                        page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
                        strip_top = form.locator(".ask-buttons").evaluate("node => node.getBoundingClientRect().top")
                        for part in (".ask-field:last-child", ".ask-composer"):
                            self.assertLessEqual(form.locator(part).evaluate("node => node.getBoundingClientRect().bottom"), strip_top + 0.5, part)
                        send.scroll_into_view_if_needed()
                        measurements[label] = self.assertControlUsable(send, label + " filled")
                        if artifact:
                            Path(artifact).mkdir(parents=True, exist_ok=True)
                            page.screenshot(path=str(Path(artifact) / f"status-{label}.png"), animations="disabled")
                        with page.expect_response(lambda response: "/api/ask-resolution" in response.url) as sent:
                            send.click()
                        self.assertEqual(sent.value.status, 200)
                        self.assertEqual(self.resolutions, [(7, {"resolution": "answered", "values": STRUCTURED_DECISION["values"]}, False)])
        self.assertFalse(self.failures)
        if artifact:
            (Path(artifact) / "status-send-measurements.json").write_text(json.dumps(measurements, indent=2) + "\n")
