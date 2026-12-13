"""Status preserves typed ask schemas and responses without owning a second store."""
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ribbon_field_asks import read_asks, resolve_ask
from daily_retro_schema import DAILY_RETRO, DAILY_VALUES


class StructuredAskTests(unittest.TestCase):
    def test_listing_preserves_exact_daily_retro_fields_and_history_values(self):
        record = dict(id=7, session_id="thread", question="Daily Retro", fields=DAILY_RETRO["fields"],
                      values=DAILY_VALUES, status="resolved", answer="Summary", note="Saved")
        result = type("Result", (), dict(returncode=0, stdout=json.dumps([record]), stderr=""))()
        with patch("ribbon_field_asks.subprocess.run", return_value=result):
            listing = read_asks("fixture")
        self.assertTrue(listing["available"])
        ask = listing["history"][0]
        self.assertEqual(ask["fields"], DAILY_RETRO["fields"])
        self.assertEqual(ask["values"], DAILY_VALUES)
        self.assertEqual(ask["answer"], "Summary")

    def test_values_reopen_and_unquiet_the_authoritative_asking_thread_before_resolution(self):
        calls = []
        def opener(request, timeout):
            body = json.loads(request.data) if request.data else None
            calls.append((request.get_method(), request.full_url, body))
            if request.full_url.endswith("config"):
                result = {"token": "token"}
            elif request.get_method() == "GET":
                result = {"session_id": "thread a/1", "status": "open"}
            else:
                result = {"values": DAILY_VALUES, "status": "resolved"}
            return io.BytesIO(json.dumps(result).encode())
        body = {"resolution": "answered", "values": DAILY_VALUES}
        result = resolve_ask(7, body, address="http://127.0.0.1:9999/", opener=opener)
        self.assertEqual(result["values"], DAILY_VALUES)
        self.assertEqual(calls[2], ("POST", "http://127.0.0.1:9999/api/browser/threads/thread%20a%2F1", {"attention": "now", "quiet": False}))
        self.assertEqual(calls[3][2], body)
        self.assertEqual(calls[3][1], "http://127.0.0.1:9999/api/browser/asks/7")

    def test_invalid_values_never_reach_the_runtime(self):
        for values in ([], "text", 1):
            with self.subTest(values=values), self.assertRaises(ValueError):
                resolve_ask(7, {"resolution": "answered", "values": values}, opener=lambda *a, **k: self.fail("No request expected"))
