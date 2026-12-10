"""Regression tests for review page load speed: cached immutable records, one listing per request, compression."""
import gzip
import http.client
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from record_cache import RecordCache
from register_status import register
import status_store
from status_store import StatusReports
from status_server import make_server
import lifecycle_sync


def report(root, title, *, operation="weekly", summary="Complete"):
    return register({"title": title, "subject": "Worker", "summary": summary, "generated_at": "2026-12-10T10:00:00Z"},
                    "<h1>Saved</h1>", workspace="/project", agent="owner", provider="codex", operation=operation, root=root)


class RecordCacheTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "record.json"

    def test_an_unchanged_file_is_parsed_once_and_a_replaced_file_is_read_again(self):
        cache, parsed = RecordCache(), []
        def parse(path):
            parsed.append(path)
            return json.loads(Path(path).read_text())
        self.path.write_text('{"value": 1}')
        self.assertEqual(cache.load(self.path, parse), {"value": 1})
        self.assertEqual(cache.load(self.path, parse), {"value": 1})
        self.assertEqual(len(parsed), 1)
        replacement = self.path.with_name("pending.json")
        replacement.write_text('{"value": 2}')
        os.replace(replacement, self.path)           # how every inbox writer replaces a record
        self.assertEqual(cache.load(self.path, parse), {"value": 2})
        self.assertEqual(len(parsed), 2)

    def test_failures_are_not_retained_and_capacity_is_bounded(self):
        cache = RecordCache(capacity=2)
        self.path.write_text("not json")
        for _ in range(2):
            with self.assertRaises(ValueError):
                cache.load(self.path, lambda path: json.loads(Path(path).read_text()))
        self.assertEqual(len(cache.entries), 0)
        for index in range(4):
            other = self.path.with_name(f"{index}.json")
            other.write_text(str(index))
            cache.load(other, lambda path: Path(path).read_text())
        self.assertEqual(len(cache.entries), 2)


class ListingFreshnessTests(unittest.TestCase):
    """Caching never shows a stale response: user state is read on every request, versions only when they change."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_dismissal_triage_and_new_versions_appear_on_the_next_read(self):
        first = report(self.root, "First version")
        reports = StatusReports(self.root)
        self.assertIsNone(reports.operations()["operations"][0]["dismissed_at"])
        reports.dismiss(first, True)
        self.assertTrue(reports.operations()["operations"][0]["dismissed_at"])
        second = report(self.root, "Second version")
        operation = reports.operations()["operations"][0]
        self.assertEqual((operation["latest"], operation["title"]), (second, "Second version"))

    def test_operation_matches_its_entry_in_the_full_listing(self):
        report(self.root, "Weekly")
        report(self.root, "Other", operation="other")
        report(self.root, "Weekly, again")
        reports = StatusReports(self.root)
        for operation in reports.operations()["operations"]:
            single = reports.operation(operation["id"])
            self.assertEqual(json.dumps(single, sort_keys=True), json.dumps(operation, sort_keys=True))

    def test_review_reads_each_version_once_per_request(self):
        for index in range(5):
            report(self.root, f"Report {index}", operation=f"operation-{index}")
        status_store.RECORDS.entries.clear()
        server = make_server(self.root, 0, coord_db=self.root / "absent.sqlite3",
                             ask_reader=mock.Mock(current=lambda: {"available": False, "reason": "test", "asks": []}))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with mock.patch.object(lifecycle_sync, "read_thread_states", return_value={}), \
                mock.patch.object(StatusReports, "_parse_manifest", autospec=True,
                                  side_effect=StatusReports._parse_manifest) as parsed:
            for _ in range(3):
                connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                connection.request("GET", "/api/review")
                self.assertEqual(connection.getresponse().status, 200)
                connection.close()
        self.assertEqual(parsed.call_count, 5)       # each version parsed once, for three page loads


class TransferTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for index in range(30):
            report(self.root, f"Report {index}", operation=f"operation-{index}", summary="A complete summary. " * 20)
        self.server = make_server(self.root, 0, coord_db=self.root / "absent.sqlite3",
                                  ask_reader=mock.Mock(current=lambda: {"available": False, "reason": "test", "asks": []}))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def get(self, path, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request("GET", path, headers=headers or {})
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def test_the_review_list_is_compressed_for_browsers_that_accept_it(self):
        plain_status, plain_headers, plain = self.get("/api/review")
        status, headers, body = self.get("/api/review", {"Accept-Encoding": "gzip, deflate, br"})
        self.assertEqual((plain_status, status), (200, 200))
        self.assertNotIn("Content-Encoding", plain_headers)
        self.assertEqual(headers["Content-Encoding"], "gzip")
        self.assertIn("Accept-Encoding", headers["Vary"])
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(int(headers["Content-Length"]), len(body))
        self.assertEqual(json.loads(gzip.decompress(body))["operations"], json.loads(plain)["operations"])
        self.assertLess(len(body), len(plain) / 4)

    def test_page_assets_are_revalidated_rather_than_downloaded_again(self):
        status, headers, body = self.get("/review.js")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-cache")
        self.assertEqual(body, (Path(__file__).resolve().parents[1] / "assets/review.js").read_bytes())
        status, headers, body = self.get("/review.js", {"If-None-Match": headers["ETag"]})
        self.assertEqual((status, body), (304, b""))
        self.assertEqual(self.get("/review.js", {"If-None-Match": '"other"'})[0], 200)

    def test_the_review_page_starts_reading_the_list_before_its_scripts(self):
        page = self.get("/")[2].decode()
        self.assertLess(page.index("/review_prefetch.js"), page.index("/review.js"))
        self.assertNotIn('review_prefetch.js" defer', page)
        self.assertEqual(self.get("/review_prefetch.js")[0], 200)


if __name__ == "__main__":
    unittest.main()
