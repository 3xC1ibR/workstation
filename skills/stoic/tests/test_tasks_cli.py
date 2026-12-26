import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import tasks as cli

NOW = datetime(2026, 12, 9, 20, 0, tzinfo=timezone.utc)


def task(identity, title, **fields):
    return {
        "id": identity,
        "title": title,
        "status": "pending",
        "created_at": "2026-12-01T00:00:00Z",
        "due_date": None,
        "assignee_role": None,
        "agreement": None,
        "metadata": {},
        "reminder_enabled": False,
        "reminder_time": None,
        "reminder_target": "user",
        **fields,
    }


class FakeClient(cli.TaskClient):
    """Serves the Stoic task API from memory and records every request."""

    def __init__(self, rows=(), projects=()):
        self.rows = {row["id"]: dict(row) for row in rows}
        self.projects = list(projects)
        self.calls = []

    def call(self, method, path, body=None):
        self.calls.append((method, path, body))
        if method == "GET" and path.startswith("/api/tasks/"):
            return dict(self.rows[path.rsplit("/", 1)[1]])
        if method == "GET" and path.startswith("/api/tasks?"):
            query = dict(part.split("=", 1) for part in path.split("?", 1)[1].split("&"))
            items = [
                r
                for r in self.rows.values()
                if r["status"] not in {"done", "wont_do"}
                and ("assignee_role" not in query or r["assignee_role"] == query["assignee_role"])
                and ("unassigned_role" not in query or r["assignee_role"] is None)
            ]
            return {"items": items, "total": len(items), "has_more": False, "next_offset": None}
        if method == "GET" and path.startswith("/api/projects"):
            return self.projects
        if method == "PATCH":
            row = self.rows[path.rsplit("/", 1)[1]]
            row.update(body)
            if "reminder_time" in body:
                row["reminder_enabled"] = True
            return dict(row)
        if method == "POST":
            row = task("n" * 32, body["title"], **{k: v for k, v in body.items() if k != "title"})
            row["reminder_enabled"] = bool(body.get("reminder_enabled"))
            row["reminder_target"] = body.get("reminder_target", "user")
            self.rows[row["id"]] = row
            return dict(row)
        raise AssertionError((method, path))

    def mutations(self):
        return [call for call in self.calls if call[0] != "GET"]


USER = {"state": "confirmed", "responsibility": "user"}
AGENT = {"state": "confirmed", "responsibility": "agent"}


class UserSliceTest(unittest.TestCase):
    def rows(self):
        return [
            task("a" * 32, "Today todo", agreement=USER, metadata={"personal_date": "2026-12-09"}),
            task("b" * 32, "Past todo", agreement=USER, metadata={"personal_date": "2026-12-01"}),
            task("c" * 32, "Dated obligation", agreement=USER, due_date="2026-12-15T16:00:00Z"),
            task("d" * 32, "Undated someday", agreement=USER),
            task("e" * 32, "Role held", agreement=USER, assignee_role="Pet Care", due_date="2026-12-10T16:00:00Z"),
            task("f" * 32, "Agent work", agreement=AGENT, due_date="2026-12-10T16:00:00Z"),
        ]

    def test_slice_selects_and_orders_user_dated_work(self):
        code, out, _ = run(FakeClient(self.rows()), "inbox", "--user")
        self.assertEqual(code, 0)
        ids = [line.split()[0] for line in out.splitlines()[1:]]
        self.assertEqual(ids, ["b" * 32, "a" * 32, "c" * 32])
        self.assertIn("2026-12-01", out)
        for excluded in ("Role held", "Agent work", "Undated"):
            self.assertNotIn(excluded, out)

    def test_slice_caps_and_reports_truncation(self):
        code, out, _ = run(FakeClient(self.rows()), "inbox", "--user", "--limit", "2")
        self.assertEqual(len(out.splitlines()), 4)
        self.assertIn("1 more not shown", out)
        code, out, _ = run(FakeClient(self.rows()), "inbox", "--user", "--format", "json")
        data = json.loads(out)
        self.assertEqual(data["truncated"], 0)
        self.assertEqual(data["tasks"][1]["personal_date"], "2026-12-09")

    def test_all_open_shows_today_date(self):
        _, out, _ = run(FakeClient(self.rows()), "inbox", "--all-open")
        line = next(l for l in out.splitlines() if "Past todo" in l)
        self.assertIn("2026-12-01", line)


def run(client, *argv):
    out, err = io.StringIO(), io.StringIO()
    with patch.object(cli, "now_utc", return_value=NOW), redirect_stdout(out), redirect_stderr(err):
        code = cli.main(list(argv), client=client)
    return code, out.getvalue().strip(), err.getvalue().strip()


class ParkTests(unittest.TestCase):
    def test_close_match_appends_a_mention_instead_of_creating(self):
        client = FakeClient([task("a" * 32, "Renew passport before March")])
        code, out, _ = run(client, "park", "renew passport before march!", "--who", "user",
                           "--source", "https://chat/1", "--note", "again")
        self.assertEqual(code, 0)
        receipt = json.loads(out)
        self.assertEqual((receipt["action"], receipt["id"], receipt["mentions"]),
                         ("mentioned", "a" * 32, 1))
        ((method, path, body),) = client.mutations()
        self.assertEqual((method, path), ("PATCH", "/api/tasks/" + "a" * 32))
        self.assertEqual(body["metadata"]["user_mentions"],
                         [{"at": "2026-12-09T20:00:00Z", "source": "https://chat/1", "note": "again"}])

    def test_unrelated_or_forced_title_creates_a_new_task(self):
        client = FakeClient([task("a" * 32, "Renew passport")])
        code, out, _ = run(client, "park", "Book dentist cleaning", "--who", "agent",
                           "--role", "Adjutant", "--remind", "21:30")
        self.assertEqual(code, 0)
        ((method, path, body),) = client.mutations()
        self.assertEqual((method, path), ("POST", "/api/tasks"))
        self.assertEqual(body["agreement"], {"responsibility": "agent", "source": ""})
        self.assertEqual(body["assignee_role"], "Adjutant")
        # The local 21:30 becomes the due time with an exact-time agent reminder.
        due = datetime.fromisoformat(body["due_date"].replace("Z", "+00:00")).astimezone()
        self.assertEqual((due.hour, due.minute), (21, 30))
        self.assertEqual((body["reminder_time"], body["reminder_target"]), ("0min", "agent"))
        self.assertEqual(json.loads(out)["action"], "created")
        client = FakeClient([task("a" * 32, "Renew passport")])
        run(client, "park", "Renew passport", "--who", "user", "--force-new")
        self.assertEqual(client.mutations()[0][0], "POST")

    def test_requested_item_is_confirmed_with_its_source(self):
        source = "https://chat/1"
        confirmed = {"responsibility": "user", "source": source, "state": "confirmed"}
        client = FakeClient()
        code, _, _ = run(client, "park", "Audit notes", "--who", "user", "--requested", "--source", source)
        self.assertEqual(code, 0)
        self.assertEqual(client.mutations()[0][2]["agreement"], confirmed)
        for before, after in [
            (None, confirmed),
            ({"state": "unknown", "responsibility": "agent", "source": ""},
             {**confirmed, "responsibility": "agent"}),
            ({"state": "rejected", "responsibility": "user", "reason": "No"}, None),
        ]:
            client = FakeClient([task("a" * 32, "Audit notes", agreement=before)])
            run(client, "park", "Audit notes", "--who", "user", "--requested", "--source", source)
            self.assertEqual(client.mutations()[0][2].get("agreement"), after)
        for argv in (["--who", "user"], ["--who", "agent", "--source", source]):
            client = FakeClient()
            code, _, err = run(client, "park", "Audit notes", "--requested", *argv)
            self.assertNotEqual(code, 0)
            self.assertIn("--requested needs", err)
            self.assertEqual(client.mutations(), [])

    def test_project_name_lead_reminders_and_usage_errors(self):
        client = FakeClient(projects=[{"id": "p" * 32, "name": "Travel"}])
        code, _, _ = run(client, "park", "Visa", "--who", "user", "--project", "travel",
                         "--due", "2026-12-12T09:00:00Z", "--remind", "1day")
        self.assertEqual(code, 0)
        method, path, body = client.mutations()[0]
        self.assertEqual(path, "/api/tasks?project_id=" + "p" * 32)
        self.assertEqual((body["due_date"], body["reminder_time"]), ("2026-12-12T09:00:00Z", "1day"))
        for argv, message in [
            (["park", "X", "--who", "user", "--remind", "15min"], "also pass --due"),
            (["park", "X", "--who", "user", "--reminder-target", "agent", "--remind", "21:00"],
             "requires --role"),
            (["park", "X", "--who", "user", "--due", "2026-12-12T09:00:00Z",
              "--remind", "2026-12-12T08:17:00Z"], "must be at the due time"),
            (["park", "X", "--who", "user", "--project", "Unknown"], "No single project"),
        ]:
            with self.subTest(argv=argv):
                code, _, err = run(FakeClient(), *argv)
                self.assertEqual(code, 2)
                self.assertIn(message, err)


class ReviewRegressionTests(unittest.TestCase):
    def test_distinct_items_are_never_merged(self):
        for existing, parked in [
            ("Call John about taxes", "Call Jane about taxes"),
            ("Renew passport before March", "Renew passport before April"),
            ("Buy ticket to Chicago Friday", "Buy ticket to Chicago Monday"),
            ("Pay invoice 1041 for design", "Pay invoice 1042 for design"),
            ("Renew passport", "Renew passport before March"),
        ]:
            with self.subTest(parked=parked):
                self.assertLess(cli.similarity(existing, parked), cli.MATCH_THRESHOLD)
        for existing, parked in [
            ("Renew the passport", "renew passport!"),
            ("Schedule dentist appointment", "Schedule dentist appointments"),
            ("Schedule dentist appointment", "Schedule dentist apointment"),
        ]:
            with self.subTest(parked=parked):
                self.assertGreaterEqual(cli.similarity(existing, parked), cli.MATCH_THRESHOLD)
        client = FakeClient([task("a" * 32, "Call John about taxes")])
        code, out, _ = run(client, "park", "Call Jane about taxes", "--who", "user")
        receipt = json.loads(out)
        self.assertEqual((code, receipt["action"]), (0, "created"))
        self.assertEqual(receipt["similar"], [{"id": "a" * 32, "title": "Call John about taxes"}])

    def test_malformed_server_metadata_is_tolerated(self):
        bad = {"surfaced": ["punted", {"outcome": "punted"}], "held_reasons": [1, 2],
               "user_mentions": "x", "held_count": "3"}
        client = FakeClient([task("a" * 32, "A", assignee_role="R", metadata=bad)])
        code, out, err = run(client, "inbox")
        self.assertEqual((code, err), (0, ""))
        self.assertIn(" 0/1/0 R | A", out)
        code, _, err = run(client, "touch", "a" * 32, "--hold", "later", "--punt", "p")
        self.assertEqual((code, err), (0, ""))
        metadata = client.rows["a" * 32]["metadata"]
        self.assertEqual(metadata["held_count"], 1)
        self.assertEqual(metadata["held_reasons"], [{"at": "2026-12-09T20:00:00Z", "reason": "later"}])
        self.assertEqual(len(metadata["surfaced"]), 2)

    def test_near_miss_reminder_before_due_is_an_error(self):
        due = "2026-12-10T09:00:00Z"
        for remind, existing in [("2026-12-10T08:50:00Z", due),
                                 ("2026-12-10T08:45:00Z", "2026-12-10T09:00:30Z")]:
            client = FakeClient([task("a" * 32, "A", due_date=existing)])
            code, _, err = run(client, "touch", "a" * 32, "--remind", remind)
            self.assertEqual(code, 2, remind)
            self.assertIn("--remind must be at the due time", err)
            self.assertEqual(client.mutations(), [])
        client = FakeClient([task("a" * 32, "A", due_date=due)])
        run(client, "touch", "a" * 32, "--remind", "2026-12-10T08:45:00Z")
        self.assertEqual(client.mutations()[-1][2]["reminder_time"], "15min")
        run(client, "touch", "a" * 32, "--due", "2026-12-10T08:50:00Z", "--remind", "2026-12-10T08:50:00Z")
        body = client.mutations()[-1][2]
        self.assertEqual((body["due_date"], body["reminder_time"]), ("2026-12-10T08:50:00Z", "0min"))


class TouchTests(unittest.TestCase):
    def test_hold_counts_and_keeps_five_deduplicated_reasons(self):
        reasons = [{"at": f"2026-12-0{n}T00:00:00Z", "reason": f"r{n}"} for n in range(1, 6)]
        client = FakeClient([task("a" * 32, "A", metadata={"held_count": 5, "held_reasons": reasons})])
        run(client, "touch", "a" * 32, "--hold", "r5")
        metadata = client.rows["a" * 32]["metadata"]
        self.assertEqual(metadata["held_count"], 6)
        self.assertEqual(len(metadata["held_reasons"]), 5)
        self.assertEqual(metadata["held_reasons"][-1], {"at": "2026-12-09T20:00:00Z", "reason": "r5"})
        run(client, "touch", "a" * 32, "--hold", "new reason")
        metadata = client.rows["a" * 32]["metadata"]
        self.assertEqual(metadata["held_count"], 7)
        self.assertEqual([r["reason"] for r in metadata["held_reasons"]],
                         ["r2", "r3", "r4", "r5", "new reason"])
        self.assertEqual(metadata["last_reviewed_at"], "2026-12-09T20:00:00Z")

    def test_one_patch_records_outcomes_status_and_reminder(self):
        client = FakeClient([task("a" * 32, "A", assignee_role="Adjutant",
                                  agreement={"responsibility": "agent"},
                                  metadata={"custom": 1})])
        code, out, _ = run(client, "touch", "a" * 32, "--punt", "after the trip",
                           "--mention", "asked again", "--remind", "2026-12-10T15:00:00Z")
        self.assertEqual(code, 0)
        ((method, _, body),) = client.mutations()
        self.assertEqual(method, "PATCH")
        self.assertEqual(body["metadata"]["custom"], 1)
        self.assertEqual(body["metadata"]["surfaced"],
                         [{"at": "2026-12-09T20:00:00Z", "outcome": "punted", "reason": "after the trip"}])
        self.assertEqual(len(body["metadata"]["user_mentions"]), 1)
        self.assertEqual((body["due_date"], body["reminder_time"], body["reminder_target"]),
                         ("2026-12-10T15:00:00Z", "0min", "agent"))
        receipt = json.loads(out)
        self.assertEqual((receipt["action"], receipt["punts"], receipt["mentions"]),
                         ("punted+mentioned+reminder", 1, 1))
        run(client, "touch", "a" * 32, "--wont-do", "no longer needed", "--acted", "closed")
        body = client.mutations()[-1][2]
        self.assertEqual((body["status"], body["wont_do_note"]), ("wont_do", "no longer needed"))

    def test_clearing_role_returns_agent_reminder_to_user(self):
        client = FakeClient([task("a" * 32, "A", assignee_role="Adjutant", reminder_enabled=True,
                                  reminder_time="0min", reminder_target="agent")])
        run(client, "touch", "a" * 32, "--role", "none")
        body = client.mutations()[0][2]
        self.assertEqual(body, {"assignee_role": None, "reminder_target": "user"})
        for argv, message in [
            (["touch", "a" * 32], "Nothing to change"),
            (["touch", "a" * 32, "--done", "--wont-do", "x"], "either --done"),
        ]:
            code, _, err = run(client, *argv)
            self.assertEqual(code, 2)
            self.assertIn(message, err)
        client = FakeClient([task("b" * 32, "B")])
        code, _, err = run(client, "touch", "b" * 32, "--reminder-target", "agent")
        self.assertEqual(code, 2)
        self.assertIn("requires a role", err)


class InboxTests(unittest.TestCase):
    def rows(self):
        return [
            task("1" * 32, "Later", assignee_role="Adjutant",
                 due_date=(NOW + timedelta(days=2)).isoformat()),
            task("2" * 32, "Overdue", assignee_role="Adjutant",
                 due_date=(NOW - timedelta(hours=1)).isoformat()),
            task("3" * 32, "Mentioned", agreement={"responsibility": "agent"},
                 metadata={"user_mentions": [{}, {}], "held_count": 4}),
            task("4" * 32, "Punted", assignee_role="Marshall",
                 metadata={"surfaced": [{"outcome": "punted"}]}),
            task("5" * 32, "User item"),
            task("6" * 32, "Closed", assignee_role="Adjutant", status="done"),
        ]

    def test_default_scope_orders_deterministically(self):
        code, out, _ = run(FakeClient(self.rows()), "inbox")
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("4 tasks (agent agenda)"))
        self.assertEqual([line[:1] for line in lines[1:]], ["2", "1", "3", "4"])
        self.assertIn(" OVERDUE ", lines[1])
        self.assertIn(" 2/0/4 - | Mentioned", lines[3])

    def test_scopes_and_json(self):
        _, out, _ = run(FakeClient(self.rows()), "inbox", "--role", "Adjutant", "--format", "json")
        data = json.loads(out)
        self.assertEqual([t["id"][0] for t in data["tasks"]], ["2", "1"])
        self.assertTrue(data["tasks"][0]["overdue"])
        _, out, _ = run(FakeClient(self.rows()), "inbox", "--unassigned")
        self.assertEqual([line[:1] for line in out.splitlines()[1:]], ["3", "5"])
        _, out, _ = run(FakeClient(self.rows()), "inbox", "--all-open")
        self.assertEqual(len(out.splitlines()), 6)


class TransportTests(unittest.TestCase):
    def test_http_error_reports_status_and_body(self):
        class Failing(FakeClient):
            def call(self, method, path, body=None):
                raise HTTPError(path, 422, "Unprocessable", {},
                                io.BytesIO(b'{"detail":"An agent reminder requires assignee_role"}'))

        code, _, err = run(Failing(), "inbox")
        self.assertEqual(code, 1)
        self.assertIn("HTTP 422", err)
        self.assertIn("assignee_role", err)

    def test_client_paginates_and_mutations_use_the_agent_checked_api(self):
        class API:
            def __init__(self):
                self.calls = []

            def request(self, method, path, body=None):
                self.calls.append((method, path, body))
                offset = int(path.split("offset=")[1]) if "offset=" in path else 0
                return json.dumps({"items": [{"id": str(offset)}],
                                   "next_offset": 200 if offset == 0 else None})

        api = API()
        rows = cli.TaskClient(api).tasks(open="true")
        self.assertEqual([r["id"] for r in rows], ["0", "200"])
        self.assertIn("open=true", api.calls[0][1])
        # read_context.AuthenticatedAPI verifies actor: agent before any mutation.
        import read_context
        self.assertIs(cli.AuthenticatedAPI, read_context.AuthenticatedAPI)


if __name__ == "__main__":
    unittest.main()
