"""Verify foreground reading persistence and response access."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid

import test_inbox_server as fixtures
from test_responses import document
from build_status import render
from register_status import register
from reading_store import ReadingStore
from status_store import StatusError


class ReadingStoreTests(unittest.TestCase):
    def test_retries_out_of_order_and_concurrent_views(self):
        moment = datetime(2026, 12, 11, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            store = ReadingStore(Path(directory))
            item, first, second = "a" * 64, str(uuid.uuid4()), str(uuid.uuid4())
            self.assertEqual(store.summary("report", item)["view_count"], 0)
            store.record("report", item, first, 0, now=moment)
            store.record("report", item, first, 1000, now=moment + timedelta(seconds=1))
            store.record("report", item, first, 700, now=moment + timedelta(seconds=2))
            with ThreadPoolExecutor(max_workers=4) as executor:
                list(executor.map(lambda elapsed: store.record(
                    "report", item, second, elapsed, now=moment + timedelta(seconds=3)), [0, 500, 1200, 800]))
            store.record("report", item, second, 1500, {"sequence": 2, "active_ms": 1000}, now=moment + timedelta(seconds=4))
            store.record("report", item, second, 1400, {"sequence": 1, "active_ms": 500}, now=moment + timedelta(seconds=5))
            self.assertEqual(store.summary("report", item), {
                "active_dwell_ms": 2500, "view_count": 2,
                "first_viewed_at": moment.isoformat(timespec="microseconds"),
                "last_viewed_at": (moment + timedelta(seconds=4)).isoformat(timespec="microseconds"),
                "dwell_before_decision_ms": 2000,
            })

    def test_invalid_records_are_rejected_without_a_write(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ReadingStore(Path(directory))
            for kind, identifier, elapsed in (("missing", "1", 200), ("ask", "0", 200), ("ask", "1", True)):
                with self.subTest(kind=kind, identifier=identifier, elapsed=elapsed), self.assertRaises(StatusError):
                    store.record(kind, identifier, str(uuid.uuid4()), elapsed)
            self.assertFalse(store.path.exists())


class ReadingServerTests(unittest.TestCase):
    # Reuse the actual HTTP fixture without rerunning its unrelated tests.
    request = fixtures.StatusServerTests.request

    def setUp(self):
        fixtures.StatusServerTests.setUp(self)
        report = document()
        self.identifier = register(report, render(report), workspace="/reading-test", root=self.root)

    def test_protected_write_and_read_through_api_and_cli(self):
        headers = {"X-Status-Token": self.token, "Origin": self.origin}
        view = str(uuid.uuid4())
        body = {"kind": "report", "id": self.identifier, "view": view, "active_ms": 1600,
                "decision": {"sequence": 1, "active_ms": 1150}}
        self.assertEqual(self.request("/api/reading", body, headers={"Origin": self.origin, "X-Status-Token": ""})[0], 403)
        self.assertEqual(self.request("/api/reading", body, headers=headers)[0], 200)
        self.assertEqual(self.request("/api/reading", body, headers=headers)[0], 200)
        exact = json.loads(self.request(f"/api/reading/report/{self.identifier}")[2])
        self.assertEqual(exact["active_dwell_ms"], 1600)
        self.assertEqual(exact["dwell_before_decision_ms"], 1150)
        self.assertEqual(exact["view_count"], 1)
        self.assertEqual(json.loads(self.request(f"/api/responses/{self.identifier}")[2])["reading"], exact)
        operations = json.loads(self.request("/api/review")[2])["operations"]
        self.assertEqual(next(item["reading"] for item in operations if item["latest"] == self.identifier), exact)
        script = Path(__file__).resolve().parents[1] / "scripts" / "read_responses.py"
        output = subprocess.check_output([sys.executable, str(script), "--inbox", str(self.root),
                                          "--workspace", "/reading-test"], text=True)
        self.assertEqual(json.loads(output)["responses"][0]["reading"], exact)
