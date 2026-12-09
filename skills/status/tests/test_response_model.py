"""The response model: what an item asks, how long a response stands, where an item is placed, and the
marks, withdrawals, receipts and commands built on those rules."""
from datetime import datetime, timedelta, timezone
import http.client
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from build_status import render
import card_text
import delivery_store
from delivery_store import Deliveries
import interactive_documents
from register_status import register
from ribbon_field_asks import AskReader
from status_server import make_server
from status_store import StatusError, StatusReports
from triage_metadata import (ask_fingerprint, delivery_ask, extract_primary_decision, place_item, report_ask, saved_from_later,
                             standing_response)
from usage_events import UsageEvents, response_measures, summarize

NOW = datetime(2026, 12, 8, 18, 0, tzinfo=timezone.utc)
INTERACTIVE = "<!doctype html><html><body><h1>Plan</h1></body></html>"
DECISION = {"question": "Adopt the candid prompt?", "recommendation": "Adopt it for retro agents.", "why": "It ranked first.",
            "reversibility": "reversible", "confidence": "moderate",
            "options": [{"label": "Adopt for retro agents", "recommended": True}, {"label": "Keep the current prompt"}]}


def report(summary="First version.", **fields):
    return {"title": "Prompt evaluation", "subject": "lab", "generated_at": "2026-12-08T10:00:00Z", "summary": summary, **fields}


def delivery(**fields):
    return {"title": "CI is green again", "summary": "Every run had failed since October.",
            "recommended_default": "Merge pull request 3.", "decision": {"question": "Merge it?", "options": ["Hold for changes"]},
            **fields}


def reading(**fields):
    return {"title": "Tone study findings", "summary": "Tone words did not predict mood.", **fields}


def response(kind, version="v1", **fields):
    return {"type": kind, "at": NOW.isoformat(), "version": version, **fields}


class AskTests(unittest.TestCase):
    def test_an_item_asks_when_it_names_a_decision_or_something_that_needs_him(self):
        self.assertIsNone(report_ask(report()))
        self.assertIsNone(report_ask(report(changes=[{"text": "Finished the run."}])))
        self.assertEqual(report_ask(report(needs_you=[{"action": "Sign the lease"}]))["needs"], ["Sign the lease"])
        asked = report_ask(report(decisions=[DECISION]))
        self.assertEqual(asked["decisions"][0]["options"], ["Adopt for retro agents", "Keep the current prompt"])
        self.assertIsNone(delivery_ask(reading()))
        self.assertEqual(delivery_ask(reading(recommended_default="Archive the study."))["decisions"][0]["recommended"], "Archive the study.")
        self.assertEqual(delivery_ask(delivery())["decisions"][0]["options"], ["Hold for changes"])

    def test_a_question_carried_by_a_ribbon_field_ask_is_asked_there_and_not_again(self):
        carried = {**DECISION, "ask": "12"}
        self.assertIsNone(report_ask(report(decisions=[carried], needs_you=[{"action": "Sign the lease", "ask": "13"}])))
        mixed = report_ask(report(decisions=[carried, {**DECISION, "question": "Publish the method?"}],
                                  needs_you=[{"action": "Sign the lease", "ask": "13"}, {"action": "Renew the domain"}]))
        self.assertEqual(([entry["question"] for entry in mixed["decisions"]], mixed["needs"]), (["Publish the method?"], ["Renew the domain"]))
        self.assertIsNone(extract_primary_decision(report(decisions=[carried])))
        self.assertEqual(extract_primary_decision(report(decisions=[carried, {**DECISION, "question": "Publish the method?"}]))["question"],
                         "Publish the method?")

    def test_the_fingerprint_changes_only_when_the_ask_does(self):
        base = ask_fingerprint(delivery_ask(delivery()))
        self.assertIsNone(ask_fingerprint(None))
        self.assertEqual(len(base), 20)
        same = (delivery(summary="A corrected summary."), delivery(title="Another title"),
                delivery(recommended_default="  merge   PULL request 3. "),
                delivery(decision={"question": "merge it?", "options": ["Hold for changes"]}))
        for document in same:
            with self.subTest(document=document):
                self.assertEqual(ask_fingerprint(delivery_ask(document)), base)
        different = (delivery(recommended_default="Merge pull request 4."),
                     delivery(decision={"question": "Merge it?", "options": ["Hold for changes", "Close it"]}),
                     delivery(decision={"question": "Merge it today?", "options": ["Hold for changes"]}))
        for document in different:
            with self.subTest(document=document):
                self.assertNotEqual(ask_fingerprint(delivery_ask(document)), base)
        first = report(needs_you=[{"action": "Sign the lease"}, {"action": "Pay the deposit"}])
        reordered = report(needs_you=[{"action": "Pay the deposit"}, {"action": "sign the lease"}])
        self.assertEqual(ask_fingerprint(report_ask(first)), ask_fingerprint(report_ask(reordered)))


class StandingResponseTests(unittest.TestCase):
    def stands(self, record, *, latest="v1", ask="a", asked="a", now=NOW):
        return standing_response(record, latest=latest, ask=ask, asked=asked, now=now)

    def test_a_response_stands_until_the_item_asks_something_else(self):
        for kind in ("accepted", "answered", "absorbed", "dismissed"):
            with self.subTest(kind=kind):
                record = response(kind)
                self.assertEqual(self.stands(record), record)
                self.assertEqual(self.stands(record, latest="v2"), record)                 # a new version that asks the same
                self.assertIsNone(self.stands(record, latest="v2", ask="b"))               # a new version that asks something else
                self.assertEqual(self.stands(record, latest="v2", ask=None), record)       # a new version that asks nothing
        self.assertIsNone(self.stands(None))
        self.assertIsNone(self.stands({"type": "unknown", "version": "v1"}))

    def test_a_reply_waits_only_until_the_agent_publishes_again(self):
        record = response("waiting", note="Add the engineering benchmark first")
        self.assertEqual(self.stands(record), record)
        self.assertIsNone(self.stands(record, latest="v2"))
        self.assertIsNone(self.stands(record, latest="v2", ask=None))

    def test_not_now_ends_on_its_date_or_when_the_ask_changes(self):
        record = response("snoozed", snooze_until=(NOW + timedelta(days=3)).isoformat())
        self.assertEqual(self.stands(record), record)
        self.assertEqual(self.stands(record, latest="v2"), record)
        self.assertIsNone(self.stands(record, latest="v2", ask="b"))
        self.assertIsNone(self.stands(record, now=NOW + timedelta(days=3, minutes=1)))

    def test_an_earlier_later_is_not_now_for_a_week_or_a_saved_read(self):
        record = response("later")
        deferred = self.stands(record)
        self.assertEqual((deferred["type"], deferred["snooze_until"]), ("snoozed", (NOW + timedelta(days=7)).isoformat()))
        self.assertIsNone(self.stands(record, now=NOW + timedelta(days=7, seconds=1)))
        self.assertIsNone(saved_from_later(record, "a"))
        self.assertIsNone(self.stands(record, ask=None, asked=None))                      # asks nothing: it was a read he kept
        self.assertEqual(saved_from_later(record, None), NOW.isoformat())


class PlacementTests(unittest.TestCase):
    def place(self, **arguments):
        defaults = {"kind": "delivery", "asks": True, "response": None, "latest": "v1", "unread": True}
        return place_item(**{**defaults, **arguments})

    def test_one_fact_places_an_open_item(self):
        self.assertEqual(self.place(), "needs_response")
        self.assertEqual(self.place(unread=False), "needs_response")                     # reading an ask does not answer it
        self.assertEqual(self.place(asks=False), "unread_report")
        self.assertEqual(self.place(asks=False, unread=False), "closed")                 # reading a report clears it
        for state in ("on_track", "at_risk", "off_track", "blocked", "paused"):
            self.assertEqual(self.place(kind="operation", asks=False, unread=False, state=state), "ongoing")
        self.assertEqual(self.place(kind="operation", asks=False, unread=False, state="done"), "closed")
        self.assertEqual(self.place(kind="operation", asks=False, state="done"), "unread_report")
        self.assertEqual(self.place(kind="operation", state="on_track"), "needs_response")

    def test_a_response_or_a_withdrawal_moves_it(self):
        self.assertEqual(self.place(response=response("waiting")), "with_agent")
        self.assertEqual(self.place(response=response("snoozed")), "not_now")
        for kind in ("accepted", "answered", "absorbed", "dismissed"):
            self.assertEqual(self.place(response=response(kind)), "closed")
        self.assertEqual(self.place(withdrawn=True), "closed")
        self.assertEqual(self.place(response=response("waiting"), withdrawn=True), "closed")

    def test_news_after_an_approval_is_read_and_a_closed_item_stays_closed(self):
        approved = response("accepted")
        self.assertEqual(self.place(response=approved, latest="v2", asks=False), "unread_report")
        self.assertEqual(self.place(response=approved, latest="v2", asks=False, unread=False), "closed")
        self.assertEqual(self.place(response=approved, latest="v2"), "closed")            # the same ask again: his approval stands
        self.assertEqual(self.place(response=response("absorbed"), latest="v2", asks=False), "closed")
        self.assertEqual(self.place(kind="operation", response=response("absorbed"), latest="v2", asks=False, state="on_track"), "closed")


class Workspace(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.reports, self.deliveries = StatusReports(self.root), Deliveries(self.root)

    def register(self, document, **origin):
        origin.setdefault("workspace", "/work/lab")
        origin.setdefault("agent", "lab")
        return register(document, render(document), root=self.root, **origin)

    def publish(self, document=None, **arguments):
        arguments.setdefault("workspace", "/work/ci")
        return delivery_store.publish(document or delivery(), root=self.root, **arguments)

    def operation(self):
        return StatusReports(self.root).operations()["operations"][0]

    def serve(self):
        server = make_server(self.root, 0, ask_reader=AskReader(lambda: {"available": False, "reason": "Offline", "asks": []}),
                             ask_resolver=lambda *a, **k: (_ for _ in ()).throw(StatusError("no asks")),
                             ask_replier=lambda *a, **k: (_ for _ in ()).throw(StatusError("no asks")))
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_port
        self.token = json.loads(self.request("/api/config")[1])["token"]

    def request(self, path, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            headers = {"Origin": f"http://127.0.0.1:{self.port}", "X-Status-Token": getattr(self, "token", "")}
            if body is not None:
                headers["Content-Type"] = "application/json"
            connection.request("GET" if body is None else "POST", path, body=None if body is None else json.dumps(body), headers=headers)
            answer = connection.getresponse()
            return answer.status, answer.read()
        finally:
            connection.close()

    def command(self, script, *arguments, check=True):
        return subprocess.run([sys.executable, "-B", str(SCRIPTS / script), "--inbox", str(self.root), *arguments],
                              capture_output=True, text=True, check=check)


class StoreTests(Workspace):
    def test_a_delivery_returns_only_when_a_version_asks_something_new(self):
        first = self.publish(key="ci")
        self.assertEqual(self.deliveries.record(first)["place"], "needs_response")
        approved = self.deliveries.respond(first, "accept", choice="recommended_default")
        self.assertEqual((approved["place"], approved["response"]["ask"]), ("closed", approved["ask_fingerprint"]))
        second = self.publish(delivery(summary="The same proposal with a corrected figure."), key="ci")
        record = self.deliveries.record(second)
        self.assertEqual((record["place"], record["status"], record["response"]["version"], record["unread"]), ("closed", "accepted", first, True))
        third = self.publish(delivery(recommended_default="Merge pull request 4."), key="ci")
        record = self.deliveries.record(third)
        self.assertEqual((record["place"], record["response"], record["status"]), ("needs_response", None, "new"))
        self.assertEqual(record["asked_since"], record["received_at"])                   # the new ask has waited since this version

    def test_a_reply_puts_a_delivery_with_the_agent_until_it_publishes(self):
        first = self.publish(key="ci")
        with self.assertRaises(StatusError):
            self.deliveries.respond(first, "hold")                                       # a reply needs words
        replied = self.deliveries.respond(first, "hold", note="Rebase it first")
        self.assertEqual((replied["place"], replied["response"]["type"]), ("with_agent", "waiting"))
        second = self.publish(delivery(summary="Rebased."), key="ci")
        self.assertEqual((self.deliveries.record(second)["place"], self.deliveries.record(second)["response"]), ("needs_response", None))

    def test_a_delivery_that_asks_nothing_is_cleared_by_reading(self):
        identifier = self.publish(reading())
        record = self.deliveries.record(identifier)
        self.assertEqual((record["asks"], record["place"]), (False, "unread_report"))
        self.assertEqual(self.deliveries.respond(identifier, "read")["place"], "closed")
        self.publish(reading(summary="A second finding."), replaces=identifier)
        self.assertEqual(self.deliveries.record(identifier)["place"], "unread_report")   # a new version is news again

    def test_a_report_is_ongoing_while_it_runs_and_closes_once_finished_and_read(self):
        first = self.register(report(state={"level": "on_track"}), operation="evaluation")
        self.assertEqual((self.operation()["place"], self.operation()["asks"]), ("ongoing", False))
        self.reports.mark_opened(first)
        self.assertEqual(self.operation()["place"], "ongoing")
        closed = self.reports.triage(first, "absorb", reason="noted")                    # he takes ongoing work off the list
        self.assertEqual(closed["place"], "closed")
        self.reports.triage(first, "reopen")
        done = self.register(report("Finished.", state={"level": "done"}), operation="evaluation")
        self.assertEqual(self.operation()["place"], "unread_report")
        self.reports.mark_opened(done)
        self.assertEqual(self.operation()["place"], "closed")

    def test_a_report_with_a_decision_waits_for_him_and_records_what_it_asked(self):
        first = self.register(report(decisions=[DECISION]), operation="evaluation")
        self.reports.mark_opened(first)
        self.assertEqual(self.operation()["place"], "needs_response")
        approved = self.reports.triage(first, "accept", choice="Keep the current prompt", note="Until January")
        self.assertEqual((approved["place"], approved["triage"]["choice"], approved["triage"]["note"]), ("closed", "Keep the current prompt", "Until January"))
        record = json.loads((self.root / "operation-triage" / (approved["id"] + ".json")).read_text())
        self.assertEqual(record["ask"], approved["ask_fingerprint"])
        self.register(report("More evidence, the same question.", decisions=[DECISION]), operation="evaluation")
        self.assertEqual((self.operation()["place"], self.operation()["triage"]["version"]), ("closed", first))
        changed = {**DECISION, "options": DECISION["options"] + [{"label": "Adopt everywhere"}]}
        self.register(report("A third option.", decisions=[changed]), operation="evaluation")
        self.assertEqual((self.operation()["place"], self.operation()["triage"]), ("needs_response", None))

    def test_a_report_whose_questions_are_ribbon_field_asks_is_a_report_to_read(self):
        first = self.register(report(decisions=[{**DECISION, "ask": "12"}], needs_you=[{"action": "Sign the lease", "ask": "13"}],
                                     state={"level": "done"}), operation="evaluation")
        self.assertEqual((self.operation()["place"], self.operation()["asks"], self.operation()["primary_decision"]),
                         ("unread_report", False, None))
        with self.assertRaisesRegex(StatusError, "no decision to accept"):
            self.reports.triage(first, "accept", choice="recommended_default")
        self.reports.mark_opened(first)
        self.assertEqual(self.operation()["place"], "closed")

    def test_news_after_an_approved_report_is_a_report_to_read(self):
        first = self.register(report(decisions=[DECISION]), operation="evaluation")
        self.reports.triage(first, "accept")
        second = self.register(report("Adopted on all retro agents."), operation="evaluation")
        self.assertEqual((self.operation()["place"], self.operation()["asks"]), ("unread_report", False))
        self.reports.mark_opened(second)
        self.assertEqual(self.operation()["place"], "closed")

    def test_marks_are_kept_per_item_and_never_move_it(self):
        identifier = self.publish(reading())
        self.deliveries.respond(identifier, "read")
        liked = self.deliveries.mark(identifier, rating="liked", note="Short, and the figure came first")
        self.assertEqual((liked["rating"]["value"], liked["rating"]["note"], liked["rating"]["version"], liked["place"]),
                         ("liked", "Short, and the figure came first", identifier, "closed"))
        saved = self.deliveries.mark(identifier, saved=True)
        self.assertEqual((bool(saved["saved_at"]), saved["rating"]["value"], saved["place"]), (True, "liked", "closed"))
        second = self.publish(reading(summary="Second."), replaces=identifier)
        kept = self.deliveries.record(second)
        self.assertEqual((kept["rating"]["value"], kept["rating"]["version"], bool(kept["saved_at"])), ("liked", identifier, True))
        cleared = self.deliveries.mark(second, clear_rating=True, saved=False)
        self.assertEqual((cleared["rating"], cleared["saved_at"]), (None, None))
        self.assertFalse(list((self.root / "marks").rglob("*.json")))                    # nothing is kept for an unmarked item
        with self.assertRaises(StatusError):
            self.deliveries.mark(second, rating="adored")
        report_id = self.register(report(decisions=[DECISION]), operation="evaluation")
        disliked = self.reports.mark(report_id, rating="disliked", note="Two questions in one card")
        self.assertEqual((disliked["rating"]["value"], disliked["place"]), ("disliked", "needs_response"))
        self.assertEqual([(kind, rating["value"]) for kind, _, rating in self.reports.marks.rated()], [("operation", "disliked")])

    def test_an_agent_withdraws_its_latest_version_and_a_newer_version_returns(self):
        first = self.publish(key="ci")
        with self.assertRaises(StatusError):
            self.deliveries.withdraw(first, "  ")
        withdrawn = self.deliveries.withdraw(first, "Merged by another agent.", agent="ci-agent", thread_id="thread-1")
        self.assertEqual((withdrawn["place"], withdrawn["withdrawn"]["reason"], withdrawn["withdrawn"]["agent"]),
                         ("closed", "Merged by another agent.", "ci-agent"))
        self.assertIsNone(withdrawn["response"])                                         # nothing of his is changed
        second = self.publish(delivery(summary="A different fix."), key="ci")
        self.assertEqual((self.deliveries.record(second)["place"], self.deliveries.record(second)["withdrawn"]), ("needs_response", None))
        report_id = self.register(report(needs_you=[{"action": "Sign the lease"}]), operation="lease")
        self.assertEqual(self.reports.withdraw(report_id, "The lease was signed by post.")["place"], "closed")
        self.assertEqual(self.reports.withdraw_restore(report_id)["place"], "needs_response")

    def test_a_receipt_records_delivery_of_a_response_given_on_the_latest_version(self):
        first = self.publish(key="ci")
        with self.assertRaises(StatusError):
            self.deliveries.notified(first)                                              # nothing to deliver yet
        self.deliveries.respond(first, "snooze", snooze_until="2099-01-01T09:00:00Z")
        with self.assertRaises(StatusError):
            self.deliveries.notified(first)                                              # Not now is never sent
        self.deliveries.respond(first, "accept", choice="recommended_default")
        self.assertIsNone(self.deliveries.record(first)["response"].get("notified_at"))
        told = self.deliveries.notified(first)
        self.assertTrue(told["response"]["notified_at"])
        self.assertEqual(told["history"][-1]["action"], "notified")
        second = self.publish(delivery(summary="Corrected."), key="ci")
        with self.assertRaises(StatusError):
            self.deliveries.notified(second)                                             # his approval was given on the first version
        report_id = self.register(report(decisions=[DECISION]), operation="evaluation")
        with self.assertRaises(StatusError):
            self.reports.notified(report_id)
        self.reports.triage(report_id, "hold", note="Run it on engineering prompts too")
        self.assertTrue(self.reports.notified(report_id)["triage"]["notified_at"])


class ServiceTests(Workspace):
    def test_marks_and_receipts_over_http(self):
        delivery_id = self.publish(reading())
        report_id = self.register(report(decisions=[DECISION]), operation="evaluation")
        self.serve()
        status, body = self.request("/api/item-mark", {"kind": "delivery", "id": delivery_id, "rating": "liked", "note": "Clear"})
        self.assertEqual((status, json.loads(body)["rating"]["value"], json.loads(body)["rating"]["note"]), (200, "liked", "Clear"))
        status, body = self.request("/api/item-mark", {"kind": "report", "id": report_id, "saved": True})
        self.assertEqual((status, bool(json.loads(body)["saved_at"])), (200, True))
        status, body = self.request("/api/item-mark", {"kind": "delivery", "id": delivery_id, "rating": "none"})
        self.assertEqual((status, json.loads(body)["rating"]), (200, None))
        for invalid in ({"kind": "delivery", "id": delivery_id}, {"kind": "delivery", "id": delivery_id, "rating": "adored"},
                        {"kind": "ask", "id": delivery_id, "saved": True}):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.request("/api/item-mark", invalid)[0], 400)
        self.assertEqual(self.request("/api/response-receipt", {"kind": "report", "id": report_id})[0], 400)       # no response yet
        self.request("/api/operation-triage", {"id": report_id, "action": "accept"})
        status, body = self.request("/api/response-receipt", {"kind": "report", "id": report_id})
        self.assertEqual((status, bool(json.loads(body)["triage"]["notified_at"])), (200, True))
        review = json.loads(self.request("/api/review")[1])
        self.assertEqual({item["place"] for item in review["operations"]}, {"closed"})
        self.assertEqual([event["action"] for event in UsageEvents(self.root).read() if event["type"] == "mark"],
                         ["liked", "saved", "rating_cleared"])

    def test_an_item_page_carries_one_response_panel_and_folds_the_written_report_under_a_document(self):
        plain = self.register(report(decisions=[DECISION], sections=[{"title": "Method", "text": "Twenty blocks."}]), operation="plain")
        interactive = self.register(report(sections=[{"title": "Method", "text": "Twenty blocks."}]), operation="interactive",
                                    interactive_document=INTERACTIVE)
        with_body = self.publish(reading(), body="# Findings\n\nTone did not predict mood.", interactive_document=INTERACTIVE)
        without_document = self.publish(reading(title="Plain reading"), body="# Findings\n\nTone did not predict mood.")
        self.serve()
        page = self.request(f"/reports/{plain}")[1].decode()
        self.assertEqual(page.count('id="item-response"'), 1)
        self.assertNotIn('id="operation-triage"', page)
        self.assertNotIn('class="written-report"', page)
        configuration = json.loads(page.split('<script type="application/json" id="status-configuration">')[1].split("</script>")[0])
        self.assertEqual((configuration["item"]["kind"], configuration["item"]["place"], configuration["item"]["version_count"]),
                         ("operation", "needs_response", 1))
        self.assertNotIn("versions", configuration["item"])
        self.assertLess(page.index('id="item-response"'), page.index("Twenty blocks."))       # an ask is answered before the detail
        page = self.request(f"/reports/{interactive}")[1].decode()
        # A report that asks nothing is read first: the document leads and the response follows everything.
        self.assertEqual(page.count('id="item-response"'), 1)
        self.assertLess(page.index("<iframe"), page.index('id="item-response" class="response-panel response-after"'))
        self.assertLess(page.index("Twenty blocks."), page.index('id="item-response"'))
        self.assertLess(page.index("<iframe"), page.index('<details class="written-report"><summary>Written report</summary>'))
        self.assertGreater(page.index("Twenty blocks."), page.index('<details class="written-report">'))
        page = self.request(f"/deliveries/{with_body}")[1].decode()
        self.assertIn('<details class="written-report"><summary>Written report</summary>', page)
        self.assertNotIn('class="written-report"', self.request(f"/deliveries/{without_document}")[1].decode())

    def test_a_document_is_served_with_the_bridge_exactly_once(self):
        tag = interactive_documents.BRIDGE_TAG
        self.assertEqual(interactive_documents.with_bridge(INTERACTIVE), INTERACTIVE.replace("</body>", tag + "</body>"))
        self.assertEqual(interactive_documents.with_bridge("<h1>Plan</h1>"), "<h1>Plan</h1>" + tag)
        loaded = '<script src="../../document_bridge.js"></script><h1>Plan</h1>'
        self.assertEqual(interactive_documents.with_bridge(loaded), loaded)
        identifier = self.publish(reading(), interactive_document=INTERACTIVE)
        self.assertEqual(self.deliveries.interactive_document(identifier), INTERACTIVE)   # retained as the agent wrote it
        self.serve()
        self.assertEqual(self.request(f"/deliveries/{identifier}/interactive")[1].decode().count("document_bridge.js"), 1)


class CommandTests(Workspace):
    def test_the_card_of_an_unpublished_item_reads_as_the_page_will_show_it(self):
        document = self.root / "status.json"
        document.write_text(json.dumps(report("The candid prompt ranked first in 20 of 20 blocks.", decisions=[DECISION],
                                              needs_you=[{"action": "Name the agents to change"}])))
        card = self.command("card_text.py", "--document", str(document)).stdout
        for expected in ("Prompt evaluation", "The candid prompt ranked first in 20 of 20 blocks.", "Question: Adopt the candid prompt?",
                         "Reversible · Moderate confidence", "- Name the agents to change", "( ) Adopt for retro agents  [Recommended]",
                         "( ) Keep the current prompt", "Buttons: Approve (sent to the agent), Reply (sent to the agent), Not now, Close"):
            with self.subTest(expected=expected):
                self.assertIn(expected, card)
        self.assertFalse(list(self.root.glob("reports/*")))                              # printing a card publishes nothing
        document.write_text(json.dumps(reading()))
        card = self.command("card_text.py", "--delivery-document", str(document)).stdout
        self.assertIn("Buttons: Reply (sent to the agent), Like, Dislike, Save", card)
        self.assertNotIn("Question:", card)
        document.write_text(json.dumps(report(needs_you=[{"action": "Sign the lease"}])))
        self.assertIn("Buttons: Done (sent to the agent), Reply (sent to the agent), Not now, Close",
                      self.command("card_text.py", "--document", str(document)).stdout)
        document.write_text(json.dumps({"title": "No summary"}))
        self.assertNotEqual(self.command("card_text.py", "--document", str(document), check=False).returncode, 0)

    def test_rated_cards_list_his_rating_and_reason_beside_the_card(self):
        liked = self.publish(reading())
        disliked = self.register(report(decisions=[DECISION]), operation="evaluation")
        self.publish(delivery())                                                         # never rated: not listed
        self.deliveries.mark(liked, rating="liked", note="The figure came first")
        self.reports.mark(disliked, rating="disliked")
        rated = json.loads(self.command("card_text.py", "--rated").stdout)["rated"]
        self.assertEqual([(entry["kind"], entry["rating"], entry["reason"]) for entry in rated],
                         [("report", "disliked", None), ("delivery", "liked", "The figure came first")])
        self.assertIn("Tone words did not predict mood.", rated[1]["card"])
        self.assertTrue(all(entry["rated_latest_version"] for entry in rated))
        only = json.loads(self.command("card_text.py", "--rated", "--value", "liked").stdout)["rated"]
        self.assertEqual([entry["id"] for entry in only], [liked])
        self.assertEqual(card_text.rated(self.root, "liked")[0]["title"], "Tone study findings")

    def test_withdraw_item_withdraws_and_restores_by_key_or_identifier(self):
        delivery_id = self.publish(key="ci")
        self.register(report(needs_you=[{"action": "Sign the lease"}]), operation="lease")
        result = json.loads(self.command("withdraw_item.py", "--delivery-key", "ci", "--reason", "Merged by another agent.",
                                         "--agent", "ci-agent").stdout)
        self.assertEqual((result["delivery"], result["place"], result["withdrawn"]["reason"]), (delivery_id, "closed", "Merged by another agent."))
        result = json.loads(self.command("withdraw_item.py", "--operation", "lease", "--reason", "Signed by post.").stdout)
        self.assertEqual((result["place"], result["title"]), ("closed", "Prompt evaluation"))
        self.assertEqual(self.operation()["withdrawn"]["reason"], "Signed by post.")
        restored = json.loads(self.command("withdraw_item.py", "--operation", "lease", "--restore").stdout)
        self.assertEqual((restored["place"], restored["withdrawn"]), ("needs_response", None))
        restored = json.loads(self.command("withdraw_item.py", "--delivery", delivery_id, "--restore").stdout)
        self.assertEqual((restored["place"], restored["withdrawn"]), ("needs_response", None))
        self.assertNotEqual(self.command("withdraw_item.py", "--operation", "lease", check=False).returncode, 0)        # a reason is required
        self.assertNotEqual(self.command("withdraw_item.py", "--operation", "absent", "--reason", "Gone.", check=False).returncode, 0)

    def test_read_responses_reports_place_marks_and_withdrawal(self):
        delivery_id = self.publish(key="ci")
        self.deliveries.respond(delivery_id, "absorb", reason="handled")
        self.deliveries.mark(delivery_id, rating="liked")
        row = json.loads(self.command("read_responses.py", "--delivery", delivery_id).stdout)["deliveries"][0]
        self.assertEqual((row["place"], row["asks"], row["response"]["type"], row["response"]["reason"], row["rating"]["value"], row["withdrawn"]),
                         ("closed", True, "absorbed", "handled", "liked", None))
        report_id = self.register(report(), operation="reading")
        self.reports.mark(report_id, saved=True)
        row = json.loads(self.command("read_responses.py", "--report", report_id).stdout)["responses"][0]
        self.assertEqual((row["place"], bool(row["saved_at"]), row["rating"]), ("unread_report", True, None))


class MeasureTests(Workspace):
    def test_measures_say_whether_the_card_was_enough_and_what_still_waits(self):
        usage = UsageEvents(self.root)
        from_card, opened_first = self.publish(delivery(title="Answered from the card")), self.publish(delivery(title="Opened first"))
        waiting = self.publish(delivery(title="Still waiting"))
        self.deliveries.respond(from_card, "accept", choice="recommended_default")
        usage.record("response", item_kind="delivery", item=from_card, action="accept")
        usage.record("item_open", view="delivery", item_kind="delivery", item=opened_first)
        self.deliveries.respond(opened_first, "dismiss", reason="unwanted")
        usage.record("response", item_kind="delivery", item=opened_first, action="dismiss")
        usage.record("response", item_kind="delivery", item=waiting, action="read")          # reading is not a decision
        second = self.publish(delivery(title="Answered from the card", recommended_default="Merge pull request 4."), replaces=from_card)
        self.deliveries.respond(second, "accept", choice="recommended_default")
        usage.record("response", item_kind="delivery", item=second, action="accept")
        self.deliveries.mark(waiting, rating="liked", note="Clear")
        now = datetime.now(timezone.utc)
        since, until = now - timedelta(days=1), now + timedelta(days=1)
        measures = response_measures([], self.deliveries.list()["deliveries"], usage.read(), [], since=since, until=until)
        card = measures["decisions_from_the_card"]
        self.assertEqual((card["responses"], card["from_card_alone"], card["share"]), (3, 2, 0.667))
        self.assertEqual(card["by_action"], {"accept": {"responses": 2, "from_card_alone": 2}, "dismiss": {"responses": 1, "from_card_alone": 0}})
        self.assertEqual(measures["answered_on_more_than_one_version"], {"items": 1, "titles": ["Answered from the card"]})
        self.assertEqual((measures["waiting_for_a_response"]["items"], measures["waiting_for_a_response"]["oldest"]["title"]), (1, "Still waiting"))
        self.assertEqual(measures["ratings"], {"liked": 1, "disliked": 0, "liked_in_period": 1, "disliked_in_period": 0, "with_a_reason": 1})
        summary = summarize(self.reports, self.deliveries, usage.read(), since=since, until=until, zone=timezone.utc)
        self.assertEqual(summary["responses"]["decisions_from_the_card"]["responses"], 3)
        empty = response_measures([], [], [], [], since=since, until=until)
        self.assertEqual((empty["decisions_from_the_card"]["share"], empty["waiting_for_a_response"]["oldest"]), (None, None))


if __name__ == "__main__":
    unittest.main()
