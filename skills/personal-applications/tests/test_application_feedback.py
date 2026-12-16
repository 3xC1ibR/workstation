"""Feedback persistence, idempotency, ownership, HTTP and host integration tests."""
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from urllib.request import Request, urlopen
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from application_feedback import FeedbackStore
from directory_store import DirectoryStore
from directory_server import make_server, attach_feedback


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.store = FeedbackStore(self.root)
        self.report = {"id": str(uuid.uuid4()), "application": "tailnet:films", "kind": "bug",
                       "message": "The shortlist disappeared.\nIt was visible before reload.",
                       "page_url": "https://example.test/films/?token=secret#private"}

    def tearDown(self):
        self.temporary.cleanup()

    def test_concurrent_retry_is_one_durable_record_and_keeps_context_private(self):
        with ThreadPoolExecutor(max_workers=6) as executor:
            results = list(executor.map(lambda _: self.store.submit(**self.report), range(12)))
        self.assertEqual(sum(result["created"] for result in results), 1)
        reopened = FeedbackStore(self.root)
        records = reopened.list()
        self.assertEqual(len(records), 1)
        item = records[0]
        self.assertEqual(item["application_id"], "film-recommender")
        self.assertEqual(item["context"]["page_url"], "https://example.test/films/")
        self.assertEqual(item["summary"], "The shortlist disappeared.")
        self.assertEqual(self.store.path.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(ValueError):
            self.store.submit(**{**self.report, "message": "Different report"})

    def test_claim_is_atomic_and_resolution_survives_reopen(self):
        identifier = self.store.submit(**self.report)["id"]
        def claim(owner):
            try:
                return self.store.update(identifier, status="claimed", owner=owner)
            except ValueError:
                return None
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(claim, ["agent-a", "agent-b"]))
        self.assertEqual(sum(result is not None for result in results), 1)
        self.store.update(identifier, status="resolved", resolution="Fixed reload", commit="abc123")
        self.assertEqual(self.store.list(), [])
        self.assertEqual(FeedbackStore(self.root).show(identifier)["resolution_commit"], "abc123")

    def test_html_integration_preserves_document_and_deduplicates(self):
        document = b"<!doctype html><html><head><title>Test</title></head><body>Keep me</body></html>"
        result = attach_feedback(document, "gpu-course")
        self.assertIn(b"Keep me", result)
        self.assertIn(b'data-application="gpu-course"', result)
        self.assertEqual(attach_feedback(result, "gpu-course"), result)

    def test_cross_port_application_can_save_feedback_after_preflight(self):
        server = make_server(DirectoryStore(self.root, tailscale_reader=lambda: {}), port=0,
                             public_url="https://directory.example:8447", feedback_dispatcher_factory=None)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        endpoint = f"http://127.0.0.1:{server.server_port}/api/feedback"
        origin = "https://directory.example:8450"
        preflight = Request(endpoint, method="OPTIONS", headers={
            "Origin": origin, "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type"})
        with urlopen(preflight) as response:
            self.assertEqual(response.status, 204)
            self.assertEqual(response.headers["Access-Control-Allow-Origin"], origin)
            self.assertIn("POST", response.headers["Access-Control-Allow-Methods"])
            self.assertIn("Content-Type", response.headers["Access-Control-Allow-Headers"])
        request = Request(endpoint, method="POST", data=json.dumps(self.report).encode(),
                          headers={"Origin": origin, "Content-Type": "application/json"})
        with urlopen(request) as response:
            self.assertEqual(response.status, 201)
            self.assertEqual(response.headers["Access-Control-Allow-Origin"], origin)
            self.assertEqual(json.load(response)["id"], self.report["id"])

    def test_http_rejects_untrusted_origin_and_exposes_saved_report_to_loopback(self):
        server = make_server(DirectoryStore(self.root, tailscale_reader=lambda: {}), port=0,
                             feedback_dispatcher_factory=None)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            request = Request(base + "/api/feedback", method="POST", data=json.dumps(self.report).encode(),
                              headers={"Origin": "https://attacker.test", "Content-Type": "application/json"})
            with self.assertRaises(HTTPError) as denied:
                urlopen(request)
            self.assertEqual(denied.exception.code, 403)
            request = Request(base + "/api/applications/cockpit/feedback", method="POST", data=json.dumps(self.report).encode(),
                              headers={"Origin": base, "Content-Type": "application/json"})
            with urlopen(request) as response:
                self.assertEqual(response.status, 201)
                result = json.load(response)
                self.assertIn("saved_at", result)
            with urlopen(base + "/api/feedback?application=cockpit") as response:
                self.assertEqual(json.load(response)[0]["id"], result["id"])
            with urlopen(base + "/feedback?application=cockpit") as response:
                self.assertIn(b"Save feedback", response.read())
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
