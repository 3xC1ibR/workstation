"""Exercise queue position through real browser actions and asynchronous review reloads."""
import os
from pathlib import Path
import unittest

import test_response_browser as browser_tests


@unittest.skipUnless(browser_tests.sync_playwright, "Playwright is required for browser verification")
class TriagePositionBrowserTests(unittest.TestCase):
    setUp = browser_tests.ReviewPageBrowserTests.setUp
    reply = browser_tests.ReviewPageBrowserTests.reply
    message = browser_tests.ReviewPageBrowserTests.message

    def resolve(self, ask_id, body, *, snooze=False):
        result = browser_tests.ReviewPageBrowserTests.resolve(self, ask_id, body, snooze=snooze)
        self.asks[:] = [ask for ask in self.asks if ask["id"] != ask_id]
        return result

    def populate(self, kind, count=7):
        self.asks.clear()
        identifiers = []
        for index in range(count):
            title = f"Review item {index + 1}"
            if kind == "ask":
                self.asks.append({
                    "id": index + 1, "session_id": "thread-review", "kind": "approval", "title": title,
                    "detail": "Review the release evidence.", "options": [], "blocking": False,
                    "resolutions": ["approved", "declined", "dismissed"],
                    "created_at": f"2026-12-08T10:{index:02d}:00+00:00", "thread_title": "Release review",
                    "thread_link": "agentcoord://thread/thread-review",
                })
            elif kind == "delivery":
                identifiers.append(browser_tests.publish_delivery({
                    "title": title, "summary": "Release evidence is ready.", "work_type": "staff_work",
                    "domain": "infra", "recommended_default": "Proceed with the release.",
                    "decision": {"question": "Proceed?", "options": ["Wait for more evidence"]},
                    "reversibility": "reversible", "confidence": "high",
                }, workspace="/project", thread_id="thread-review", root=self.root))
            else:
                document = {**browser_tests.document(), "title": title, "work_type": "staff_work", "domain": "infra",
                            "decisions": [{"question": "Proceed?", "recommendation": "Proceed with the release.",
                                           "why": "Verification passed.",
                                           "options": [{"label": "Proceed with the release.", "recommended": True},
                                                       {"label": "Wait for more evidence"}]}]}
                identifiers.append(browser_tests.register(document, browser_tests.render(document), workspace="/project",
                                                         operation=f"review-{index}", thread_id="thread-review", root=self.root))
        return identifiers

    def open_queue(self, width=1280):
        self.page.set_viewport_size({"width": width, "height": 900})
        self.page.emulate_media(color_scheme="light" if width == 390 else "dark")
        self.page.goto(self.origin + "/")
        browser_tests.expect(self.page.locator(".triage-rail-item")).to_have_count(7)
        return self.page.locator(".triage-rail-item").evaluate_all("rows => rows.map(row => row.dataset.key)")

    def select(self, index):
        # Keyboard navigation also exercises the rail-independent phone route.
        self.page.get_by_role("heading", name="Status", exact=True).click()
        for _ in range(index):
            self.page.keyboard.press("j")
        browser_tests.expect(self.page.locator(".triage-position")).to_have_text(f"{index + 1} of 7")

    def assert_position(self, key, position, count):
        browser_tests.expect(self.page.locator(".triage-position")).to_have_text(f"{position} of {count}")
        browser_tests.expect(self.page.locator('.triage-rail-item.is-active')).to_have_attribute("data-key", key)
        browser_tests.expect(self.page.locator("#review-error")).to_be_hidden()
        self.assertEqual(self.failures, [])

    def refresh(self):
        with self.page.expect_response(lambda response: "/api/review" in response.url):
            self.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")

    def close(self, reason="unwanted"):
        """Close the item in hand with one of the four reasons."""
        card = self.page.locator("#triage-card-host")
        card.locator('details[data-menu="close"] summary').click()
        card.locator(f'details[data-menu="close"] button[data-reason="{reason}"]').click()

    def capture(self, label):
        directory = os.environ.get("TRIAGE_POSITION_ARTIFACTS")
        if directory:
            Path(directory).mkdir(parents=True, exist_ok=True)
            self.page.screenshot(path=str(Path(directory) / f"{label}.png"), full_page=True, animations="disabled")

    def test_ask_resolution_keeps_fifth_position(self):
        self.populate("ask")
        keys = self.open_queue()
        self.select(4)
        self.capture("ask-fifth-before")
        self.page.locator("#triage-card-host").get_by_role("button", name="Approve", exact=True).click()
        self.assert_position(keys[5], 5, 6)
        self.refresh()
        self.assert_position(keys[5], 5, 6)
        self.capture("ask-fifth-after")

    def test_ask_dismiss_not_now_and_answer_keep_position(self):
        self.populate("ask")
        for width, action in ((390, "Dismiss"), (1280, "Not now"), (390, "Send")):
            with self.subTest(width=width, action=action):
                keys = self.open_queue(width)
                self.select(4)
                card = self.page.locator("#triage-card-host")
                if action == "Not now":
                    menu = card.locator(".ask-snooze summary")
                    browser_tests.expect(menu).to_have_text("Not now")
                    menu.click()
                    card.get_by_role("button", name="Until tomorrow, 9 AM", exact=True).click()
                elif action == "Send":
                    card.locator("textarea").fill("Proceed after the next verification.")
                    card.get_by_role("button", name="Send", exact=True).click()
                else:
                    card.get_by_role("button", name=action, exact=True).click()
                self.assert_position(keys[5], 5, 6)
                self.asks[:] = []
                self.populate("ask")
                if action == "Not now":
                    # The final scenario uses an answer-bearing ask.
                    for ask in self.asks:
                        ask.update(kind="decision", options=["Proceed", "Wait"], resolutions=["answered", "dismissed"])

    def test_delivery_and_operation_actions_keep_fifth_position(self):
        for kind in ("delivery", "operation"):
            self.populate(kind)
        deliveries, reports = browser_tests.Deliveries(self.root), browser_tests.StatusReports(self.root)
        # Each action, what the store records for it, and whether it is sent to the agent's conversation.
        actions = (("Approve", "accepted", True), ("Reply", "waiting", True), ("Not now", "snoozed", False),
                   ("Close: noted", "absorbed", False), ("Close: unwanted", "dismissed", False))
        for width in (390, 1280):
            for kind in ("delivery", "operation"):
                for action, stored, sent in actions:
                    with self.subTest(width=width, kind=kind, action=action):
                        self.page.goto(self.origin + "/")
                        # Keep the real action APIs while selecting one packet kind for this queue.
                        with self.page.expect_response(lambda response: "/api/review" in response.url):
                            self.page.route("**/api/review*", lambda route: self.review_kind(route, kind))
                            self.page.reload()
                        self.page.set_viewport_size({"width": width, "height": 900})
                        browser_tests.expect(self.page.locator(".triage-rail-item")).to_have_count(7)
                        keys = self.page.locator(".triage-rail-item").evaluate_all("rows => rows.map(row => row.dataset.key)")
                        self.assertEqual(len(keys), 7)
                        self.select(4)
                        card, told = self.page.locator("#triage-card-host"), len(self.messages)
                        if action == "Not now":
                            card.locator('details[data-menu="not-now"] summary').click()
                            card.get_by_role("button", name="Tomorrow", exact=True).click()
                        elif action.startswith("Close"):
                            self.close(action.split(": ")[1])
                        else:
                            if action == "Reply":
                                card.locator(".response-note").fill("Add the deployment verification.")
                            card.get_by_role("button", name=action, exact=True).click()
                        self.assert_position(keys[5], 5, 6)
                        identifier = keys[4].split("-", 1)[1]
                        record = deliveries.record(identifier) if kind == "delivery" else reports.operation(identifier)
                        response = record["response"] if kind == "delivery" else record["triage"]
                        self.assertEqual(response["type"], stored)
                        self.assertEqual(len(self.messages) - told, 1 if sent else 0)
                        if sent:
                            # A response the agent has been sent offers no Undo: reopening here would not take the message back.
                            browser_tests.expect(self.page.locator("#review-notice")).to_contain_text("sent to")
                            browser_tests.expect(self.page.locator("#review-undo")).to_be_hidden()
                            self.assertTrue(response.get("notified_at"))
                            self.assertEqual(self.messages[-1][0], "thread-review")
                            if kind == "delivery":
                                deliveries.respond(record["id"], "reopen")
                            else:
                                reports.triage(record["latest"], "reopen")
                        else:
                            self.assertIsNone(response.get("notified_at"))
                            self.page.locator("#review-undo").click()
                            browser_tests.expect(self.page.locator(".triage-position")).to_contain_text("of 7")
                            browser_tests.expect(self.page.locator('.triage-rail-item.is-active')).to_have_attribute("data-key", keys[4])
                        self.page.unroute("**/api/review*")

    def review_kind(self, route, kind):
        response = route.fetch()
        payload = response.json()
        if kind != "operation":
            payload["operations"] = []
        if kind != "delivery":
            payload["deliveries"] = []
        if kind != "ask":
            payload["asks"]["asks"] = []
        route.fulfill(response=response, json=payload)

    def test_final_item_selects_previous_and_single_item_clears(self):
        for kind in ("ask", "delivery", "operation"):
            with self.subTest(kind=kind):
                if kind != "ask":
                    # Each scenario gets an isolated inbox through a filtered review response.
                    self.populate(kind)
                    self.page.route("**/api/review*", lambda route: self.review_kind(route, kind))
                else:
                    self.populate(kind)
                keys = self.open_queue(390)
                self.select(6)
                if kind == "ask":
                    self.page.locator("#triage-card-host").get_by_role("button", name="Dismiss", exact=True).click()
                else:
                    self.close()
                self.assert_position(keys[5], 6, 6)
                self.page.unroute("**/api/review*")
                self.asks.clear()
        # Filter a fresh ask queue to its sole item, then resolve it.
        self.populate("ask", 1)
        self.page.route("**/api/review*", lambda route: self.review_kind(route, "ask"))
        self.page.goto(self.origin + "/")
        self.page.locator("#triage-card-host").get_by_role("button", name="Dismiss", exact=True).click()
        browser_tests.expect(self.page.get_by_role("heading", name="Nothing needs a response.")).to_be_visible()

    def test_external_resolution_clamps_index_without_restarting(self):
        self.populate("ask")
        keys = self.open_queue(390)
        self.select(4)
        self.asks[:] = [ask for ask in self.asks if f'ask-{ask["id"]}' != keys[4]]
        self.refresh()
        self.assert_position(keys[5], 5, 6)
        self.page.keyboard.press("j")
        self.asks[:] = [ask for ask in self.asks if f'ask-{ask["id"]}' != keys[6]]
        self.refresh()
        self.assert_position(keys[5], 5, 5)

    def test_external_packet_resolution_replaces_a_focused_card(self):
        for kind in ("delivery", "operation"):
            self.populate(kind)
        for kind in ("delivery", "operation"):
            with self.subTest(kind=kind):
                self.page.route("**/api/review*", lambda route: self.review_kind(route, kind))
                keys = self.open_queue(390)
                self.select(4)
                self.page.locator(".response-note").fill("Keep this draft while the item is open.")
                listing = self.page.request.get(self.origin + "/api/review").json()
                if kind == "delivery":
                    item = next(item for item in listing["deliveries"] if "delivery-" + item["series"] == keys[4])
                    browser_tests.Deliveries(self.root).respond(item["id"], "dismiss")
                else:
                    item = next(item for item in listing["operations"] if "operation-" + item["id"] == keys[4])
                    browser_tests.StatusReports(self.root).triage(item["latest"], "dismiss")
                self.refresh()
                self.assert_position(keys[5], 5, 6)
                title = self.page.locator(".triage-rail-item.is-active .triage-rail-title").text_content()
                browser_tests.expect(self.page.locator(".triage-card-title")).to_have_text(title)
                browser_tests.expect(self.page.locator(".response-note")).to_have_value("")
                self.page.unroute("**/api/review*")

    def test_late_action_response_preserves_subsequent_navigation(self):
        self.populate("delivery")
        keys = self.open_queue()
        self.select(4)
        requests = []
        self.page.route("**/api/delivery-response", lambda route: requests.append(route))
        self.close()
        browser_tests.wait_until(self.page, lambda: len(requests), lambda held: held >= 1)
        self.assertEqual(len(requests), 1)
        route = requests.pop()
        response = route.fetch()
        # The server has resolved the item; a review refresh arrives before its action response.
        self.refresh()
        self.assert_position(keys[5], 5, 6)
        self.page.keyboard.press("j")
        self.assert_position(keys[6], 6, 6)
        with self.page.expect_response(lambda response: "/api/review" in response.url):
            route.fulfill(response=response)
        self.assert_position(keys[6], 6, 6)

    def test_failed_resolution_retains_selection_and_note(self):
        # Playwright does not always intercept a request from a page that a service worker controls: about one run in
        # fourteen the close below reached the service instead of the 503. This page therefore has no worker.
        browser = self.page.context.browser
        self.page.close()
        self.page = browser.new_page(service_workers="block")
        self.populate("delivery")
        keys = self.open_queue(390)
        self.select(4)
        self.page.locator(".response-note").fill("Retain this instruction.")
        self.page.route("**/api/delivery-response", lambda route: route.fulfill(status=503, json={"error": "Resolution unavailable"}))
        self.close()
        browser_tests.expect(self.page.locator("#review-error")).to_have_text("Resolution unavailable")
        browser_tests.expect(self.page.locator(".triage-position")).to_have_text("5 of 7")
        browser_tests.expect(self.page.locator(".triage-rail-item.is-active")).to_have_attribute("data-key", keys[4])
        browser_tests.expect(self.page.locator(".response-note")).to_have_value("Retain this instruction.")

    def test_split_report_advances_and_hides_for_an_ask(self):
        self.populate("delivery")
        self.populate("ask", 1)
        self.asks[0]["session_id"] = "thread-alone"          # an ask that names no report; a linked ask keeps the inspector
        self.page.set_viewport_size({"width": 1440, "height": 900})
        self.page.goto(self.origin + "/")
        browser_tests.expect(self.page.locator(".triage-rail-item")).to_have_count(8)
        self.page.locator(".triage-rail-btn").nth(4).click()
        self.page.locator(".inspect-toggle").click()
        frame = self.page.locator("#triage-split-pane iframe")
        previous_source = frame.get_attribute("src")
        self.close()
        browser_tests.expect(self.page.locator(".triage-position")).to_have_text("5 of 7")
        browser_tests.expect(frame).not_to_have_attribute("src", previous_source)
        browser_tests.expect(self.page.locator("#triage-split-pane")).to_be_visible()
        self.page.get_by_role("heading", name="Status", exact=True).click()
        for _ in range(4):
            self.page.keyboard.press("k")
        browser_tests.expect(self.page.locator("#triage-split-pane")).to_be_hidden()
        successor = self.page.locator(".triage-rail-item").nth(1).get_attribute("data-key")
        self.page.locator("#triage-card-host").get_by_role("button", name="Approve", exact=True).click()
        # Opening the next report marks it read and can alter its priority; retain its identity through that refresh.
        browser_tests.expect(self.page.locator(".triage-position")).to_contain_text("of 6")
        browser_tests.expect(self.page.locator(".triage-rail-item.is-active")).to_have_attribute("data-key", successor)
        browser_tests.expect(self.page.locator("#triage-split-pane")).to_be_visible()
        title = self.page.locator(".triage-rail-item.is-active .triage-rail-title").text_content()
        browser_tests.expect(frame).to_have_attribute("title", "Full report: " + title)

    def test_search_scope_and_brief_restart_preserve_existing_selection_rules(self):
        self.populate("ask")
        keys = self.open_queue()
        self.select(4)
        scope = self.page.get_by_role("combobox", name="Queue", exact=True)
        browser_tests.expect(scope.locator("option")).to_have_text(["Needs a response · 7", "Reports to read · 0"])
        scope.select_option("reports")                       # an empty queue says so and keeps the way back
        browser_tests.expect(self.page.get_by_role("heading", name="No reports left to read.")).to_be_visible()
        scope.select_option("needs")
        self.assert_position(keys[4], 5, 7)                  # the item in hand is kept when it is still in the queue
        selected_title = self.page.locator(".triage-rail-item.is-active .triage-rail-title").text_content()
        search = self.page.locator("#review-search")
        search.fill(selected_title)
        self.assert_position(keys[4], 1, 1)
        search.fill("")
        self.assert_position(keys[4], 5, 7)
        search.fill("Review item 1")
        self.assert_position(keys[6], 1, 1)
        search.fill("")
        self.assert_position(keys[6], 7, 7)
        self.page.get_by_role("radio", name="Brief", exact=True).check()
        self.page.get_by_role("button", name="Triage 7 items →", exact=True).click()
        self.assert_position(keys[0], 1, 7)
        identifier = browser_tests.publish_delivery({
            "title": "Deployment evidence", "summary": "Verification passed.", "domain": "infra",
            "recommended_default": "Promote the verified build.",
        }, workspace="/project", root=self.root)
        self.refresh()
        self.page.get_by_role("radio", name="All", exact=True).check()
        self.page.get_by_role("combobox", name="Domain", exact=True).select_option("infra")
        self.page.get_by_role("radio", name="Triage", exact=False).check()
        self.assert_position("delivery-" + identifier, 1, 1)
        self.page.get_by_role("radio", name="All", exact=True).check()
        self.page.get_by_role("combobox", name="Domain", exact=True).select_option("")
        self.page.get_by_role("radio", name="Triage", exact=False).check()
        self.assert_position("delivery-" + identifier, 8, 8)
        # A delivery that asks nothing is a report to read: it joins the second queue and is never counted as waiting.
        report = browser_tests.publish_delivery({
            "title": "Deployment explorer", "summary": "An optional prototype.", "work_type": "prototype", "domain": "infra",
        }, workspace="/project", root=self.root)
        self.refresh()
        browser_tests.expect(self.page.locator("#mode-triage-count")).to_have_text("8")
        browser_tests.expect(scope.locator("option")).to_have_text(["Needs a response · 8", "Reports to read · 1"])
        scope.select_option("reports")
        self.assert_position("delivery-" + report, 1, 1)
        browser_tests.expect(self.page.locator("#triage-card-host .triage-card")).to_have_attribute("data-asks", "false")
        scope.select_option("needs")
        self.assert_position(keys[0], 1, 8)


if __name__ == "__main__":
    unittest.main()
