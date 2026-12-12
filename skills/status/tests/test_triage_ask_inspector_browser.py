"""A Triage ask that names a report or delivery opens it beside the response, the way every other sheet does."""
import unittest

import test_response_browser as browser_tests
from test_response_browser import expect


@unittest.skipUnless(browser_tests.sync_playwright, "Playwright is required for browser verification")
class TriageAskInspectorBrowserTests(unittest.TestCase):
    setUp = browser_tests.ReviewPageBrowserTests.setUp
    resolve = browser_tests.ReviewPageBrowserTests.resolve
    reply = browser_tests.ReviewPageBrowserTests.reply
    message = browser_tests.ReviewPageBrowserTests.message
    fits = browser_tests.ReviewPageBrowserTests.fits

    def populate(self):
        """One ask names a report in its context, one shares a delivery's conversation, one names nothing."""
        doc = {**browser_tests.document(), "title": "Latest payout audit"}
        self.report = browser_tests.register(doc, browser_tests.render(doc), workspace="/ledger", operation="ledger", root=self.root)
        self.delivery = browser_tests.publish_delivery(
            {"title": "Revised totals", "summary": "Corrected totals.", "recommended_default": "Pay the totals."},
            workspace="/ledger", thread_id="thread-d", root=self.root)
        base = {**self.asks[0], "cwd": "/elsewhere", "context": None, "unblocks": None, "blocking": False}
        self.asks[:] = [
            {**base, "id": 181, "kind": "decision", "title": "Approve the brief", "blocking": True,
             "options": ["Submit as written", "Revise first"], "resolutions": ["answered", "dismissed"],
             "detail": "Read the brief and choose.", "context": f"The brief is at {self.origin}/reports/{self.report}.",
             "created_at": "2026-12-12T09:00:00+00:00"},
            {**base, "id": 182, "title": "Pay the revised totals", "session_id": "thread-d", "created_at": "2026-12-12T10:00:00+00:00"},
            {**base, "id": 183, "title": "Unrelated question", "session_id": "thread-x", "created_at": "2026-12-12T08:00:00+00:00"},
        ]

    def card(self):
        return self.page.locator("#triage-card-host")

    def select(self, ask_id):
        self.page.locator(f'.triage-rail-item[data-key="ask-{ask_id}"] button').click()
        expect(self.card().locator(".row.ask")).to_have_attribute("data-key", f"ask-{ask_id}")

    def test_desktop_ask_card_opens_its_linked_report_and_delivery_beside_the_response(self):
        self.populate()
        page = self.page
        page.set_viewport_size({"width": 1280, "height": 900})
        page.emulate_media(reduced_motion="reduce")
        page.goto(self.origin + "/", wait_until="domcontentloaded", timeout=60_000)
        card, pane, root = self.card(), page.locator("#triage-split-pane"), page.locator("#review-root")
        expect(card).to_contain_text("Approve the brief")
        toggle = card.locator(".inspect-toggle")
        expect(toggle).to_have_text("Full report↗i")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(toggle).to_have_attribute("aria-keyshortcuts", "i")
        self.assertTrue(toggle.evaluate("node => node.closest('.row-meta') !== null"), "the control sits on the metadata line")
        expect(pane).to_be_hidden()
        # A wide sheet keeps the related report in the margin, named once.
        expect(card.locator(".ask-margin .related-links a")).to_have_text(["Latest payout audit"])
        expect(card.locator(".ask-main .related-links")).to_have_count(0)

        toggle.click()
        expect(pane).to_be_visible()
        expect(root).to_have_attribute("data-split-open", "true")
        expect(card.locator(".inspect-toggle")).to_have_text("Hide full report")
        expect(card.locator(".inspect-toggle")).to_have_attribute("aria-expanded", "true")
        frame = page.frame_locator(".split-sheet-frame")
        expect(frame.locator("h1")).to_have_text("Latest payout audit")
        standalone = pane.get_by_role("link", name="Open standalone page ↗")
        self.assertTrue(standalone.evaluate("node => node.href").startswith(f"{self.origin}/operations/"))
        # The response column is one column while the inspector is open: the report link moves before the response.
        expect(card.locator(".ask-main .related-links a")).to_have_text(["Read report: Latest payout audit"])
        expect(card.locator(".ask-margin .related-links")).to_have_count(0)
        expect(card.locator(".related-links a")).to_have_count(1)
        link_box = card.locator(".ask-main .related-links a").bounding_box()
        form_box = card.locator(".ask-response").bounding_box()
        self.assertLess(link_box["y"] + link_box["height"], form_box["y"] + 1)
        # Opening the report from the ask is the report being read.
        page.wait_for_function(f"""async () => {{
            const review = await fetch("{self.origin}/api/review").then(response => response.json());
            return review.operations.some(operation => operation.latest === "{self.report}" && operation.unread === false);
        }}""")

        page.keyboard.press("Escape")
        expect(pane).to_be_hidden()
        expect(root).to_have_attribute("data-split-open", "false")
        expect(card.locator(".ask-margin .related-links a")).to_have_text(["Latest payout audit"])
        page.get_by_role("heading", name="Status", exact=True).click()
        page.keyboard.press("i")
        expect(pane).to_be_visible()
        expect(frame.locator("h1")).to_have_text("Latest payout audit")
        page.keyboard.press("Escape")
        expect(pane).to_be_hidden()

        # A delivery's ask opens the delivery.
        self.select(182)
        expect(card.locator(".inspect-toggle")).to_have_text("Full delivery↗i")
        card.locator(".inspect-toggle").click()
        expect(pane).to_be_visible()
        expect(frame.locator("h1")).to_have_text("Revised totals")
        expect(card.locator(".inspect-toggle")).to_have_text("Hide full delivery")
        # Stepping back while the inspector is open shows the previous ask's report in it.
        page.get_by_role("heading", name="Status", exact=True).click()
        page.keyboard.press("k")
        expect(card).to_contain_text("Approve the brief")
        expect(frame.locator("h1")).to_have_text("Latest payout audit")
        page.keyboard.press("Escape")
        expect(pane).to_be_hidden()

        # An ask that names nothing has no control and no pane, and `i` opens nothing.
        self.select(183)
        expect(card.locator(".inspect-toggle")).to_have_count(0)
        expect(card.locator(".related-links")).to_have_count(0)
        expect(pane).to_be_hidden()
        expect(root).to_have_attribute("data-split-open", "false")
        page.get_by_role("heading", name="Status", exact=True).click()
        page.keyboard.press("i")
        expect(pane).to_be_hidden()
        expect(page.locator("#review-error")).to_be_hidden()
        self.assertEqual(self.failures, [])

    def test_phone_ask_card_names_its_report_before_the_response_and_opens_it_in_place(self):
        self.populate()
        page = self.page
        page.emulate_media(reduced_motion="reduce")
        page.goto(self.origin + "/", wait_until="domcontentloaded", timeout=60_000)
        card, pane = self.card(), page.locator("#triage-split-pane")
        expect(card).to_contain_text("Approve the brief")
        toggle = card.locator(".inspect-toggle")
        expect(toggle).to_be_visible()
        expect(toggle).to_have_text("Full report↗i")               # the key hint is hidden by style on a phone
        expect(toggle.locator("kbd")).to_be_hidden()
        # The report link reads once, after the question and before the choices, never under the form.
        link = card.locator(".ask-main .related-links a")
        expect(link).to_have_text("Read report: Latest payout audit")
        expect(link).to_be_visible()
        expect(card.locator(".ask-margin .related-links")).to_have_count(0)
        expect(card.locator(".related-links a")).to_have_count(1)
        link_box, meta_box = link.bounding_box(), card.locator(".row-meta").bounding_box()
        form_box = card.locator(".ask-response").bounding_box()
        self.assertGreater(link_box["y"], meta_box["y"] + meta_box["height"] - 1)
        self.assertLess(link_box["y"] + link_box["height"], form_box["y"] + 1)
        self.assertGreaterEqual(link_box["height"], 44, "a touch target")
        self.assertTrue(link.evaluate("""node => {
            const rect = node.getBoundingClientRect();
            return node.contains(document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2));
        }"""), "nothing covers the link")
        self.fits()

        # On a phone the report replaces the sheet, and Close report brings the sheet back as it was.
        toggle.click()
        expect(pane).to_be_visible()
        expect(card).to_be_hidden()
        frame = page.frame_locator(".split-sheet-frame")
        expect(frame.locator("h1")).to_have_text("Latest payout audit")
        pane.locator(".split-close-btn").click()
        expect(pane).to_be_hidden()
        expect(card).to_be_visible()
        expect(card.locator(".inspect-toggle")).to_have_text("Full report↗i")

        link.click()
        expect(page).to_have_url(f"{self.origin}/reports/{self.report}")
        expect(page.locator("h1")).to_have_text("Latest payout audit")
        self.assertEqual(self.failures, [])
