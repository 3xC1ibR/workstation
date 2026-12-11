"""Verifications for period attribution, deduplication, and valuation."""
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
import gzip
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import report_subscription_utilization as report


def write_rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


def codex_record(kind, when, **payload):
    return {"type": kind, "timestamp": when, "payload": payload}


class SubscriptionUtilizationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.date = "2026-12-07T12:00:00Z"
        self.end = report.epoch(self.date)
        self.begin = self.end - 7 * report.DAY
        self.rates = report.currency_rates(Path(report.__file__).with_name("subscription_api_rates.json"))

    def test_codex_fork_and_cumulative_duplicates(self):
        path = self.root / "rollout.jsonl"
        counts = dict(zip(report.COUNTERS, (200, 150, 18, 7, 218)))
        info = {"last_token_usage": counts, "total_token_usage": counts, "last_usage_includes_reasoning": True}
        child, ancestor = "2026-12-07T11:00:00Z", "2026-12-07T10:00:00Z"
        events = [
            codex_record("session_meta", child, id="child", forked_from_id="parent", timestamp=child,
                         model_provider="openai"),
            codex_record("session_meta", ancestor, id="parent"),
            codex_record("event_msg", ancestor, type="token_count", info=info),
            codex_record("turn_context", child, model="gpt-6.2-sol", turn_id="turn"),
            codex_record("event_msg", child, type="token_count",
                         info={**info, "total_token_usage": {key: 2 * value for key, value in counts.items()}},
                         rate_limits={"plan_type": "pro"}),
        ]
        events.append({**events[-1], "timestamp": "2026-12-07T11:01:00Z"})
        write_rows(path, events)
        audit = Counter()
        readings, _ = report.scan_codex([path], {}, self.begin, self.end, audit)
        self.assertEqual(len(readings), 1)
        self.assertEqual(readings[0].native, "child")
        self.assertEqual(readings[0].uncached_input, 50)
        self.assertEqual(readings[0].reasoning, 7)
        self.assertEqual(readings[0].access, "Subscription indicated")
        self.assertEqual(audit["copied fork observations excluded"], 1)
        self.assertEqual(audit["unchanged cumulative counters"], 1)

    def test_codex_legacy_output_adds_reasoning_once(self):
        counts = dict(zip(report.COUNTERS, (50, 20, 7, 3, 60)))
        self.assertEqual(report.codex_meter(counts, counts, {}, None, Counter()), (30, 20, 0, 10, 3))

    def test_claude_dedup_preserves_sidechain_and_exact_cache_ttl(self):
        first, second = self.root / "original.jsonl", self.root / "copy.jsonl"
        usage = {"input_tokens": 9, "cache_read_input_tokens": 50, "cache_creation_input_tokens": 10,
                 "cache_creation": {"ephemeral_1h_input_tokens": 7, "ephemeral_5m_input_tokens": 3},
                 "output_tokens": 2, "output_tokens_details": {"thinking_tokens": 1}}
        original = {"type": "assistant", "timestamp": "2026-12-07T10:00:00Z",
                    "sessionId": "original", "isSidechain": True,
                    "message": {"id": "record", "model": "claude-opus-5-5", "usage": usage}}
        later = {**original, "timestamp": "2026-12-07T11:00:00Z", "sessionId": "copy",
                 "message": {**original["message"], "stop_reason": "end_turn",
                             "usage": {**usage, "output_tokens": 8}}}
        rejection = {"type": "assistant", "timestamp": "2026-12-06T10:00:00Z",
                     "quotaLimits": {"status": "rejected", "rateLimitType": "seven_day",
                                     "resetsAt": self.end - 10}}
        write_rows(first, [original, rejection])
        write_rows(second, [later])
        meters, windows = report.scan_claude([second, first], self.begin, self.end, Counter())
        self.assertEqual(len(meters), 1)
        self.assertEqual((meters[0].native, meters[0].output, meters[0].cache_write_1h), ("original", 8, 7))
        self.assertEqual(report.api_value(meters[0], self.rates), (Decimal(".000277"),) * 2)
        _, prior = report.summarize_windows(windows, self.end, self.begin)
        self.assertEqual(prior[0]["window"]["state"], "rejected")
        self.assertIsNone(prior[0]["peak"])

    def test_antigravity_unpriced_checkpoint_and_disjoint_input(self):
        path = self.root / "brain" / "session" / ".system_generated" / "logs" / "transcript.jsonl"
        common = {"step_index": 0, "created_at": "2026-12-07T10:00:00Z",
                  "input_tokens": 100, "cache_read_tokens": 900, "output_tokens": 20}
        write_rows(path, [{**common, "type": "PLANNER_RESPONSE", "source": "MODEL", "model": "gemini-4-neon-xhigh"},
                          {**common, "type": "CHECKPOINT", "source": "SYSTEM"}])
        conversation_dir = self.root / "conversations"
        conversation_dir.mkdir()
        connection = sqlite3.connect(conversation_dir / "session.db")
        with connection:
            connection.execute("CREATE TABLE gen_metadata (data BLOB)")
            # Generation field 4 encloses input, output, cached input, thinking and visible output.
            token_counters = bytes.fromhex("106418142884074807500d")
            generation = bytes([34, len(token_counters)]) + token_counters
            payload = bytes([10, len(generation)]) + generation + bytes([18, 1, 0])
            connection.execute("INSERT INTO gen_metadata VALUES (?)", (payload,))
        connection.close()
        meters = report.scan_antigravity({"Antigravity CLI": [path]}, self.begin, self.end, Counter())
        self.assertEqual([(row.uncached_input, row.cache_read) for row in meters], [(100, 900), (100, 900)])
        self.assertEqual([row.reasoning for row in meters], [7, None])
        self.assertEqual(report.api_value(meters[0], self.rates), (Decimal(".000735"),) * 2)
        self.assertEqual(report.api_value(meters[1], self.rates), (None, None))

    def test_codex_context_threshold_and_missing_cache(self):
        meter = report.Meter("codex", "test", "native", "event", self.end,
                             "gpt-6.2-sol", "", 100, 271900, 0, 10, 5)
        self.assertEqual(report.api_value(meter, self.rates), (Decimal(".02749"),) * 2)
        extended = report.replace(meter, cache_read=271901)
        self.assertEqual(report.api_value(extended, self.rates), (Decimal(".0549302"),) * 2)
        self.assertEqual(report.api_value(report.replace(meter, cache_read=None), self.rates), (None, None))

    def test_window_jitter_and_missing_reset(self):
        observed, reset = self.end - 200, self.end - 100
        full = report.Window("codex", "codex:primary", "Weekly", observed, reset, 100, "Codex rollout", "pro")
        jitter = report.replace(full, reset=reset + 1, used=99, observed=observed + 1)
        live = report.Window("antigravity", "3p-weekly", "Weekly", observed, None, 0, "Antigravity CLI", "")
        current, past = report.summarize_windows([full, jitter, live], self.end, self.begin)
        self.assertEqual(len(past), 1)
        self.assertEqual(past[0]["peak"], 100)
        self.assertEqual(past[0]["last_sample_seconds_before_reset"], 100)
        self.assertEqual(current, [live])
        zone = ZoneInfo("America/Chicago")
        self.assertEqual(len(report.make_periods(self.end, zone, current, {})), 3)
        self.assertEqual(report.make_periods(self.end, zone, current, {})[-1]["start"],
                         datetime(2026, 12, 1, 6, tzinfo=timezone.utc).timestamp())

    def test_billing_and_scheduled_deliverable(self):
        zone = ZoneInfo("America/Chicago")
        billing = {"codex": {"start": "2026-11-08T08:00:00-06:00", "end": "2026-12-08T08:00:00-06:00", "cost": 200}}
        periods = report.make_periods(self.end, zone, (), billing)
        thread = {"cwd": "/opt/projects/apps/demo", "domain": "application", "provider": "codex"}
        turns = {"thread": [{"started_at": self.end - 60, "completed_at": self.end - 20, "origin": "user",
                             "scheduled": True, "status": "completed", "finished": True, "turn_id": "turn"}]}
        activity, _ = report.turn_activity(turns, {"thread": thread}, periods, Path("/opt/projects"), zone)
        self.assertEqual(activity["billing-codex"]["2026-12-07"]["Standing/proactive"], [1, 1, 1])

    def test_ramble_only_includes_confirmed_ephemeral_calls(self):
        path = self.root / "usage.sqlite3"
        connection = sqlite3.connect(path)
        with connection:
            connection.execute("CREATE TABLE calls (id,started_at,purpose,provider,model,source,counts,coverage)")
            counts = json.dumps({"input_tokens": 200, "cached_input_tokens": 185, "output_tokens": 7})
            for identity, purpose, source in (("one", "triage", "Triage audit"), ("two", "other", "live")):
                connection.execute("INSERT INTO calls VALUES (?,?,?,?,?,?,?,?)",
                                   (identity, self.end - 200, purpose, "codex", "gpt-6.2-sol", source, counts, "reported"))
        connection.close()
        audit = Counter()
        meters = report.scan_ramble(path, self.begin, self.end, Path("/opt/projects"), audit)
        self.assertEqual(len(meters), 1)
        self.assertEqual((meters[0].uncached_input, meters[0].cache_read, meters[0].origin),
                         (15, 185, "Application automation"))
        self.assertIsNone(meters[0].reasoning)
        self.assertEqual(audit["calls with unverified rollout overlap"], 1)

    def test_kimi_modern_fork_compaction_and_cross_root_copies(self):
        main = self.root / "current" / "sessions" / "workspace" / "session_a" / "agents" / "main" / "wire.jsonl"
        copy = self.root / "archive" / "sessions" / "workspace" / "session_a" / "agents" / "main" / "wire.jsonl"
        child = main.parents[1] / "agent-0" / "wire.jsonl"
        header = {"type": "metadata", "protocol_version": "1.5"}
        usage = dict(zip(report.KIMI_WIRE_COUNTERS, (100, 40, 0, 20)))
        event = {"type": "usage.record", "agentId": "main", "model": "kimi-code/kimi-for-coding",
                 "usageScope": "turn", "time": int((self.end - 120) * 1000), "usage": usage}
        compacted = {**event, "usageScope": "session", "model": "kimi-code/kimi-for-coding-highspeed"}
        fork = {"type": "forked", "agentId": "main"}
        write_rows(main, [header, event, fork, event, compacted, {**event, "time": int(self.end * 1000)}])
        write_rows(copy, [header, event, fork, event, compacted])
        write_rows(child, [header, {**event, "agentId": "agent-0", "model": "K2.8 Preview",
                                   "usage": {"inputOther": 24, "output": 6}}])
        audit = Counter()
        meters = report.scan_kimi([copy, child, main], self.begin, self.end, audit)
        self.assertEqual(len(meters), 3)
        self.assertEqual(audit["duplicate requests"], 2)
        priced = {item.model: report.api_value(item, self.rates) for item in meters if item.cache_read is not None}
        self.assertEqual(priced["kimi-for-coding"], (Decimal("0.0001826"),) * 2)
        self.assertEqual(priced["kimi-for-coding-highspeed"], (Decimal("0.0003652"),) * 2)
        incomplete = next(item for item in meters if item.cache_read is None)
        self.assertEqual((incomplete.model, incomplete.output, incomplete.reasoning), ("kimi-for-coding", 6, None))
        self.assertEqual(report.api_value(incomplete, self.rates), (None, None))
        classification = report.classify_meter(incomplete, {"thread": {"cwd": "/projects/agent-coord"}},
                                               {("kimi", "session_a"): "thread"}, {}, Path("/projects"))
        self.assertEqual(classification[0], "agent-coord")

    def test_kimi_legacy_request_identity_deduplicates_fork_replay(self):
        first = self.root / "sessions" / "workspace" / "first" / "wire.jsonl"
        second = first.parents[1] / "second" / "wire.jsonl"
        event = {"timestamp": self.end - 8, "message": {"type": "StatusUpdate", "payload": {
            "message_id": "request-1", "token_usage": dict(zip(report.KIMI_LEGACY_COUNTERS, (11, 7, 0, 3))),
        }}}
        write_rows(first, [event])
        write_rows(second, [event])
        audit = Counter()
        [meter] = report.scan_kimi([first, second], self.begin, self.end, audit)
        self.assertEqual((meter.uncached_input, meter.cache_read, meter.output, meter.model), (11, 7, 3, "Unknown"))
        self.assertEqual(audit["duplicate requests"], 1)

    def test_muse_only_counts_ribbon_completion_deltas(self):
        path = self.root / "state.sqlite3"
        counters = json.dumps({"cached_input_tokens": 30, "cache_write_input_tokens": 5,
                               "input_tokens": 100, "output_tokens": 60, "reasoning_output_tokens": 7})
        with sqlite3.connect(path) as database:
            database.execute("""CREATE TABLE thread_usage_samples (
                thread_id,native_id,event_id,model,observed_at,totals_json,provider,kind,scope,source_key)""")
            database.executemany("INSERT INTO thread_usage_samples VALUES (?,?,?,?,?,?,?,?,?,?)", [
                ("rf", "native", "call", "muse-spark-1.3", self.end - 15, counters,
                 "muse", "delta", "direct", "muse:completions"),
                ("duplicate", "native", "call", "muse-spark-1.3", self.end - 15, counters,
                 "muse", "delta", "direct", "muse:completions"),
                ("rf", "native", "", "", self.end - 1, counters, "muse", "snapshot", "direct", "muse:cumulative"),
            ])
        [meter] = report.scan_muse(path, self.begin, self.end, Counter())
        self.assertEqual((meter.uncached_input, meter.cache_read, meter.cache_write, meter.output, meter.reasoning),
                         (65, 30, 5, 60, 7))
        self.assertIsNotNone(report.api_value(meter, self.rates)[0])
        self.assertEqual(set(report.PROVIDERS), {"claude", "codex", "antigravity", "muse", "kimi"})

    def test_fixture_generation_is_repeatable_and_preserves_nulls(self):
        codex = self.root / "codex"
        transcript = codex / "sessions" / "one.jsonl"
        date = "2026-12-07T10:00:00Z"
        counts = dict(zip(report.COUNTERS, (100, 70, 5, 2, 105)))
        write_rows(transcript, [codex_record("session_meta", date, id="session", model_provider="openai"),
                                codex_record("turn_context", date, model="gpt-6.2-sol"),
                                codex_record("event_msg", date, type="token_count",
                                             info={"last_token_usage": counts, "total_token_usage": counts})])
        output = self.root / "output"
        missing = str(self.root / "missing")
        arguments = ["--output", str(output), "--as-of", self.date, "--codex", str(codex),
                     "--ribbon", missing, "--claude", missing, "--antigravity-native", missing,
                     "--antigravity-ribbon", missing, "--auxiliary-state", missing, "--kimi-code", missing, "--kimi", missing]
        report.main(arguments)
        before = {path.name: path.read_bytes() for path in output.iterdir()}
        report.main(arguments)
        after = {path.name: path.read_bytes() for path in output.iterdir()}
        self.assertEqual(before, after)
        saved = json.loads(gzip.decompress(after["token_records.jsonl.gz"]))
        self.assertEqual((saved["uncached_input"], saved["cache_read"], saved["reasoning"]), (30, 70, 2))
        self.assertNotIn("session", saved.values())


if __name__ == "__main__":
    unittest.main()
