"""Tests for Brief posture rendering, expandable interactive frames, shared-thread ask isolation, and phone-link gates."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ask_relations import asks_by_item, link_asks
from build_status import render, validate
from register_status import register
from report_checks import check_delivery_gates, check_report_gates
from review_pages import Addresses, interactive_section
from ribbon_field_asks import for_operation, shared_threads
from status_store import StatusReports


def sample_decision(question="Which approach should we prepare?", ask=None):
    record = {
        "question": question,
        "recommendation": "Prepare the small-organization safety check kit",
        "why": "Cleanest non-commercial fit with a working prototype and zero overlap with commercial products.",
        "reversibility": "reversible",
        "confidence": "moderate",
        "options": [
            {"label": "Small-org safety check kit", "recommended": True, "summary": "Daily harmless test cases.", "upside": "Clean fit.", "downside": "No partner yet."},
            {"label": "Reliability observatory", "summary": "Anonymized agent session logs.", "upside": "Unique dataset.", "downside": "Privacy review."},
        ],
    }
    if ask is not None:
        record["ask"] = ask
    return record


class BriefAndIsolationTests(unittest.TestCase):
    def test_brief_renders_context_and_primary_links_before_decision_without_folding(self):
        document = {
            "title": "Mozilla Fellowship: 2027 application brief",
            "subject": "Mozilla Foundation Fellowship 2027-28",
            "generated_at": "2026-12-11T09:30:00-06:00",
            "timezone": "America/Chicago",
            "posture": "brief",
            "domain": "income",
            "work_type": "staff_work",
            "summary": "Mozilla picks 10 Fellows for a 1-year remote fellowship paying up to $125,000, due Thursday Dec 17.",
            "links": [
                {"label": "2027 Call for Applications", "location": "https://www.mozillafoundation.org/en/what-we-do/grantmaking/fellowship/2027-call-for-applications/"},
                {"label": "Application Form", "location": "https://mzl.la/fellowshipsLOI"},
            ],
            "sections": [
                {"title": "What applying requires", "text": "Submit a short Letter of Intent in your own words by [Dec 17](https://mzl.la/fellowshipsLOI)."},
                {"title": "Approaches you could pitch", "columns": ["Approach", "Tradeoff"], "rows": [["Safety kit", "See [guide](https://example.org/guide)"]]},
            ],
            "decisions": [sample_decision()],
            "sources": [{"label": "Full research notes", "location": "https://machine.example.ts.net/reader/mozilla"}],
        }
        validate(document)
        blocking, advisory = check_report_gates(document, operation=True)
        self.assertEqual(blocking, [])
        self.assertEqual(advisory, [])

        embedded = interactive_section({"kind": "document", "address": None}, "/reports/abc/interactive", document["title"], None, "report")
        html = render(
            document,
            page={
                "base": "",
                "scripts": (),
                "configuration": {},
                "navigation": "",
                "after_current_work": "",
                "after_responses": embedded,
                "resolve": lambda _: None,
            },
        )
        self.assertIn('class="sheet sheet-brief"', html)
        self.assertIn('href="#operation-decisions">Decision ↓</a>', html)
        self.assertIn('<nav class="primary-links"', html)
        self.assertIn('<a href="https://mzl.la/fellowshipsLOI" rel="noreferrer noopener">Dec 17</a>', html)
        self.assertIn('<a href="https://example.org/guide" rel="noreferrer noopener">guide</a>', html)
        self.assertNotIn('class="written-report"', html)
        self.assertLess(html.index("What applying requires"), html.index('id="operation-decisions"'))
        self.assertLess(html.index("Approaches you could pitch"), html.index('id="operation-decisions"'))
        self.assertLess(html.index("What applying requires"), html.index('id="embedded-document"'))
        self.assertIn("Open full screen ↗", html)
        self.assertIn("embedded-expand", html)

    def test_brief_and_report_gates_reject_local_paths_sausage_notices_and_competing_asks(self):
        flawed = {
            "title": "Mozilla Fellowship: application brief",
            "subject": "Mozilla Fellowship",
            "generated_at": "2026-12-11T09:30:00-06:00",
            "posture": "brief",
            "summary": "Choose a project before Thursday Dec 17.",
            "stats": [{"label": "Live daily audit cost", "value": "$0.0015–$0.0047"}],
            "plan_diffs": [{"title": "Prep plan", "changes": [{"action": "add", "target": "Stage repo", "proposed": "Local MIT repo"}]}],
            "notices": [
                {"title": "Public-surface safety verified (0 changes by this run)", "text": "Zero repos touched."},
                {"title": "Blind refutation caught real code flaws", "text": "Fixed 4 bugs."},
            ],
            "needs_you": [{"action": "Verify IP rules", "link": "/opt/projects/out/mozilla/authoring_kit.md"}],
            "decisions": [sample_decision("First question?"), sample_decision("Second question?")],
            "sources": [{"label": "Master Plan", "location": "/opt/projects/out/mozilla/PLAN.md"}],
        }
        blocking, _ = check_report_gates(flawed)
        joined = "\n".join(blocking)
        self.assertIn("unclickable local filesystem path", joined)
        self.assertIn("no sausage-making", joined)
        self.assertIn("sub-cent cost", joined)
        self.assertIn("omit top-level plan_diffs", joined)
        self.assertIn("at most one ask block", joined)
        self.assertIn("has 2 decisions", joined)

        delivery_blocking, _ = check_delivery_gates(
            {
                "title": "Mozilla packet",
                "summary": "Short summary.",
                "links": [
                    {"label": "Attached file", "target": "worksheet.md"},
                    {"label": "Unreachable file", "target": "/opt/projects/out/mozilla/PLAN.md"},
                ],
            },
            attachments=["worksheet.md"],
        )
        self.assertEqual(len(delivery_blocking), 1)
        self.assertIn("/opt/projects/out/mozilla/PLAN.md", delivery_blocking[0])

    def test_shared_standing_thread_never_leaks_unrelated_asks_into_operation(self):
        with tempfile.TemporaryDirectory() as root:
            first_doc = {
                "title": "Shared Agenda Migration",
                "subject": "agenda",
                "generated_at": "2026-12-10T10:00:00Z",
                "summary": "Done.",
            }
            mozilla_v1 = {
                "title": "Mozilla Kickoff",
                "subject": "mozilla",
                "generated_at": "2026-12-10T21:00:00Z",
                "summary": "Kickoff.",
            }
            mozilla_v2 = {
                "title": "Mozilla Brief",
                "subject": "mozilla",
                "generated_at": "2026-12-11T01:00:00Z",
                "summary": "Ready.",
                "decisions": [sample_decision(ask="163")],
            }
            register(first_doc, render(first_doc), workspace="/opt/projects", agent="rook", thread_id="standing-rook", operation="agenda-op", root=root)
            register(mozilla_v1, render(mozilla_v1), workspace="/opt/projects", agent="rook", thread_id="standing-rook", operation="mozilla-op", root=root)
            moz_report_id = register(mozilla_v2, render(mozilla_v2), workspace="/opt/projects", agent=None, thread_id="mozilla-worker", operation="mozilla-op", root=root)

            operations = StatusReports(root).operations()["operations"]
            self.assertEqual(shared_threads(operations), {"standing-rook"})
            mozilla_op = next(op for op in operations if op["origin"].get("operation") == "mozilla-op")

            asks = [
                {"id": 101, "status": "resolved", "session_id": "standing-rook", "thread_id": "standing-rook", "title": "Daily Retro", "link": None, "context": None, "cwd": "/opt/projects"},
                {"id": 102, "status": "resolved", "session_id": "standing-rook", "thread_id": "standing-rook", "title": "Smart plug dock", "link": None, "context": None, "cwd": "/opt/projects"},
                {"id": 163, "status": "open", "session_id": "standing-rook", "thread_id": "standing-rook", "title": "Pick Mozilla approach", "link": None, "context": None, "cwd": "/opt/projects"},
                {"id": 164, "status": "withdrawn", "session_id": "mozilla-worker", "thread_id": "mozilla-worker", "title": "Dedicated worker ask", "link": None, "context": None, "cwd": "/opt/projects"},
                {"id": 165, "status": "open", "session_id": "standing-rook", "thread_id": "standing-rook", "title": "Explicit URL ask", "link": f"http://127.0.0.1:8766/reports/{moz_report_id}", "context": None, "cwd": "/opt/projects"},
            ]
            addresses = Addresses("", None, {"http://127.0.0.1:8766"})
            linked = link_asks(asks, operations, [], addresses)
            by_item = asks_by_item(linked)
            moz_asks = [ask["id"] for ask in by_item["/operations/" + mozilla_op["id"]]]
            self.assertEqual(moz_asks, [163, 164, 165])

            direct = [ask["id"] for ask in for_operation(asks, mozilla_op, shared={"/opt/projects"}, shared_conversations=shared_threads(operations))]
            self.assertEqual(direct, [163, 164])


if __name__ == "__main__":
    unittest.main()
