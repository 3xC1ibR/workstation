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

    def test_labels_are_the_authors_own_and_never_inferred_from_words(self):
        self.assertFalse(hasattr(triage_metadata, "infer_domain"))
        self.assertFalse(hasattr(triage_metadata, "infer_work_type"))
        operation = triage_metadata.enrich_operation(
            {"title": "HoldCo pipeline review", "summary": "Daily health monitor.", "state": "on_track"})
        self.assertIsNone(operation["domain"])
        self.assertIsNone(operation["work_type"])
        delivery = triage_metadata.enrich_delivery(
            {"title": "Interactive prototype demo", "summary": "A Mandarin practice deck.", "recommended_default": "Ship it."})
        self.assertIsNone(delivery["domain"])
        self.assertIsNone(delivery["work_type"])
        labelled = triage_metadata.enrich_operation({"title": "Lease renewal", "domain": "life", "work_type": "standing"})
        self.assertEqual((labelled["domain"], labelled["work_type"]), ("life", "standing"))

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
        self.sent = []
        server = make_server(
            self.root,
            0,
            ask_reader=AskReader(lambda: {"available": False, "reason": "Offline", "asks": []}),
            ask_resolver=lambda *a, **k: (_ for _ in ()).throw(StatusError("no asks")),
            ask_replier=lambda *a, **k: (_ for _ in ()).throw(StatusError("no asks")),
            message_sender=lambda session, message: self.sent.append((session, message)) or {"queued": True},   # never the real Ribbon Field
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
        self.assertIn("<span>Income</span>", html)
        self.assertNotIn("<span>Staff work</span>", html)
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

        # Close with a reason
        absorbed = self.reports.triage(v1, "absorb", note="Good findings", reason="noted")
        self.assertEqual(absorbed["triage"]["type"], "absorbed")
        self.assertEqual(absorbed["triage"]["reason"], "noted")
        self.assertEqual(absorbed["place"], "closed")
        self.assertIsNone(self.reports.operations()["operations"][0]["dismissed_at"])
        with self.assertRaises(StatusError):
            self.reports.triage(v1, "absorb", reason="because")
        with self.assertRaises(StatusError):
            self.reports.triage(v1, "snooze", snooze_until="2026-12-20T09:00:00Z", reason="noted")

        # The earlier "later" on a report that asks nothing is a saved read: no response stands
        later = self.reports.triage(v1, "later")
        self.assertIsNone(later["triage"])
        self.assertIsNotNone(later["saved_at"])

        v2 = self.register(make_report("v2", work_type="exploratory", domain="research"), agent="lab-agent")
        op_after_v2 = self.reports.operations()["operations"][0]
        self.assertIsNone(op_after_v2["triage"])
        self.assertIsNotNone(op_after_v2["saved_at"])
        self.assertEqual(op_after_v2["place"], "unread_report")

        # Cannot triage an older version
        with self.assertRaises(ResponseConflict):
            self.reports.triage(v1, "dismiss")

        # Not now with a future time is active; a past time has ended
        future = (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        snoozed = self.reports.triage(v2, "snooze", snooze_until=future)
        self.assertEqual(snoozed["triage"]["type"], "snoozed")
        self.assertEqual(snoozed["triage"]["snooze_until"], future.replace("Z", "+00:00"))
        self.assertEqual(snoozed["place"], "not_now")

        past = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.reports.triage(v2, "snooze", snooze_until=past)
        self.assertIsNone(self.reports.operations()["operations"][0]["triage"])

        # A closure stands across a version that asks nothing new
        dismissed = self.reports.triage(v2, "dismiss", reason="unwanted")
        self.assertEqual(dismissed["triage"]["type"], "dismissed")
        self.assertEqual(dismissed["triage"]["reason"], "unwanted")
        self.assertIsNotNone(self.reports.operations()["operations"][0]["dismissed_at"])

        v3 = self.register(make_report("v3", work_type="exploratory", domain="research"), agent="lab-agent")
        op_after_v3 = self.reports.operations()["operations"][0]
        self.assertEqual(op_after_v3["triage"]["type"], "dismissed")
        self.assertEqual(op_after_v3["triage"]["version"], v2)
        self.assertEqual(op_after_v3["place"], "closed")

        # A version that asks something returns the operation to him
        self.register(make_report("v4", needs_you=[{"action": "Sign the lease"}]), agent="lab-agent")
        op_after_v4 = self.reports.operations()["operations"][0]
        self.assertIsNone(op_after_v4["triage"])
        self.assertEqual(op_after_v4["place"], "needs_response")
        self.assertTrue(op_after_v4["asks"])

        # Reopen clears a response
        self.reports.triage(op_after_v4["latest"], "absorb", reason="handled")
        reopened = self.reports.triage(op_after_v4["latest"], "reopen")
        self.assertIsNone(reopened["triage"])
        self.assertEqual(reopened["place"], "needs_response")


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

        # The earlier "later" on a delivery that asks something reads as Not now for one week
        later = self.deliveries.respond(delivery_id, "later")
        self.assertEqual(later["response"]["type"], "snoozed")
        returns = triage_metadata.parse_timestamp(later["response"]["snooze_until"])
        set_aside = triage_metadata.parse_timestamp(later["response"]["at"])
        self.assertEqual(returns - set_aside, timedelta(days=7))
        self.assertEqual(later["place"], "not_now")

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

        # Health identifies the build that forwards role-owned asks.
        status, _, body = self.request("/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["version"], 14)

        # POST /api/operation-triage: close with a reason
        status, _, body = self.request("/api/operation-triage", {"id": rep_id, "action": "absorb", "reason": "noted"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["triage"]["type"], "absorbed")
        self.assertEqual(json.loads(body)["triage"]["reason"], "noted")
        status, _, _ = self.request("/api/operation-triage", {"id": rep_id, "action": "absorb", "reason": "tired"})
        self.assertEqual(status, 400)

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
        self.assertEqual(payload["operations"][0]["triage"]["type"], "absorbed")
        self.assertEqual(payload["operations"][0]["place"], "closed")
        self.assertFalse(payload["operations"][0]["asks"])
        self.assertEqual(payload["operations"][0]["work_type"], "prototype")
        self.assertEqual(payload["deliveries"][0]["response"]["type"], "snoozed")
        self.assertEqual(payload["deliveries"][0]["place"], "not_now")
        self.assertTrue(payload["deliveries"][0]["asks"])
        self.assertEqual(payload["deliveries"][0]["domain"], "infra")

        # Delivery HTML shows clean 1-line metadata; report HTML has the response panel's place and no navigation buttons
        status, _, dlv_html = self.request(f"/deliveries/{dlv_id}")
        self.assertEqual(status, 200)
        self.assertIn(b"<span>Infra</span>", dlv_html)
        self.assertNotIn(b"<span>Staff work</span>", dlv_html)

        status, _, rep_html = self.request(f"/reports/{rep_id}")
        self.assertEqual(status, 200)
        self.assertIn(b'id="item-response"', rep_html)
        self.assertNotIn(b'id="operation-triage"', rep_html)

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
        self.assertEqual(rep_out["triage"]["type"], "absorbed")
        self.assertEqual(rep_out["triage"]["reason"], "noted")
        self.assertEqual(rep_out["place"], "closed")

    def test_hold_waiting_and_operation_decision_accept_and_sheet_framing(self):
        self.serve()
        op_doc = make_report(
            work_type="staff_work",
            domain="research",
            spine={
                "what": "Evaluated candid-advisor prompt across 280 blind responses.",
                "why": "Eliminates sycophancy on personal dilemmas without hurting accuracy.",
                "call": "Adopt recipe 1 for personal-dilemma and retro prompts.",
            },
            stats=[{"label": "Responses", "value": "280"}, {"label": "Ideas", "value": "320"}],
            decisions=[{
                "question": "Adopt calibrated candid-advisor prompt?",
                "recommendation": "Adopt recipe 1 for personal-dilemma and retro agents.",
                "why": "Ranked first in 20 of 20 blocks.",
                "reversibility": "reversible",
                "confidence": "moderate",
                "options": [
                    {"label": "Adopt for dilemma & retro", "recommended": True},
                    {"label": "Adopt everywhere"},
                    {"label": "Keep current prompts"},
                ],
            }],
        )
        rep_id = self.register(op_doc, agent="ood-lab", operation="ood-lab")
        dlv_id = self.publish(make_delivery(
            spine={
                "what": "Dormant teardown cut AWS from $30/day to ~$12/day.",
                "why": "Six-item safe cleanup saves another $75/mo.",
                "call": "Apply safe cleanup bundle and add $300/mo budget alert.",
            },
        ), key="aws-cleanup", thread_id="thread-aws")

        # Accept a specific option on an Operation decision via /api/operation-triage
        status, _, body = self.request("/api/operation-triage", {"id": rep_id, "action": "accept", "choice": "Adopt everywhere", "note": "Roll out"})
        self.assertEqual(status, 200)
        op_state = json.loads(body)
        self.assertEqual(op_state["triage"]["type"], "accepted")
        self.assertEqual(op_state["triage"]["choice"], "Adopt everywhere")

        # Reply (the waiting state) on both Operation and Delivery, returning automatically when v2 arrives
        status, _, body = self.request("/api/operation-triage", {"id": rep_id, "action": "hold", "note": "Add engineering benchmark first"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["triage"]["type"], "waiting")

        # The delivery has a conversation, so its reply is recorded only with the message that reaches the agent.
        reply = {"id": dlv_id, "action": "hold", "note": "Resize Langfuse too"}
        self.assertEqual(self.request("/api/delivery-response", reply)[0], 409)
        status, _, body = self.request("/api/delivery-response", {**reply, "message": "Reply: Resize Langfuse too"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["response"]["type"], "waiting")
        self.assertEqual(self.sent, [("thread-aws", "Reply: Resize Langfuse too")])

        # Publishing v2 wakes both out of waiting back into Open
        rep_v2 = self.register({**op_doc, "generated_at": "2026-12-01T10:00:00Z", "changes": [{"text": "Added D01 benchmark", "direction": "better"}]},
                               agent="ood-lab", operation="ood-lab")
        self.assertIsNone(self.reports.operations()["operations"][0]["triage"])
        self.assertIsNotNone(self.reports.operations()["operations"][0]["surprisal_diff"])

        dlv_v2 = self.publish(make_delivery(summary="Updated with Langfuse resize.", changes=["Included Langfuse t3.large"]),
                              key="aws-cleanup", thread_id="thread-aws")
        self.assertIsNone(self.deliveries.record(dlv_v2)["response"])
        self.assertIsNotNone(self.deliveries.record(dlv_v2)["surprisal_diff"])

        # ?sheet=1 allows same-origin framing for Triage Split Sheet while standalone stays DENY
        status, headers, html_normal = self.request(f"/reports/{rep_v2}")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")
        self.assertNotIn(b'data-sheet="true"', html_normal)

        status, headers_sheet, html_sheet = self.request(f"/reports/{rep_v2}?sheet=1")
        self.assertEqual(status, 200)
        self.assertEqual(headers_sheet.get("X-Frame-Options"), "SAMEORIGIN")
        self.assertIn(b'data-sheet="true"', html_sheet)

    def test_lifecycle_sync_and_probe_runner(self):
        import sqlite3
        import lifecycle_sync
        import run_probes

        coord_db = self.root / "coord.sqlite3"
        con = sqlite3.connect(coord_db)
        con.executescript("""
            CREATE TABLE sessions (session_id TEXT PRIMARY KEY, ended_at REAL, turn_active INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE work_threads (thread_id TEXT PRIMARY KEY, attention TEXT NOT NULL DEFAULT 'now', updated_at REAL NOT NULL DEFAULT 0);
            CREATE TABLE thread_checkpoints (id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id TEXT NOT NULL, phase TEXT NOT NULL,
                summary TEXT NOT NULL, next_actor TEXT NOT NULL, created_at REAL NOT NULL);
        """)
        tid = "3b416c25-824b-463f-aaf1-6d12412ae451"
        con.execute("INSERT INTO sessions VALUES (?, ?, 0)", (tid, 1795560235.0))
        con.execute("INSERT INTO work_threads VALUES (?, 'archived', 1795560235.0)", (tid,))
        con.execute("INSERT INTO thread_checkpoints (thread_id, phase, summary, next_actor, created_at) VALUES (?, 'finished', 'Executed AWS cuts; run rate $160/mo', 'nobody', 1795406814.0)", (tid,))
        con.commit()
        con.close()

        dlv_id = self.publish(make_delivery(title="AWS bill cleanup", created_at="2026-11-22T20:00:00Z"), thread_id=tid)
        received_dt = datetime.fromisoformat(self.deliveries.record(dlv_id)["received_at"])
        discussed_iso = (received_dt + timedelta(minutes=2)).isoformat()
        checkpoint_epoch = (received_dt + timedelta(minutes=10)).timestamp()
        con2 = sqlite3.connect(coord_db)
        con2.execute("UPDATE thread_checkpoints SET created_at = ? WHERE thread_id = ?", (checkpoint_epoch, tid))
        con2.commit()
        con2.close()
        state_path = self.root / "delivery-state" / f"{dlv_id}.json"
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps({
            "read_at": discussed_iso,
            "read_version": dlv_id,
            "response": None,
            "discussed_at": discussed_iso,
            "history": [{"action": "discuss", "at": discussed_iso, "version": dlv_id}],
        }))

        reconciled = lifecycle_sync.reconcile_inbox(self.root, db_path=coord_db, apply=True)
        self.assertEqual(reconciled["count"], 1)
        self.assertEqual(self.deliveries.record(dlv_id)["response"]["type"], "absorbed")
        self.assertIn("$160/mo", self.deliveries.record(dlv_id)["response"]["note"])

        # Deterministic probe runner attaches fresh probe metrics to operation
        self.register(make_report(title="1099 Bridge funnel"), agent="holdco", operation="holdco-1099-bridge")
        probe_spec = {
            "operation": "holdco-1099-bridge",
            "label": "1099 Bridge live probe",
            "command": [sys.executable, "-c", 'import json; print(json.dumps({"metrics": [{"label": "Ad spend", "value": "$75.35"}], "alert": False}))'],
        }
        res = run_probes.execute_probe(probe_spec, inbox=self.root)
        self.assertTrue(res["ok"])
        op = self.reports.operations()["operations"][0]
        self.assertEqual(op["probe"]["metrics"][0]["value"], "$75.35")

    def test_free_text_answer_resolves_deliveries_and_operations(self):
        self.serve()
        dlv_id = self.publish(make_delivery(title="Langfuse sizing", recommended_default="Keep t3.xlarge"),
                              key="langfuse-sizing", thread_id="thread-lf")
        # Empty answer is rejected
        status, _, _ = self.request("/api/delivery-response", {"id": dlv_id, "action": "answer", "note": "   "})
        self.assertEqual(status, 400)
        # Nonempty free-text answer resolves as type="answered"
        status, _, body = self.request("/api/delivery-response", {"id": dlv_id, "action": "answer", "note": "Cap at t3.medium after Friday"})
        self.assertEqual(status, 200)
        resp = json.loads(body)["response"]
        self.assertEqual((resp["type"], resp["choice"], resp["note"]), ("answered", None, "Cap at t3.medium after Friday"))

        # Works on operations both with and without structured decisions
        rep_plain = self.register(make_report(title="Weekly infra sweep"), agent="steward", operation="infra-sweep")
        status, _, op_body = self.request("/api/operation-triage", {"id": rep_plain, "action": "answer", "note": "Skip S3 lifecycle changes this week"})
        self.assertEqual(status, 200)
        triage = json.loads(op_body)["triage"]
        self.assertEqual((triage["type"], triage["choice"], triage["note"]), ("answered", None, "Skip S3 lifecycle changes this week"))


if __name__ == "__main__":
    unittest.main()
