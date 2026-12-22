import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from planning import records


class PlanningTests(unittest.TestCase):
    def test_read_all_accepted_goals(self):
        client = Mock()
        items = [{"id": str(index), "accepted_at": "2026-01-01T00:00:00Z"} for index in range(101)]
        client.request.side_effect = [json.dumps(items[:100]), json.dumps(items[100:])]
        self.assertEqual(records(client, "goals"), items)
        client.request.assert_called_with("GET", "/api/goals?accepted=true&limit=100&offset=100")

    def test_active_commitments_only(self):
        client = Mock()
        client.request.return_value = "[]"
        self.assertEqual(records(client, "commitments"), [])
        client.request.assert_called_once_with("GET", "/api/commitments?status=active&limit=100&offset=0")
        for row in ({"id": "1"}, {"id": "1", "status": "released", "accepted_at": "yesterday"}):
            client.request.return_value = json.dumps([row])
            with self.assertRaises(ValueError):
                records(client, "commitments")
