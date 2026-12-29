"""Approve, Done and Reply reach the agent before they are recorded; a response that could not be sent is never shown as given.

The 2026-12-10 failure: the page recorded an approval, closed the card, and only then tried to tell the agent;
when that failed the card was gone and the agent never heard. These tests pin the order on the service.
"""
import http.client
import json
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_status import render
from delivery_store import Deliveries, publish
from register_status import register
from ribbon_field_asks import AskReader
from status_server import RibbonFieldReachability, make_server
from status_store import StatusReports
from test_local_forwarding import HOST, ORIGIN, SELF_IPS

REPORT = {
    "title": "Nightly backup review", "subject": "operator", "generated_at": "2026-12-10T10:00:00Z",
    "summary": "The review trigger can move to the backup's completion event.",
    "decisions": [{"question": "Move the review trigger?", "recommendation": "Move it.", "why": "The backup finishes at varying times.",
                   "options": [{"label": "Move it", "recommended": True}, {"label": "Keep the schedule"}]}],
}
DELIVERY = {
    "title": "Merge the queue patch", "summary": "Fixes a race in thread sync.",
    "recommended_default": "Merge and restart.", "decision": {"question": "Merge it?", "options": ["Hold for review"]},
}
STORED = {"accept": "accepted", "hold": "waiting", "absorb": "absorbed"}


class DeliveryIntegrityTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.sent, self.failure, self.reachable = [], None, True
        self.report = register(REPORT, render(REPORT), workspace="/project", agent="operations-agent", thread_id="publisher",
                               root=self.root)
        self.delivery = publish(DELIVERY, workspace="/project", thread_id="publisher", root=self.root)
        self.server = make_server(self.root, 0, public_url=ORIGIN + "/status", tailscale_ip_reader=lambda: SELF_IPS,
                                  ask_reader=AskReader(lambda: {"available": True, "reason": None, "asks": []}),
                                  message_sender=self.send_message, ribbon_field_check=lambda: self.reachable)
        worker = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.token = self.request("/api/config")[1]["token"]

    def send_message(self, session, message):
        if self.failure:
            raise ValueError(self.failure)
        self.sent.append((session, message))
        return {"queued": True}

    def request(self, path, body=None, *, remote=False, forwarded=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        self.addCleanup(connection.close)
        local = f"127.0.0.1:{self.server.server_port}"
        connection.putrequest("GET" if body is None else "POST", ("/status" if remote else "") + path, skip_host=True)
        connection.putheader("Host", HOST if remote else local)
        connection.putheader("Origin", ORIGIN if remote else "http://" + local)
        connection.putheader("X-Status-Token", getattr(self, "token", ""))
        if forwarded:
            connection.putheader("X-Forwarded-For", forwarded)
        content = json.dumps(body).encode() if body is not None else None
        if content:
            connection.putheader("Content-Type", "application/json")
            connection.putheader("Content-Length", str(len(content)))
        connection.endheaders(content)
        response = connection.getresponse()
        return response.status, json.loads(response.read())

    def report_response(self):
        reports = StatusReports(self.root)
        return reports.operation(reports._manifest(self.report)["operation_id"]).get("triage")

    def delivery_response(self):
        deliveries = Deliveries(self.root)
        return next(entry for entry in deliveries.list()["deliveries"] if entry["id"] == self.delivery)["response"]

    def responses(self):
        """Approve, Reply and Done on both kinds of item: (path, body, read the recorded response)."""
        cases = []
        for path, identifier, state in (("/api/operation-triage", self.report, self.report_response),
                                        ("/api/delivery-response", self.delivery, self.delivery_response)):
            cases += [(path, {"id": identifier, "action": "accept", "choice": "recommended_default", "message": "Approved."}, state),
                      (path, {"id": identifier, "action": "hold", "note": "Wait for the window.", "message": "Reply."}, state),
                      (path, {"id": identifier, "action": "absorb", "reason": "handled", "message": "Done."}, state)]
        return cases

    def test_a_failed_send_records_nothing_and_says_why(self):
        self.failure = "Review the paused queue in Ribbon Field before sending this message."
        for path, body, state in self.responses():
            with self.subTest(path=path, action=body["action"]):
                status, answer = self.request(path, body)
                self.assertEqual(status, 502)
                self.assertIn("nothing was recorded", answer["error"])
                self.assertIn("paused queue", answer["error"])
                self.assertIsNone(state())
        self.assertEqual(self.sent, [])
        # The item is still where it was: open and waiting for his response.
        self.assertEqual(self.request("/api/review")[0], 200)

    def test_a_sent_response_is_recorded_with_its_receipt_in_the_same_write(self):
        for path, body, state in self.responses():
            with self.subTest(path=path, action=body["action"]):
                self.assertEqual(self.request(path, body)[0], 200)
                recorded = state()
                self.assertEqual(recorded["type"], STORED[body["action"]])
                self.assertTrue(recorded["notified_at"])
                self.assertEqual(self.sent[-1], ("publisher", body["message"]))
                self.assertEqual(self.request(path, {"id": body["id"], "action": "reopen"})[0], 200)
        self.assertEqual(len(self.sent), 6)

    def test_this_macs_own_tailnet_address_sends_through_the_service(self):
        cases = self.responses()
        for path, body, state in (cases[0], cases[3]):
            with self.subTest(path=path):
                self.assertEqual(self.request(path, body, remote=True, forwarded=SELF_IPS[0])[0], 200)
                self.assertTrue(state()["notified_at"])

    def test_another_device_without_forwarding_is_refused_and_nothing_is_recorded(self):
        # Such a device sends through its own Ribbon Field pairing first, then records the response with that request.
        for path, body, state in self.responses():
            with self.subTest(path=path, action=body["action"]):
                self.assertEqual(self.request(path, body, remote=True, forwarded="100.64.0.99")[0], 403)
                self.assertIsNone(state())
        self.assertEqual(self.sent, [])

    def test_a_message_only_travels_with_approve_done_or_reply(self):
        for path, identifier in (("/api/operation-triage", self.report), ("/api/delivery-response", self.delivery)):
            for action, extra in (("snooze", {"snooze_until": "2026-12-20T09:00:00+00:00"}), ("dismiss", {"reason": "unwanted"})):
                with self.subTest(path=path, action=action):
                    body = {"id": identifier, "action": action, "message": "Should not send.", **extra}
                    self.assertEqual(self.request(path, body)[0], 400)
        self.assertEqual(self.sent, [])

    # --- 2026-12-13: a page running earlier code posted Approve without its message, and the service recorded it. ---

    def unsent_responses(self):
        """Approve and Reply as a page from before 2026-12-10 posted them: the response alone, nothing to send."""
        cases = []
        for path, identifier, state in (("/api/operation-triage", self.report, self.report_response),
                                        ("/api/delivery-response", self.delivery, self.delivery_response)):
            cases += [(path, {"id": identifier, "action": "accept", "choice": "recommended_default"}, state),
                      (path, {"id": identifier, "action": "hold", "note": "Wait for the window."}, state)]
        return cases

    def failures(self):
        log = self.root / "viewer" / "response-delivery-failures.jsonl"
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []

    def test_an_approval_or_reply_without_its_message_is_refused_and_nothing_is_recorded(self):
        for arrival in ({}, {"remote": True, "forwarded": SELF_IPS[0]}, {"remote": True, "forwarded": "100.64.0.99"}):
            for path, body, state in self.unsent_responses():
                with self.subTest(path=path, action=body["action"], **arrival):
                    status, answer = self.request(path, body, **arrival)
                    self.assertEqual(status, 409)
                    self.assertIn("out of date", answer["error"])
                    self.assertIn("nothing was recorded", answer["error"])
                    self.assertIn("Reload", answer["error"])
                    self.assertIsNone(state())
        self.assertEqual(self.sent, [])
        # The items are still open, and each refusal is on record without his words.
        review = self.request("/api/review")[1]
        self.assertEqual({item["place"] for item in review["operations"] + review["deliveries"]}, {"needs_response"})
        entries = self.failures()
        self.assertEqual(len(entries), 12)
        self.assertEqual({entry["cause"] for entry in entries}, {"outdated_page"})
        self.assertEqual({entry["conversation"] for entry in entries}, {"publisher"})
        self.assertEqual({entry["item"] for entry in entries}, {self.report, self.delivery})
        self.assertEqual({entry["operation"] for entry in entries}, {"accept", "hold"})
        self.assertEqual({entry["status"] for entry in entries}, {409})
        self.assertNotIn("Wait for the window.", json.dumps(entries))

    def test_an_item_without_a_conversation_is_recorded_for_the_agents_next_check(self):
        delivery = publish({**DELIVERY, "title": "Unlinked work"}, workspace="/project", root=self.root)
        status, record = self.request("/api/delivery-response", {"id": delivery, "action": "accept", "choice": "recommended_default"})
        self.assertEqual(status, 200)
        self.assertEqual(record["response"]["type"], "accepted")
        self.assertIsNone(record["response"].get("notified_at"))
        self.assertEqual(self.failures(), [])

    def test_close_and_not_now_notify_no_one_and_need_no_message(self):
        for path, identifier, state in (("/api/operation-triage", self.report, self.report_response),
                                        ("/api/delivery-response", self.delivery, self.delivery_response)):
            for body in ({"action": "snooze", "snooze_until": "2099-12-20T09:00:00+00:00"}, {"action": "absorb", "reason": "noted"},
                         {"action": "dismiss", "reason": "unwanted"}):
                with self.subTest(path=path, action=body["action"]):
                    self.assertEqual(self.request(path, {"id": identifier, **body})[0], 200)
                    self.assertIsNone(state().get("notified_at"))
                    self.assertEqual(self.request(path, {"id": identifier, "action": "reopen"})[0], 200)
        self.assertEqual(self.sent, [])

    def test_a_paired_browser_records_the_response_with_its_receipt_in_one_write(self):
        sent_request = "review-page-response-0f8fad5b-d9cb-469f-a165-70867728950e"
        for path, body, state in self.unsent_responses():
            with self.subTest(path=path, action=body["action"]):
                paired = {**body, "sent_request": sent_request}
                self.assertEqual(self.request(path, paired, remote=True, forwarded="100.64.0.99")[0], 200)
                recorded = state()
                self.assertEqual(recorded["type"], STORED[body["action"]])
                self.assertTrue(recorded["notified_at"])
                self.assertEqual(self.request(path, {"id": body["id"], "action": "reopen"}, remote=True, forwarded="100.64.0.99")[0], 200)
        self.assertEqual(self.sent, [])                     # the browser's own pairing carried them

    def test_a_page_that_sent_through_its_pairing_is_recorded_after_its_device_becomes_trusted(self):
        # The page chose its pairing before the service recognised the device. The agent already has the message.
        named = {"id": self.delivery, "action": "accept", "choice": "recommended_default",
                 "sent_request": "review-page-response-0f8fad5b-d9cb-469f-a165-70867728950e"}
        self.assertEqual(self.request("/api/delivery-response", named, remote=True, forwarded=SELF_IPS[0])[0], 200)
        self.assertTrue(self.delivery_response()["notified_at"])
        self.assertEqual(self.sent, [])                     # never a second copy

    def test_a_receipt_claim_is_refused_when_it_names_no_request(self):
        path, body = "/api/delivery-response", {"id": self.delivery, "action": "accept", "choice": "recommended_default"}
        named = {**body, "sent_request": "review-page-response-0f8fad5b-d9cb-469f-a165-70867728950e"}
        for value in ("", "sent", 7, None, "review-page-response-" + "0" * 36):
            with self.subTest(value=value):
                self.assertEqual(self.request(path, {**body, "sent_request": value}, remote=True, forwarded="100.64.0.99")[0], 400)
        self.assertEqual(self.request(path, {**named, "message": "Approved."}, remote=True, forwarded="100.64.0.99")[0], 400)
        self.assertIsNone(self.delivery_response())

    def test_a_failed_send_is_logged_without_the_message_or_ribbon_fields_words(self):
        self.failure = "Review the paused queue in Ribbon Field before sending this message."
        body = {"id": self.delivery, "action": "accept", "choice": "recommended_default", "note": "Private note.", "message": "Approved secret."}
        self.assertEqual(self.request("/api/delivery-response", body)[0], 502)
        self.assertEqual(self.request("/api/delivery-response", body, remote=True, forwarded="100.64.0.99")[0], 403)
        self.assertEqual(self.request("/api/item-message", {"kind": "delivery", "id": self.delivery, "message": "Question secret."})[0], 400)
        entries = self.failures()
        self.assertEqual([(entry["route"], entry["cause"], entry["status"]) for entry in entries],
                         [("/api/delivery-response", "delivery_failed", 502), ("/api/delivery-response", "not_forwarding", 403),
                          ("/api/item-message", "delivery_failed", 400)])
        for entry in entries:
            self.assertEqual((entry["item_kind"], entry["item"], entry["conversation"]), ("delivery", self.delivery, "publisher"))
            self.assertRegex(entry["at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        text = json.dumps(entries)
        for private in ("secret", "Private note", "paused queue"):
            self.assertNotIn(private, text)
        self.assertEqual((self.root / "viewer" / "response-delivery-failures.jsonl").stat().st_mode & 0o777, 0o600)

    def test_the_failure_log_keeps_two_bounded_segments(self):
        log = self.root / "viewer" / "response-delivery-failures.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("x" * (256 * 1024), encoding="utf-8")
        body = {"id": self.delivery, "action": "accept", "choice": "recommended_default"}
        self.assertEqual(self.request("/api/delivery-response", body)[0], 409)
        self.assertEqual(len(self.failures()), 1)
        self.assertEqual(log.with_suffix(".jsonl.1").stat().st_size, 256 * 1024)

    def strand(self, at):
        """Write an approval of the delivery with no receipt, as the service did before it refused them."""
        state = {"read_at": at, "read_version": self.delivery, "discussed_at": None,
                 "response": {"type": "accepted", "choice": "recommended_default", "note": None, "at": at, "version": self.delivery},
                 "history": [{"action": "accept", "choice": "recommended_default", "note": None, "at": at, "version": self.delivery}]}
        directory = self.root / "delivery-state"
        directory.mkdir(exist_ok=True)
        (directory / (self.delivery + ".json")).write_text(json.dumps(state), encoding="utf-8")

    def listed(self):
        return next(entry for entry in self.request("/api/review")[1]["deliveries"] if entry["id"] == self.delivery)

    def test_the_review_list_marks_an_unsent_approval_recorded_since_responses_are_sent_first(self):
        self.assertIs(self.listed()["response_unsent"], False)
        self.strand("2026-12-13T08:34:11+00:00")
        self.assertIs(self.listed()["response_unsent"], True)
        # Sending it from the page clears the mark.
        self.assertEqual(self.request("/api/item-message", {"kind": "delivery", "id": self.delivery, "message": "Approved."})[0], 200)
        self.assertEqual(self.request("/api/response-receipt", {"kind": "delivery", "id": self.delivery})[0], 200)
        self.assertIs(self.listed()["response_unsent"], False)
        self.assertEqual(self.sent, [("publisher", "Approved.")])

    def test_an_approval_from_before_responses_were_sent_is_not_marked(self):
        self.strand("2026-12-08T22:41:22+00:00")
        self.assertIs(self.listed()["response_unsent"], False)

    def test_the_review_list_names_the_deployed_page_code(self):
        import status_server
        first = self.request("/api/review")[1]["assets"]
        self.assertRegex(first, r"^[0-9a-f]{16}$")
        self.assertEqual(self.request("/api/review")[1]["assets"], first)
        assets = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, assets, True)
        for path in status_server.ASSETS.iterdir():
            if path.is_file():
                (assets / path.name).write_bytes(path.read_bytes())
        # The running service reads the repository's assets; a second one reads the copy, which then changes.
        original, status_server.ASSETS = status_server.ASSETS, assets
        self.addCleanup(setattr, status_server, "ASSETS", original)
        other = make_server(self.root, 0, ask_reader=AskReader(lambda: {"available": True, "reason": None, "asks": []}))
        worker = threading.Thread(target=other.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(other.server_close)
        self.addCleanup(other.shutdown)

        def tag():
            connection = http.client.HTTPConnection("127.0.0.1", other.server_port, timeout=5)
            self.addCleanup(connection.close)
            connection.request("GET", "/api/review", headers={"Host": f"127.0.0.1:{other.server_port}"})
            return json.loads(connection.getresponse().read())["assets"]
        self.assertEqual(tag(), first)
        (assets / "controls.js").write_text((assets / "controls.js").read_text(encoding="utf-8") + "\n// deployed change\n", encoding="utf-8")
        self.assertNotEqual(tag(), first)

    def test_configuration_reports_whether_ribbon_field_answers(self):
        self.assertIs(self.request("/api/config")[1]["ribbon_field_reachable"], True)

    def test_reachability_is_refreshed_off_the_request_path(self):
        now, release, results = [0], threading.Event(), [True]

        def check():
            if now[0]:
                release.wait(5)
            return results[0]
        reachability = RibbonFieldReachability(check, interval=10, clock=lambda: now[0])
        self.assertIs(reachability.current(), True)
        results[0], now[0] = False, 10
        began = time.monotonic()
        self.assertIs(reachability.current(), True)            # the last known answer while the check runs
        self.assertLess(time.monotonic() - began, 0.5)
        release.set()
        for _ in range(100):
            if reachability.current() is False:
                break
            time.sleep(0.02)
        self.assertIs(reachability.current(), False)


if __name__ == "__main__":
    unittest.main()
