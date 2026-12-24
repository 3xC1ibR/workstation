"""Operational plans in report sections, delivery pages and review cards."""
from html import escape
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_status import render, validate as validate_report
from card_text import card, draft_delivery, draft_report, plan_text
from delivery_store import MANIFEST_LIMIT, publish, validate as validate_delivery
from report_blocks import render_plan_diffs
from report_checks import check_delivery_gates, check_report_gates
from review_pages import delivery_page


REPORT = {"title": "Night shift", "subject": "Operations", "generated_at": "2026-12-10T08:00:00Z",
          "summary": "Adjust the overnight review schedule."}
DELIVERY = {"title": REPORT["title"], "summary": REPORT["summary"]}
ROWS = [
    {"action": "add", "target": "Fallback check", "proposed": "Daily"},
    {"action": "modify", "target": "Review start", "current": "02:00", "proposed": "02:15"},
    {"action": "replace", "target": "Wake trigger", "current": "Timer", "proposed": "Completion event",
     "owner": "Operations", "scope": "Night shift", "effect": "Review starts when the backup finishes."},
    {"action": "remove", "target": "Hourly scan", "current": "Every hour"},
    {"action": "unchanged", "target": "Backup deadline"},
]


class PlanDiffTests(unittest.TestCase):
    def test_every_action_renders_in_order_and_is_counted_once(self):
        plan = {"title": "Review schedule", "summary": "Three checks change timing.", "changes": ROWS}
        report = {**REPORT, "plan_diffs": [plan]}
        validate_report(report)
        markup = render_plan_diffs(report)
        for count in ["1 addition", "1 update", "1 replacement", "1 removal", "1 unchanged"]:
            self.assertEqual(markup.count(count), 1)
        self.assertEqual(sorted(ROWS, key=lambda row: markup.index(row["target"])), ROWS)
        for value in (plan["title"], plan["summary"], "Operations", "Night shift", ROWS[2]["effect"]):
            self.assertIn(value, markup)
        self.assertEqual(markup.count("<dt>Now</dt>"), 3)
        self.assertEqual(markup.count("<dt>Proposed</dt>"), 3)
        self.assertIn(markup, render(report))

    def test_card_combines_top_level_and_section_counts_without_repeating_details(self):
        add = {"changes": [ROWS[0]]}
        report = {**REPORT, "plan_diffs": [add], "sections": [
            {"title": "Fallbacks", "plan_diff": add},
            {"title": "Optional detail", "collapsed": True, "plan_diffs": [{"changes": [ROWS[1]]}, add]}]}
        markup = render(report)
        self.assertEqual(markup.count('class="plan-diff"'), 4)
        disclosed = markup.split("<details><summary>Optional detail</summary>", 1)[1].split("</details>", 1)[0]
        self.assertEqual(disclosed.count('class="plan-diff"'), 2)
        self.assertNotIn("0 unchanged", markup)
        summary = card(draft_report(report), "operation")
        self.assertIn("Change plan · 3 additions · 1 update", summary)
        self.assertNotIn(ROWS[0]["proposed"], summary)

    def test_delivery_page_and_card_accept_both_forms(self):
        plan = {"changes": [ROWS[2]]}
        for field, value in (("plan_diff", plan), ("plan_diffs", [plan, plan])):
            with self.subTest(field=field):
                document = {**DELIVERY, field: value}
                validate_delivery(document)
                record = draft_delivery(document)
                record.update(id="preview", series="preview", version_count=1, attachments=[], versions=[],
                              received_at=REPORT["generated_at"], interactive=None)
                markup = delivery_page(SimpleNamespace(base=""), record, body=None)
                self.assertIn(render_plan_diffs(document), markup)
                self.assertLess(markup.index('class="plan-diff"'), markup.index('id="delivery-decision"'))
                count = 1 if field == "plan_diff" else 2
                self.assertIn(f"Change plan · {count} replacement" + ("s" if count > 1 else ""), card(record, "delivery"))

    def test_documents_without_plans_need_no_migration(self):
        for item, kind in ((draft_report(REPORT), "operation"), (draft_delivery(DELIVERY), "delivery")):
            self.assertNotIn("plan_summary", item)
            self.assertNotIn("Change plan", card(item, kind))
        self.assertEqual(render_plan_diffs(REPORT), "")

    def test_required_states_target_action_and_nonempty_lists(self):
        invalid = [
            {"plan_diffs": None}, {"plan_diff": []}, {"plan_diffs": [None]},
            {"plan_diff": {"changes": []}}, {"plan_diff": {"changes": "row"}},
            {"plan_diff": {"unknown": "field", "changes": ROWS}},
            {"plan_diff": {"summary": False, "changes": ROWS}},
            {"plan_diff": {"title": " ", "changes": ROWS}},
        ]
        bad_rows = [None, {}, {"target": "Job", "action": "restart"}, {"target": "Job", "action": []},
                    {**ROWS[0], "target": " "}, {**ROWS[0], "owner": 3}, {**ROWS[0], "unknown": "field"}]
        for row in ROWS:
            for key in row.keys() & {"target", "current", "proposed"}:
                bad_rows.append({field: value for field, value in row.items() if field != key})
        invalid.extend({"plan_diff": {"changes": [row]}} for row in bad_rows)
        for fields in invalid:
            section = {**REPORT, "sections": [{"title": "Review", **fields}]}
            delivery = {**DELIVERY, **fields}
            for validate, gates, document in ((validate_report, check_report_gates, section),
                                              (validate_delivery, check_delivery_gates, delivery)):
                with self.subTest(validate=validate, fields=fields):
                    with self.assertRaises(ValueError):
                        validate(document)
                    blocking, _ = gates(document)
                    self.assertTrue(any("plan_diff" in issue for issue in blocking))

    def test_oversized_delivery_plan_is_refused_before_a_version_is_retained(self):
        row = {**ROWS[0], "proposed": "é" * (MANIFEST_LIMIT // 2)}
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(ValueError, "256 KiB"):
                publish({**DELIVERY, "plan_diff": {"changes": [row]}}, root=root, workspace="preview")
            self.assertEqual(list((root / "deliveries").iterdir()), [])

    def test_author_text_is_escaped_in_every_field(self):
        literal = '<em title="quoted">A & B</em>'
        row = {key: literal for key in ("target", "current", "proposed", "scope", "owner", "effect")}
        markup = render_plan_diffs({"plan_diff": {"title": literal, "summary": literal,
                                                  "changes": [{"action": "replace", **row}]}})
        self.assertEqual(markup.count(escape(literal)), 8)
        self.assertNotIn("<em", markup)

    def test_identifier_gate_covers_all_visible_fields_and_locations(self):
        identifier = "i-abcdef0123456789"
        for key in ("title", "summary", "target", "scope", "owner", "current", "proposed", "effect"):
            row = dict(ROWS[2])
            plan = {"changes": [row]}
            (plan if key in ("title", "summary") else row)[key] = identifier
            for gates, document in (
                (check_report_gates, {**REPORT, "plan_diffs": [plan]}),
                (check_report_gates, {**REPORT, "sections": [{"title": "Review", "plan_diff": plan}]}),
                (check_delivery_gates, {**DELIVERY, "plan_diff": plan}),
            ):
                with self.subTest(field=key, gates=gates):
                    blocking, _ = gates(document)
                    self.assertTrue(any("raw identifiers" in issue for issue in blocking))

    def test_row_summary_is_accepted_and_its_absence_or_length_is_flagged(self):
        summarized = {**ROWS[2], "summary": "Start the review when the backup finishes."}
        wordy = {**ROWS[1], "summary": " ".join(["word"] * 21)}
        plan = {"changes": [summarized, wordy, ROWS[3], ROWS[4]]}
        for validate, gates, document in (
            (validate_report, check_report_gates, {**REPORT, "plan_diffs": [plan]}),
            (validate_delivery, check_delivery_gates, {**DELIVERY, "plan_diff": plan}),
        ):
            with self.subTest(gates=gates):
                validate(document)
                blocking, advisory = gates(document)
                self.assertEqual([issue for issue in blocking if "changes[" in issue], [])
                flagged = [issue for issue in advisory if ".changes[" in issue]
                self.assertEqual(len(flagged), 2)
                self.assertIn("changes[1].summary has 21 words", flagged[0])
                self.assertIn("changes[2] has no summary", flagged[1])
        with self.assertRaisesRegex(ValueError, "summary must be nonempty text"):
            validate_delivery({**DELIVERY, "plan_diff": {"changes": [{**ROWS[0], "summary": " "}]}})

    def test_row_summary_leads_the_row_and_folds_its_values_into_a_native_disclosure(self):
        summary = "Start the review when the backup finishes, not at a fixed hour."
        literal = '<b>A & B</b>'
        plan = {"changes": [{**ROWS[2], "summary": summary}, ROWS[1], {**ROWS[0], "summary": literal}]}
        markup = render_plan_diffs({**REPORT, "plan_diffs": [plan]})
        rows = markup.split("<li data-row=")[1:]
        summarized, legacy, escaped = rows
        # The summary follows the target and precedes the kind line and the values, which open from Details.
        self.assertIn(f'<p class="plan-row-summary">{summary}</p>', summarized)
        self.assertLess(summarized.index("Wake trigger"), summarized.index(summary))
        self.assertLess(summarized.index(summary), summarized.index('class="plan-subline"'))
        self.assertIn('<details class="plan-static-details"><summary>Details</summary><dl class="plan-states">', summarized)
        for value in (ROWS[2]["current"], ROWS[2]["proposed"], ROWS[2]["effect"]):
            self.assertIn(value, summarized.split("<details", 1)[1])
        # A row written without a summary keeps its values in view, with no disclosure and no invented line.
        self.assertNotIn("plan-row-summary", legacy)
        self.assertNotIn("<details", legacy)
        self.assertIn("<dt>Now</dt><dd>02:00</dd>", legacy)
        self.assertIn(f'<p class="plan-row-summary">{escape(literal)}</p>', escaped)
        self.assertNotIn("<b>", markup)

    def test_internal_draft_version_changelogs_are_blocked_from_plan_diffs(self):
        for bad_header in (
            {"title": "What Fable changed from draft v1 to v2"},
            {"title": "Prompt revisions", "summary": "Key fixes from v1 to v2 before launch."},
            {"title": "Draft v1 -> v2 diff"},
        ):
            plan = {**bad_header, "changes": [ROWS[2]]}
            for gates, document in (
                (check_report_gates, {**REPORT, "plan_diffs": [plan]}),
                (check_delivery_gates, {**DELIVERY, "plan_diff": plan}),
            ):
                with self.subTest(header=bad_header, gates=gates):
                    blocking, _ = gates(document)
                    self.assertTrue(any("internal draft/version edits" in issue for issue in blocking))

    def test_plan_text_exposes_editable_rows_for_fresh_reader_audit(self):
        plan = {"title": "Overnight workstreams", "summary": "Toggle any row before approving.", "changes": ROWS[:3]}
        rendered = plan_text({**REPORT, "plan_diffs": [plan]})
        for expected in ("Editable change plan", "Overnight workstreams", "Fallback check: Daily",
                         "Review start: 02:00 -> 02:15", "Wake trigger: Timer -> Completion event"):
            self.assertIn(expected, rendered)
        summarized = {"changes": [{**ROWS[1], "summary": "Start the review 15 minutes later."}]}
        self.assertIn("Start the review 15 minutes later.", plan_text({**REPORT, "plan_diffs": [summarized]}))
        self.assertEqual(plan_text(REPORT), "")
