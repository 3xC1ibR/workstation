"""Approve, Done and Reply reach the agent before they are recorded; a response that could not be sent is never shown as given.

The 2026-12-10 failure: the page recorded an approval, closed the card, and only then tried to tell the agent;
when that failed the card was gone and the agent never heard. These tests pin the order on the service.
"""
import http.client
import json
from pathlib import Path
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
        # Such a device sends through its own Ribbon Field pairing first, then records the response without a message.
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
