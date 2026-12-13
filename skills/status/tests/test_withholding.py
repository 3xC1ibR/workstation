"""Publication, attention queues, responses and notification delivery for held work."""
from datetime import datetime, timedelta, timezone
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from test_review_page import SCRIPTS, Workspace, report
from test_response_model import DECISION, delivery, reading
from item_marks import Withholds, ask_version, withhold_record
from ribbon_field_asks import AskReader
from status_notifications import StatusNotificationMonitor
from status_store import StatusError

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None

REASON = "Ready for the afternoon review."


def ask(identifier=71, **fields):
    return {"id": identifier, "status": "open", "kind": "approval", "title": "Approve the budget revision",
            "detail": "The revision reconciles the new forecast.", "blocking": True,
            "resolutions": ["approved", "declined", "dismissed"], "session_id": "budget",
            "thread_link": "agentcoord://thread/budget", "created_at": datetime.now(timezone.utc).isoformat(), **fields}


class WithholdingFixture(Workspace):
    def setUp(self):
        super().setUp()
        self.holds = Withholds(self.root)
        self.open_asks, self.closed_asks, self.resolutions = [], [], []
        self.reader = AskReader(lambda: {"available": True, "reason": None, "asks": list(self.open_asks),
                                        "history": list(self.closed_asks)})

    def hold_ask(self):
        entry = ask()
        self.open_asks.append(entry)
        self.holds.withhold("ask", entry["id"], reason=REASON, version=ask_version(entry))
        return entry

    def resolve(self, identifier, body, *, snooze=False):
        index = next(index for index, entry in enumerate(self.open_asks) if entry["id"] == identifier)
        entry = self.open_asks.pop(index)
        self.resolutions.append(body)
        self.closed_asks.append({**entry, "status": "snoozed" if snooze else "resolved",
                                 "resolution": body.get("resolution")})
        return {"id": identifier, "status": self.closed_asks[-1]["status"]}

    def review(self):
        code, _, body = self.request("/api/review")
        self.assertEqual(code, 200, body)
        return json.loads(body)

    def cli(self, script, *arguments, ask_listing=(), check=True):
        # A subprocess-level fixture for Ribbon Field reads. It cannot contact the user's app.
        fixture = self.root / "ask-listing"
        fixture.write_text("#!/bin/sh\ncat " + str(self.root / "asks.json") + "\n")
        fixture.chmod(0o700)
        (self.root / "asks.json").write_text(json.dumps(ask_listing))
        return subprocess.run([sys.executable, str(SCRIPTS / script), *map(str, arguments)],
                              env={**os.environ, "AGENT_STATUS_INBOX": str(self.root), "AGENT_COORD_CLI": str(fixture)},
                              capture_output=True, text=True, check=check)


class WithholdingTests(WithholdingFixture):
    def test_cli_publishes_holds_lists_and_releases_all_three_kinds(self):
        until = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()
        report_path, delivery_path = self.root / "report.json", self.root / "delivery.json"
        report_path.write_text(json.dumps(report()))
        delivery_path.write_text(json.dumps(reading()))
        report_result = self.cli("build_status.py", report_path, "--output", self.root / "report.html",
                                 "--operation", "monthly-report", "--withhold", REASON, "--withhold-until", until, "--force")
        report_id = report_result.stdout.split("Status inbox receipt: ")[1].splitlines()[0]
        delivery_result = self.cli("publish_delivery.py", delivery_path, "--key", "tone-study",
                                   "--withhold", REASON, "--withhold-until", until, "--force")
        delivery_id = json.loads(delivery_result.stdout)["delivery"]
        listing = [ask(question="Approve the budget revision", thread_id="budget")]
        self.cli("withhold_item.py", "--ask", 71, "--reason", REASON, "--until", until, ask_listing=listing)
        result = json.loads(self.cli("withhold_item.py", "--list", ask_listing=listing).stdout)
        self.assertTrue(result["asks_available"])
        self.assertEqual({item["id"] for item in result["withheld"]}, {report_id, delivery_id, 71})
        for item in result["withheld"]:
            self.assertEqual(item["withheld"]["reason"], REASON)
            self.assertEqual(item["withheld"]["until"], until)
        for flag, name in (("--operation", report_id), ("--delivery", "tone-study"), ("--ask", 71)):
            receipt = json.loads(self.cli("withhold_item.py", flag, name, "--release", ask_listing=listing).stdout)
            self.assertIsNone(receipt["withheld"])
        self.assertEqual(json.loads(self.cli("withhold_item.py", "--list", ask_listing=listing).stdout)["withheld"], [])
        self.assertIsNotNone(json.loads(self.cli("withhold_item.py", "--operation", "monthly-report", "--reason", REASON).stdout)["withheld"])
        self.assertIsNotNone(json.loads(self.cli("withhold_item.py", "--delivery", delivery_id, "--reason", REASON).stdout)["withheld"])
        bad = self.cli("withhold_item.py", "--operation", "monthly-report", "--reason", REASON,
                       "--until", "2026-12-13T10:00:00", check=False)
        self.assertEqual(bad.returncode, 2)
        self.assertIn("timezone-aware", bad.stderr)

    def test_hold_is_version_specific_and_expiry_returns_to_normal_placement(self):
        now = datetime.now(timezone.utc)
        authored = report("Version one", decisions=[DECISION])
        first = self.register(authored, operation="prompt", withhold=withhold_record(REASON))
        second = self.register(report("Version two", decisions=[DECISION]), operation="prompt")
        self.assertIsNone(self.reports._named_operation(first)["withheld"])
        self.assertIsNotNone(self.holds.current("operation", first, initial=self.reports._manifest(first)["initial_withhold"]))
        self.assertEqual(self.reports._named_operation(first)["latest"], second)
        delivered = self.publish(reading(), key="study", withhold=withhold_record(REASON))
        newer = self.publish(reading(summary="Revised method."), key="study")
        self.assertIsNone(self.deliveries.version(delivered)["withheld"])
        self.assertIsNone(self.deliveries.version(newer)["withheld"])
        for kind, identifier, version in (("operation", second, second), ("delivery", newer, newer), ("ask", 71, "ask-version")):
            with self.subTest(kind=kind):
                self.holds.withhold(kind, identifier, version=version, reason=REASON, until=(now + timedelta(hours=1)).isoformat())
                self.assertIsNotNone(self.holds.current(kind, identifier, version=version, now=now))
                self.assertIsNone(self.holds.current(kind, identifier, version=version, now=now + timedelta(hours=1)))
        expired = withhold_record(REASON, now.isoformat(), now=now - timedelta(hours=1))
        latest = self.register(report("Version three", decisions=[DECISION]), operation="prompt", withhold=expired)
        self.assertIsNone(self.reports._named_operation(latest)["withheld"])
        self.assertEqual(self.reports._named_operation(latest)["place"], "needs_response")

    def test_owner_return_date_bounds_an_earlier_hold_without_changing_saved_state(self):
        now = datetime.now(timezone.utc)
        deadline = now + timedelta(hours=1)
        operation = self.register(report(decisions=[DECISION]), operation="return-operation")
        delivery_id = self.publish(delivery(), key="return-delivery")
        responses = [self.reports.triage(operation, "snooze", snooze_until=deadline.isoformat())["triage"],
                     self.deliveries.respond(delivery_id, "snooze", snooze_until=deadline.isoformat())["response"]]
        for kind, identifier in (("operation", operation), ("delivery", delivery_id), ("ask", 71)):
            self.holds.withhold(kind, identifier, reason=REASON)
            self.assertEqual(self.holds.current(kind, identifier, return_at=deadline.isoformat())["until"], deadline.isoformat())
            self.assertIsNone(self.holds.current(kind, identifier, return_at=deadline.isoformat(), now=deadline))
            self.assertIsNone(self.holds.record(kind, identifier)["until"])
        self.assertEqual(self.reports._named_operation(operation)["withheld"]["until"], deadline.isoformat())
        self.assertEqual(self.deliveries.record(delivery_id)["withheld"]["until"], deadline.isoformat())
        with patch("item_marks.datetime", wraps=datetime) as held_clock, patch("status_store.datetime", wraps=datetime) as report_clock, patch("triage_metadata.datetime", wraps=datetime) as response_clock:
            for clock in (held_clock, report_clock, response_clock):
                clock.now.return_value = deadline + timedelta(seconds=1)
            for item in (self.reports._named_operation(operation), self.deliveries.record(delivery_id)):
                self.assertIsNone(item["withheld"])
                self.assertEqual(item["place"], "needs_response")
        self.assertEqual(self.reports._raw_triage(self.reports._named_operation(operation)["id"]), responses[0])
        self.assertEqual(self.deliveries.state(self.deliveries.record(delivery_id)["series"])["response"], responses[1])
        later = deadline + timedelta(hours=1)
        with patch("item_marks.datetime", wraps=datetime) as clock:
            clock.now.return_value = later
            self.holds.withhold("ask", 72, reason="A new hold after the original return.")
            self.assertIsNotNone(self.holds.current("ask", 72, return_at=deadline.isoformat(), now=later))

    def test_legacy_later_return_date_also_bounds_a_hold(self):
        delivery_id = self.publish(delivery(), key="legacy-return")
        deferred = self.deliveries.respond(delivery_id, "later")
        deadline = deferred["response"]["snooze_until"]
        self.holds.withhold("delivery", delivery_id, reason=REASON)
        self.assertEqual(self.deliveries.record(delivery_id)["withheld"]["until"], deadline)
        # Legacy Later on an item with no ask means Saved, without a return date.
        reading_id = self.publish(reading(), key="saved-reading")
        self.deliveries.respond(reading_id, "later")
        self.holds.withhold("delivery", reading_id, reason=REASON)
        self.assertIsNone(self.deliveries.record(reading_id)["withheld"]["until"])

    def test_review_partitions_work_and_release_requires_the_owner_session(self):
        entry = self.hold_ask()
        first = self.register(report("Open work", needs_you=[{"action": "Review", "ask": str(entry["id"])}],
                                     state={"level": "on_track", "label": "On schedule."}))
        ongoing = self.register(report("Withheld work", state={"level": "blocked", "label": "Waiting."}),
                                operation="blocked", withhold=withhold_record(REASON))
        delivery_id = self.publish(reading(), withhold=withhold_record(REASON))
        self.serve(ask_reader=self.reader)
        review = self.review()
        self.assertEqual(review["asks"]["asks"], [])
        self.assertEqual(review["operations"][0]["latest"], first)
        self.assertEqual((review["operations"][0]["open_asks"], review["operations"][0]["ask_count"]), ([], 0))
        self.assertEqual(review["deliveries"], [])
        for kind, field, identifier in (("operations", "latest", ongoing), ("deliveries", "id", delivery_id), ("asks", "id", 71)):
            self.assertEqual(review["withheld"][kind][0][field], identifier)
            self.assertEqual(review["withheld"][kind][0]["withheld"]["reason"], REASON)
        for kind, identifier in (("operation", ongoing), ("delivery", delivery_id), ("ask", 71)):
            body = {"kind": kind, "id": identifier}
            self.assertEqual(self.request("/api/withhold-release", body, headers={"X-Status-Token": ""})[0], 403)
            self.assertEqual(self.request("/api/withhold-release", body)[0], 200)
        review = self.review()
        self.assertEqual(review["withheld"], {"operations": [], "deliveries": [], "asks": []})
        self.assertIn("ongoing", {entry["place"] for entry in review["operations"]})
        self.assertEqual(review["deliveries"][0]["place"], "unread_report")
        self.assertEqual(review["asks"]["asks"][0]["id"], 71)

    def test_response_outcomes_clear_holds_even_after_reopening(self):
        self.hold_ask()
        operation = self.register(report(decisions=[DECISION]), withhold=withhold_record(REASON))
        delivery_id = self.publish(delivery(), withhold=withhold_record(REASON))
        def failed():
            raise StatusError("Delivery failed")

        with self.assertRaises(StatusError):
            self.reports.triage(operation, "accept", deliver=failed)
        self.assertIsNotNone(self.reports._named_operation(operation)["withheld"])
        self.serve(ask_reader=self.reader, ask_resolver=self.resolve)
        for path, body in (("/api/operation-triage", {"id": operation, "action": "accept"}),
                           ("/api/delivery-response", {"id": delivery_id, "action": "dismiss", "reason": "noted"}),
                           ("/api/ask-resolution", {"id": 71, "body": {"resolution": "approved"}})):
            code, _, payload = self.request(path, body)
            self.assertEqual(code, 200, payload)
        self.assertEqual(self.review()["withheld"], {"operations": [], "deliveries": [], "asks": []})
        self.assertIsNone(self.reports.triage(operation, "reopen")["withheld"])
        self.assertIsNone(self.deliveries.respond(delivery_id, "reopen")["withheld"])
        self.assertEqual(self.holds.record("ask", 71, version=ask_version(self.closed_asks[0]))["state"], "resolved")

    def test_withholding_and_releasing_preserve_all_three_user_snoozes(self):
        events = []
        monitor = StatusNotificationMonitor(self.root, "https://status.example", self.reader, lambda *a, **k: events.append(k))
        monitor.path = self.root / "notification_ledger.json"
        monitor.scan()
        deferred_until = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        operation = self.register(report(decisions=[DECISION]), operation="deferred-operation")
        delivery_id = self.publish(delivery(), key="deferred-delivery")
        original_report_response = self.reports.triage(operation, "snooze", snooze_until=deferred_until)["triage"]
        original_delivery_response = self.deliveries.respond(delivery_id, "snooze", snooze_until=deferred_until)["response"]
        snoozed = ask(status="snoozed", snoozed_until=deferred_until, question="Approve the budget revision", thread_id="budget")
        self.closed_asks.append(snoozed)
        self.reader.invalidate()
        listing = [{**snoozed, "status": "open", "snoozed": True}]
        for flag, name in (("--operation", "deferred-operation"), ("--delivery", "deferred-delivery"), ("--ask", 71)):
            result = self.cli("withhold_item.py", flag, name, "--reason", REASON, ask_listing=listing)
            self.assertEqual(json.loads(result.stdout)["withheld"]["reason"], REASON)
        monitor.scan()
        self.assertEqual(events, [])
        self.assertEqual(len(json.loads(self.cli("withhold_item.py", "--list", ask_listing=listing).stdout)["withheld"]), 3)
        self.serve(ask_reader=self.reader)
        held = self.review()["withheld"]
        self.assertEqual(held["operations"][0]["triage"], original_report_response)
        self.assertEqual(held["deliveries"][0]["response"], original_delivery_response)
        self.assertEqual(held["asks"][0]["snoozed_until"], deferred_until)
        self.cli("withhold_item.py", "--delivery", "deferred-delivery", "--release", ask_listing=listing)
        for kind, identifier in (("operation", operation), ("ask", 71)):
            code, _, payload = self.request("/api/withhold-release", {"kind": kind, "id": identifier})
            self.assertEqual(code, 200, payload)
        review = self.review()
        self.assertEqual(review["withheld"], {"operations": [], "deliveries": [], "asks": []})
        self.assertEqual((review["operations"][0]["place"], review["operations"][0]["triage"]),
                         ("not_now", original_report_response))
        self.assertEqual((review["deliveries"][0]["place"], review["deliveries"][0]["response"]),
                         ("not_now", original_delivery_response))
        self.assertEqual(review["asks"]["asks"], [])
        self.assertEqual(self.closed_asks, [snoozed])
        monitor.scan()
        self.assertEqual(events, [])

    def test_notifications_wait_for_release_and_expiry_and_do_not_repeat(self):
        now = datetime.now(timezone.utc)
        events = []
        monitor = StatusNotificationMonitor(self.root, "https://status.example", self.reader,
                                            lambda *args, **kwargs: events.append(kwargs["idempotency_key"]))
        monitor.path = self.root / "notification_ledger.json"
        monitor.scan()
        operation = self.register(report(), withhold=withhold_record(REASON))
        expiry = (now + timedelta(hours=1)).isoformat()
        delivery_id = self.publish(reading(), withhold=withhold_record(REASON, expiry))
        entry = self.hold_ask()
        self.reader.invalidate()
        monitor.scan()
        self.assertEqual(events, [])
        self.holds.clear("operation", operation, initial=self.reports._manifest(operation)["initial_withhold"])
        self.holds.clear("ask", entry["id"], version=ask_version(entry))
        monitor.scan()
        self.assertEqual(set(events), {f"status:report:{operation}:1", "status:ask:71"})
        with patch("status_notifications.datetime", wraps=datetime) as clock:
            clock.now.return_value = now + timedelta(hours=1)
            monitor.scan()
            monitor.scan()
        self.assertEqual(events.count(f"status:report:{delivery_id}:1"), 1)
        self.assertEqual(len(events), 3)

    def test_notifications_release_earlier_holds_on_the_owner_return_date(self):
        events = []
        monitor = StatusNotificationMonitor(self.root, "https://status.example", self.reader,
                                            lambda *args, **kwargs: events.append(kwargs["idempotency_key"]))
        monitor.path = self.root / "notification_ledger.json"
        monitor.scan()
        deadline = datetime.now(timezone.utc) + timedelta(hours=1)
        operation = self.register(report(decisions=[DECISION]), operation="return-operation")
        delivery_id = self.publish(delivery(), key="return-delivery")
        self.reports.triage(operation, "snooze", snooze_until=deadline.isoformat())
        self.deliveries.respond(delivery_id, "snooze", snooze_until=deadline.isoformat())
        self.holds.withhold("operation", operation, reason=REASON)
        self.holds.withhold("delivery", delivery_id, reason=REASON)
        entry = self.hold_ask()
        entry["snoozed_until"] = deadline.isoformat()
        self.reader.invalidate()
        monitor.scan()
        self.assertEqual(events, [])
        with patch("status_notifications.datetime", wraps=datetime) as notice_clock, patch("status_store.datetime", wraps=datetime) as report_clock, patch("triage_metadata.datetime", wraps=datetime) as response_clock, patch("item_marks.datetime", wraps=datetime) as hold_clock:
            for clock in (notice_clock, report_clock, response_clock, hold_clock):
                clock.now.return_value = deadline + timedelta(seconds=1)
            monitor.scan()
            monitor.scan()
        self.assertEqual(set(events), {f"status:report:{operation}:1", f"status:report:{delivery_id}:1", "status:ask:71"})
        self.assertEqual(len(events), 3)

    def test_invalid_held_delivery_does_not_block_other_notifications(self):
        events = []
        monitor = StatusNotificationMonitor(self.root, "https://status.example", self.reader,
                                            lambda *args, **kwargs: events.append(kwargs["idempotency_key"]))
        monitor.path = self.root / "notification_ledger.json"
        monitor.scan()
        invalid = self.publish(delivery(), key="invalid-held-delivery")
        self.holds.withhold("delivery", invalid, reason=REASON)
        series = self.deliveries.record(invalid)["series"]
        (self.root / "delivery-state").mkdir(exist_ok=True)
        (self.root / "delivery-state" / (series + ".json")).write_text('{"response": "unreadable"}')
        operation = self.register(report(), operation="unrelated-operation")
        self.open_asks.append(ask())
        self.reader.invalidate()
        monitor.scan()
        self.assertEqual(set(events), {f"status:report:{operation}:1", "status:ask:71"})

    def test_notifications_skip_superseded_and_answered_holds(self):
        events = []
        monitor = StatusNotificationMonitor(self.root, "https://status.example", self.reader, lambda *a, **k: events.append(k))
        monitor.path = self.root / "notification_ledger.json"
        monitor.scan()
        first = self.register(report(), withhold=withhold_record(REASON), operation="tracking")
        second = self.register(report("Updated findings"), operation="tracking")
        self.holds.clear("operation", first, initial=self.reports._manifest(first)["initial_withhold"])
        delivery_id = self.publish(delivery(), withhold=withhold_record(REASON))
        self.deliveries.respond(delivery_id, "accept", choice="recommended_default")
        entry = self.hold_ask()
        self.resolve(entry["id"], {"resolution": "approved"})
        self.reader.invalidate()
        monitor.scan()
        self.assertEqual([event["idempotency_key"] for event in events], [f"status:report:{second}:2"])
        self.assertEqual(self.holds.record("ask", entry["id"], version=ask_version(entry))["state"], "resolved")


@unittest.skipUnless(sync_playwright, "Install Playwright and Chromium to run browser tests")
class WithholdingBrowserTests(WithholdingFixture):
    def test_all_finds_withheld_work_without_increasing_triage_counts(self):
        self.register(report(title="Active decision", decisions=[DECISION]), operation="active")
        self.register(report(title="Held report"), operation="held", withhold=withhold_record(REASON))
        self.publish(reading(title="Held delivery"), withhold=withhold_record(REASON))
        self.hold_ask()
        self.serve(ask_reader=self.reader)
        with sync_playwright() as driver, driver.chromium.launch() as browser:
            for width in (390, 1440):
                with self.subTest(width=width):
                    page = browser.new_page(viewport={"width": width, "height": 900})
                    origin = f"http://127.0.0.1:{self.port}"
                    for view in ("open", "all"):
                        page.goto(origin + "/?mode=all&view=" + view)
                        expect(page.locator("#mode-triage-count")).to_have_text("1")
                        for title in ("Held report", "Held delivery", "Approve the budget revision"):
                            expect(page.locator("#mode-all").get_by_text(title, exact=True)).to_be_visible()
                        self.assertEqual(page.locator("#mode-all .metadata-tokens").get_by_text("Withheld", exact=False).count(), 3)
                        page.locator("#review-search").fill("Held delivery")
                        expect(page.locator("#mode-all").get_by_text("Held delivery", exact=True)).to_be_visible()
                    page.close()

    def test_not_now_is_collapsed_in_all_and_returns_there_after_release(self):
        deferred_until = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        identifier = self.register(report(title="Deferred decision", decisions=[DECISION]))
        self.reports.triage(identifier, "snooze", snooze_until=deferred_until)
        self.serve(ask_reader=self.reader)
        with sync_playwright() as driver, driver.chromium.launch() as browser:
            page = browser.new_page(viewport={"width": 390, "height": 844}, reduced_motion="reduce")
            origin = f"http://127.0.0.1:{self.port}"
            page.goto(origin)
            card = page.locator("#triage-card-host")
            expect(card).to_contain_text("Nothing needs a response.")
            page.goto(origin + "/?mode=all")
            shelf = page.locator("#not-now details")
            expect(shelf).to_be_visible()
            expect(shelf).not_to_have_attribute("open", "")
            expect(shelf.locator(".rows")).not_to_be_visible()
            self.holds.withhold("operation", identifier, reason=REASON)
            page.goto(origin)
            scope = page.get_by_role("combobox", name="Queue")
            expect(scope.locator("option[value=withheld]")).to_have_text("Withheld (1)")
            scope.select_option("withheld")
            expect(card).to_contain_text("Not now until")
            expect(card.get_by_role("button", name="Approve", exact=True)).to_be_enabled()
            card.get_by_role("button", name="Release now", exact=True).click()
            expect(card).to_contain_text("Nothing is withheld.")
            page.goto(origin + "/?mode=all")
            expect(shelf).to_be_visible()
            expect(shelf.locator(".rows")).not_to_be_visible()
            shelf.locator("summary").click()
            expect(shelf.get_by_text("Deferred decision")).to_be_visible()

    def test_phone_card_actions(self):
        with sync_playwright() as driver, driver.chromium.launch() as browser:
            self.check_queue(browser, 390)

    def test_desktop_card_actions(self):
        with sync_playwright() as driver, driver.chromium.launch() as browser:
            self.check_queue(browser, 1440)

    def check_queue(self, browser, width):
        self.register(report("Urgent work", title="Active review", decisions=[DECISION]), operation="active")
        operation = self.register(report(title="Held operation", decisions=[DECISION]), operation="held",
                                  withhold=withhold_record(REASON))
        delivery_id = self.publish(reading(title="Held delivery"), withhold=withhold_record(REASON))
        self.hold_ask()
        self.serve(ask_reader=self.reader, ask_resolver=self.resolve)
        page = browser.new_page(viewport={"width": width, "height": 900}, reduced_motion="reduce")
        page.goto(f"http://127.0.0.1:{self.port}/")
        card = page.locator("#triage-card-host")
        scope = page.get_by_role("combobox", name="Queue")
        expect(card).to_contain_text("Active review")
        expect(page.locator("#mode-triage-count")).to_have_text("1")
        expect(scope.locator("option[value=reports]")).to_have_text("Reports to read · 0")
        expect(scope.locator("option[value=withheld]")).to_have_text("Withheld (3)")
        scope.select_option("withheld")
        expect(card).to_contain_text("Approve the budget revision")
        expect(card).to_contain_text(REASON)
        expect(card.get_by_role("button", name="Release now", exact=True)).to_be_enabled()
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        card.get_by_role("button", name="Approve", exact=True).click()
        expect(card).to_contain_text("Held delivery")
        card.get_by_role("button", name="Full report").click()
        expect(page.locator("#triage-split-pane iframe")).to_be_visible()
        page.get_by_role("button", name="Close report").click()
        card.get_by_role("button", name="Release now", exact=True).click()
        expect(card).to_contain_text("Held operation")
        card.get_by_role("button", name="Approve", exact=False).click()
        expect(card).to_contain_text("Nothing is withheld.")
        self.assertEqual(self.reports._named_operation(operation)["triage"]["type"], "accepted")
        self.assertIsNone(self.deliveries.version(delivery_id)["withheld"])
        self.assertEqual(self.resolutions, [{"resolution": "approved"}])
        card.get_by_role("button", name="Back to triage").click()
        expect(card).to_contain_text("Active review")
        expect(scope.locator("option[value=withheld]")).to_have_count(0)


if __name__ == "__main__":
    unittest.main()
