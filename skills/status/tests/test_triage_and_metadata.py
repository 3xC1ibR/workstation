"""Unit and HTTP API tests for Phase 2 classification metadata and unified triage states."""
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
import delivery_store
from delivery_store import Deliveries
from register_status import register
from ribbon_field_asks import AskReader
from status_server import make_server
from status_store import ResponseConflict, StatusError, StatusReports
import triage_metadata
from usage_events import UsageEvents, summarize


def make_report(summary="Verified and ready for sign-off.", **fields):
    return {
        "title": "HoldCo billing cleanup",
        "subject": "operator",
        "generated_at": "2026-11-30T10:00:00Z",
        "summary": summary,
        **fields,
    }


def make_delivery(**fields):
    return {
        "title": "Merge Ribbon Field patch",
        "summary": "Fixes thread sync race condition with full test coverage.",
        "recommended_default": "Merge PR #42 and restart.",
        "decision": {"question": "Merge PR #42?", "options": ["Hold for review"]},
        "category": "Projects",
        **fields,
    }


class TriageMetadataTests(unittest.TestCase):
    def test_validate_metadata_accepts_valid_and_rejects_invalid(self):
        triage_metadata.validate_metadata({
            "work_type": "staff_work",
            "domain": "income",
            "impact": "high",
            "impact_note": "Unblocks $12k invoice",
            "effort_minutes": 10,
            "deadline": "2026-12-05T17:00:00Z",
        })

        for bad in (
            {"work_type": "invalid"},
            {"domain": "finance"},
            {"impact": "urgent"},
            {"impact_note": "Missing impact field"},
            {"impact": "high", "impact_note": "x" * 301},
            {"effort_minutes": -1},
            {"effort_minutes": 5000},
            {"effort_minutes": True},
            {"deadline": "next-tuesday"},
            {"deadline": "2026-12-05T17:00:00"},  # missing timezone
        ):
            with self.assertRaises(ValueError, msg=f"Should reject {bad}"):
                triage_metadata.validate_metadata(bad)

    def test_parse_effort_minutes(self):
        self.assertEqual(triage_metadata.parse_effort_minutes(15), 15)
        self.assertEqual(triage_metadata.parse_effort_minutes("5m"), 5)
        self.assertEqual(triage_metadata.parse_effort_minutes("2-4 min"), 4)
        self.assertEqual(triage_metadata.parse_effort_minutes("1.5h"), 90)
        self.assertEqual(triage_metadata.parse_effort_minutes("30s"), 1)
        self.assertIsNone(triage_metadata.parse_effort_minutes(""))

    def test_fallback_domain_and_work_type_inference(self):
        self.assertEqual(
            triage_metadata.infer_domain(title="HoldCo pipeline review", agent="proactive-agent"),
            "income",
        )
        self.assertEqual(
            triage_metadata.infer_domain(title="Ribbon Field latency audit", workspace="/opt/projects/ribbon-field"),
            "infra",
        )
        self.assertEqual(
            triage_metadata.infer_domain(title="HSK 4 Mandarin practice deck"),
            "learning",
        )
        self.assertEqual(
            triage_metadata.infer_domain(title="Chicago apartment lease renewal"),
            "life",
        )
        self.assertEqual(
            triage_metadata.infer_domain(title="Holiday Lab proof-of-life kernel"),
            "meta",
        )
        self.assertEqual(
            triage_metadata.infer_domain(title="Combinatorics conjecture disproof"),
            "research",
        )
        self.assertEqual(
            triage_metadata.infer_work_type(kind="delivery", title="Interactive prototype demo"),
            "prototype",
        )
        self.assertEqual(
            triage_metadata.infer_work_type(kind="delivery", title="Architecture audit and findings"),
            "exploratory",
        )
        self.assertEqual(
            triage_metadata.infer_work_type(
                kind="delivery", title="Ship billing fix", has_recommended_default=True, has_decision=True,
            ),
            "staff_work",
        )
        self.assertEqual(
            triage_metadata.infer_work_type(kind="operation", title="Daily health monitor", state="on_track"),
            "standing",
        )

    def test_is_snooze_active(self):
        now = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
        self.assertTrue(triage_metadata.is_snooze_active({"type": "snoozed", "snooze_until": "2026-12-01T09:00:00Z"}, now=now))
        self.assertFalse(triage_metadata.is_snooze_active({"type": "snoozed", "snooze_until": "2026-11-30T11:59:00Z"}, now=now))
        self.assertFalse(triage_metadata.is_snooze_active({"type": "snoozed", "snooze_until": "bad-date"}, now=now))
        self.assertFalse(triage_metadata.is_snooze_active({"type": "later"}, now=now))


class UnifiedTriageWorkspace(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.reports = StatusReports(self.root)
        self.deliveries = Deliveries(self.root)

    def register(self, document, **origin):
        origin.setdefault("workspace", "/work/holdco")
        return register(document, render(document), root=self.root, **origin)

    def publish(self, document=None, **arguments):
        arguments.setdefault("workspace", "/work/ribbon-field")
        return delivery_store.publish(document or make_delivery(), root=self.root, **arguments)

    def serve(self):
        server = make_server(
            self.root,
            0,
            ask_reader=AskReader(lambda: {"available": False, "reason": "Offline", "asks": []}),
            ask_resolver=lambda *a, **k: (_ for _ in ()).throw(StatusError("no asks")),
            ask_replier=lambda *a, **k: (_ for _ in ()).throw(StatusError("no asks")),
        )
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_port
        self.token = json.loads(self.request("/api/config")[2])["token"]
        return server

    def request(self, path, body=None, *, method=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            headers = {"Origin": f"http://127.0.0.1:{self.port}", "X-Status-Token": getattr(self, "token", "")}
            if body is not None:
                headers["Content-Type"] = "application/json"
            connection.request(
                method or ("GET" if body is None else "POST"),
                path,
                body=None if body is None else json.dumps(body),
                headers=headers,
            )
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()


class ReportMetadataAndOperationTriageTests(UnifiedTriageWorkspace):
    def test_report_renders_and_persists_explicit_metadata(self):
        doc = make_report(
            work_type="staff_work",
            domain="income",
            impact="high",
            impact_note="Locks Q4 cash flow",
            effort_minutes=8,
            deadline="2026-12-03T17:00:00Z",
        )
        html = render(doc)
        self.assertIn("<span>Income</span><span>Staff work</span><span>~", html)
        self.assertIn("High impact", html)
        self.assertIn("Due ", html)

        report_id = self.register(doc, agent="billing-agent")
        manifest = json.loads((self.root / "reports" / report_id / "manifest.json").read_text())
        self.assertEqual(manifest["work_type"], "staff_work")
        self.assertEqual(manifest["domain"], "income")
        self.assertEqual(manifest["impact"], "high")
        self.assertEqual(manifest["effort_minutes"], 8)

        operations = self.reports.operations()["operations"]
        self.assertEqual(len(operations), 1)
        op = operations[0]
        self.assertEqual(op["work_type"], "staff_work")
        self.assertEqual(op["domain"], "income")
        self.assertEqual(op["impact"], "high")
        self.assertGreaterEqual(op["total_minutes"], 9)

    def test_operation_triage_lifecycle_and_version_superseding(self):
        v1 = self.register(make_report("v1", work_type="exploratory", domain="research"), agent="lab-agent")

        # Absorb
        absorbed = self.reports.triage(v1, "absorb", note="Good findings")
        self.assertEqual(absorbed["triage"]["type"], "absorbed")
        self.assertIsNone(self.reports.operations()["operations"][0]["dismissed_at"])

        # Later persists across a newer version
        later = self.reports.triage(v1, "later")
        self.assertEqual(later["triage"]["type"], "later")

        v2 = self.register(make_report("v2", work_type="exploratory", domain="research"), agent="lab-agent")
        op_after_v2 = self.reports.operations()["operations"][0]
        self.assertEqual(op_after_v2["triage"]["type"], "later")

        # Cannot triage an older version
        with self.assertRaises(ResponseConflict):
            self.reports.triage(v1, "dismiss")

        # Snooze with future timestamp is active; expired snooze wakes up
        future = (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        snoozed = self.reports.triage(v2, "snooze", snooze_until=future)
        self.assertEqual(snoozed["triage"]["type"], "snoozed")
        self.assertEqual(snoozed["triage"]["snooze_until"], future.replace("Z", "+00:00"))

        past = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.reports.triage(v2, "snooze", snooze_until=past)
        self.assertIsNone(self.reports.operations()["operations"][0]["triage"])

        # Dismiss syncs legacy dismissed flag and is cleared by newer version
        dismissed = self.reports.triage(v2, "dismiss")
        self.assertEqual(dismissed["triage"]["type"], "dismissed")
        self.assertIsNotNone(self.reports.operations()["operations"][0]["dismissed_at"])

        v3 = self.register(make_report("v3", work_type="exploratory", domain="research"), agent="lab-agent")
        op_after_v3 = self.reports.operations()["operations"][0]
        self.assertIsNone(op_after_v3["triage"])
        self.assertIsNone(op_after_v3["dismissed_at"])

        # Reopen clears absorbed
        self.reports.triage(v3, "absorb")
        reopened = self.reports.triage(v3, "reopen")
        self.assertIsNone(reopened["triage"])


class DeliveryTriageAndApiTests(UnifiedTriageWorkspace):
    def test_delivery_metadata_and_triage_states(self):
        delivery_id = self.publish(make_delivery(
            work_type="staff_work",
            domain="infra",
            impact="high",
            impact_note="Prevents lost replies",
            effort_minutes=5,
            deadline="2026-12-04T18:00:00Z",
        ))
        published = self.deliveries.record(delivery_id)
        self.assertEqual(published["work_type"], "staff_work")
        self.assertEqual(published["domain"], "infra")
        self.assertEqual(published["impact"], "high")
        self.assertGreaterEqual(published["total_minutes"], 6)

        # Absorb
        absorbed = self.deliveries.respond(delivery_id, "absorb", note="Reviewed and noted")
        self.assertEqual(absorbed["response"]["type"], "absorbed")
        self.assertEqual(absorbed["response"]["note"], "Reviewed and noted")

        # Later
        later = self.deliveries.respond(delivery_id, "later")
        self.assertEqual(later["response"]["type"], "later")

        # Snooze active vs expired
        future = (datetime.now(timezone.utc) + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        snoozed = self.deliveries.respond(delivery_id, "snooze", snooze_until=future)
        self.assertEqual(snoozed["response"]["type"], "snoozed")
        self.assertEqual(snoozed["response"]["snooze_until"], future.replace("Z", "+00:00"))

        past = (datetime.now(timezone.utc) - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.deliveries.respond(delivery_id, "snooze", snooze_until=past)
        reloaded = self.deliveries.record(delivery_id)
        self.assertIsNone(reloaded["response"])

        # Missing snooze_until rejected
        with self.assertRaises(StatusError):
            self.deliveries.respond(delivery_id, "snooze")

        # Usage summary includes new outcome counts when present
        self.deliveries.respond(delivery_id, "absorb")
        now = datetime.now(timezone.utc)
        summary = summarize(
            self.reports,
            self.deliveries,
            UsageEvents(self.root).read(),
            since=now - timedelta(days=1),
            until=now + timedelta(days=1),
            zone=timezone.utc,
        )
        self.assertEqual(summary["proactive_deliveries"]["counts"]["absorbed"], 1)

    def test_http_endpoints_and_read_responses_cli(self):
        self.serve()
        rep_id = self.register(make_report(work_type="prototype", domain="research", impact="medium", effort_minutes=12), agent="lab")
        dlv_id = self.publish(make_delivery(work_type="staff_work", domain="infra", impact="high", effort_minutes=5))

        # Health reports version 6
        status, _, body = self.request("/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["version"], 6)

        # POST /api/operation-triage
        status, _, body = self.request("/api/operation-triage", {"id": rep_id, "action": "later"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["triage"]["type"], "later")

        # Missing snooze_until returns 400
        status, _, _ = self.request("/api/operation-triage", {"id": rep_id, "action": "snooze"})
        self.assertEqual(status, 400)

        # POST /api/delivery-response with snooze
        future = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        status, _, body = self.request("/api/delivery-response", {"id": dlv_id, "action": "snooze", "snooze_until": future})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["response"]["type"], "snoozed")

        # GET /api/review returns enriched metadata and triage
        status, _, body = self.request("/api/review")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["operations"][0]["triage"]["type"], "later")
        self.assertEqual(payload["operations"][0]["work_type"], "prototype")
        self.assertEqual(payload["deliveries"][0]["response"]["type"], "snoozed")
        self.assertEqual(payload["deliveries"][0]["domain"], "infra")

        # Delivery HTML shows metadata line; report HTML has #operation-triage
        status, _, dlv_html = self.request(f"/deliveries/{dlv_id}")
        self.assertEqual(status, 200)
        self.assertIn(b"<span>Infra</span>", dlv_html)
        self.assertIn(b"<span>Staff work</span>", dlv_html)
        self.assertIn(b"High impact", dlv_html)

        status, _, rep_html = self.request(f"/reports/{rep_id}")
        self.assertEqual(status, 200)
        self.assertIn(b'id="operation-triage"', rep_html)

        # read_responses.py CLI surfaces new fields
        cli_dlv = subprocess.run(
            [sys.executable, str(SCRIPTS / "read_responses.py"), "--inbox", str(self.root), "--delivery", dlv_id],
            capture_output=True, text=True, check=True,
        )
        rows = json.loads(cli_dlv.stdout)["deliveries"]
        self.assertEqual(rows[0]["work_type"], "staff_work")
        self.assertEqual(rows[0]["domain"], "infra")
        self.assertEqual(rows[0]["response"]["type"], "snoozed")

        cli_rep = subprocess.run(
            [sys.executable, str(SCRIPTS / "read_responses.py"), "--inbox", str(self.root), "--report", rep_id],
            capture_output=True, text=True, check=True,
        )
        rep_out = json.loads(cli_rep.stdout)["responses"][0]
        self.assertEqual(rep_out["triage"]["type"], "later")


if __name__ == "__main__":
    unittest.main()
