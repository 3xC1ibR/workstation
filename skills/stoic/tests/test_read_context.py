import json
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import read_context as reader


# Public system edition. Exercise the same routing table used by the installed skill.
EVENT_RULE = (
    "When implementing an event listener, initialize a new cursor from after=latest and save it. "
    "Preserve an existing cursor on restart. Save each subsequent cursor only after handling its events, "
    "deduplicate by event ID, drain remaining pages and read the current job before acting on old events."
)
HEADING = "## Source writes and tool use"


class ContextReaderTests(unittest.TestCase):
    def test_owner_addition_under_a_deferred_heading(self):
        addition = "Ask me before subscribing to a new feed."
        document = "\n\n".join([HEADING, EVENT_RULE, addition])
        startup = reader.select_instructions(document, set())
        self.assertNotIn(EVENT_RULE, startup)
        self.assertIn(addition, startup)
        self.assertIn("events —", startup)
        selected = reader.select_instructions(document, {"events"})
        self.assertIn(EVENT_RULE, selected)
        self.assertIn(addition, selected)

    def test_reworded_or_relocated_instruction_is_always_visible(self):
        changed = EVENT_RULE.replace("after=latest", "a specified event")
        for heading, rule in [(HEADING, changed), ("## All requests", EVENT_RULE)]:
            document = heading + "\n\n" + rule
            for topics in [set(), {"events"}, {"memory"}]:
                with self.subTest(heading=heading, topics=topics):
                    self.assertIn(
                        document, reader.select_instructions(document, topics)
                    )

    def test_deduplication_preserves_distinct_context_and_snapshot_metadata(self):
        brief = "A two-line\nshared brief."
        snapshot = {"content": brief, "revision": "r1"}
        for rendered in [
            "Context before\n" + brief + "\nContext after",
            "A different snapshot.",
        ]:
            sections = {"long_term_memory": rendered, "new_field": "Keep this detail."}
            bundle = {
                "context": "<context_sections>\n"
                + json.dumps(sections)
                + "\n</context_sections>",
                "long_term_memory": snapshot,
                "llm_directives": "Prefer exact dates.",
                "conversation_context": "A pending question.",
            }
            result = json.loads(reader.display_context(bundle))
            displayed = result["context"]["long_term_memory"]
            restored = displayed.replace("[see long_term_memory.content]", brief)
            self.assertEqual(restored, rendered)
            self.assertNotIn(brief, displayed)
            expected_sections = {**sections, "long_term_memory": displayed}
            retained = {k: v for k, v in bundle.items() if k != "llm_directives"}
            self.assertNotIn("llm_directives", result)
            self.assertEqual(result, {**retained, "context": expected_sections})
        future = {"context": "Another format", "long_term_memory": snapshot}
        self.assertEqual(json.loads(reader.display_context(future)), future)

    def test_api_lookup_rejects_ambiguous_titles(self):
        guide = "# API\n\n## Jobs\n\nRead jobs.\n\n## Jobs and events\n\nRead events."
        self.assertEqual(reader.guide_section(guide, None), "Jobs\nJobs and events")
        self.assertEqual(reader.guide_section(guide, "jobs"), "## Jobs\n\nRead jobs.")
        self.assertEqual(
            reader.guide_section(guide, "events"), "## Jobs and events\n\nRead events."
        )
        with self.assertRaises(ValueError):
            reader.guide_section(guide, "job")

    def test_display_decodes_retrieval_json_and_preserves_legacy_text(self):
        result = {
            "results": [
                {
                    "evidence": [
                        {"quote": "Keep [brackets]: intact", "message_id": "source"}
                    ]
                }
            ]
        }
        for retrieval in [json.dumps(result), "Legacy retrieval", ""]:
            bundle = {
                "context": "<context_sections>"
                + json.dumps({"rag_retrieval": retrieval})
                + "</context_sections>"
            }
            displayed = json.loads(reader.display_context(bundle))["context"][
                "rag_retrieval"
            ]
            self.assertEqual(
                displayed, result if retrieval.startswith("{") else retrieval
            )

    def test_api_lookup_falls_back_to_heading_terms_then_section_bodies(self):
        guide = (
            "## Note and custom record authorship\n\nUse author on writes.\n\n"
            "## Records\n\nGET /api/notes reads notes.\n\n"
            "## Project outcome overviews\n\nRead strategy.\n\n"
            "## Integrations\n\nToggl exports support billable time.\n\n"
            "## Jobs\n\nJobs also track billable time."
        )
        self.assertTrue(reader.guide_section(guide, "Notes").startswith("## Note and"))
        self.assertTrue(
            reader.guide_section(guide, "Project overviews").startswith(
                "## Project outcome"
            )
        )
        self.assertTrue(
            reader.guide_section(guide, "Toggl exports").startswith("## Integrations")
        )
        with self.assertRaisesRegex(ValueError, "Integrations\\nJobs"):
            reader.guide_section(guide, "billable time")

    def invoke(self, *arguments, responses=()):
        with (
            patch.object(sys, "argv", ["read_context.py", *arguments]),
            patch.object(reader, "agent_token", return_value="test-credential"),
            patch.object(reader, "read_api", side_effect=responses) as requests,
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            reader.main()
        return requests, output.getvalue()

    def test_start_query_and_dates_use_the_single_context_request(self):
        requests, output = self.invoke(
            "start",
            "task question",
            "--from",
            "2026-12-01",
            "--to",
            "2026-12-08",
            "--detail",
            "full_narrative",
            responses=["## Instructions\n\nLive rule.", '{"context":"KES results"}'],
        )
        self.assertEqual(
            requests.call_count, 2
        )  # Live instructions plus one context round-trip.
        path, token, body = requests.call_args.args
        self.assertEqual(path, "/api/assistant/context")
        self.assertEqual(
            json.loads(body),
            {
                "query": "task question",
                "start_date": "2026-12-01",
                "end_date": "2026-12-08",
                "detail_level": "full_narrative",
            },
        )
        self.assertIn("Live rule.", output)
        self.assertIn("KES results", output)

    def test_bare_start_preserves_empty_body(self):
        requests, _ = self.invoke("start", responses=["Instructions", "{}"])
        self.assertEqual(
            requests.call_args.args,
            ("/api/assistant/context", "test-credential", b"{}"),
        )

    def test_search_skips_instructions_and_docs_and_maps_date_fields(self):
        requests, output = self.invoke(
            "search",
            "task question",
            "--from",
            "2026-12-01",
            "--to",
            "2026-12-08",
            "--detail",
            "summary",
            responses=['{"results":[]}'],
        )
        requests.assert_called_once()
        self.assertEqual(
            requests.call_args.args[:2],
            ("/api/rag/semantic-memory-search", "test-credential"),
        )
        self.assertEqual(
            json.loads(requests.call_args.args[2]),
            {
                "query": "task question",
                "time_range_start": "2026-12-01",
                "time_range_end": "2026-12-08",
                "detail_level": "summary",
            },
        )
        self.assertEqual(json.loads(output), {"results": []})

    def test_invalid_search_options_fail_before_network(self):
        for arguments in [
            ("search", " "),
            ("start", "--detail", "summary"),
            ("search", "task", "--from", "2026-12-08", "--to", "2026-12-01"),
        ]:
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                self.invoke(*arguments)
        with (
            patch("sys.stderr", new_callable=io.StringIO),
            self.assertRaises(SystemExit),
        ):
            self.invoke("search", "task", "--from", "2026-02-30")

    def test_mutations_verify_agent_identity_once_and_preserve_method(self):
        api = reader.AuthenticatedAPI("test-credential")
        with patch.object(
            reader, "read_api", side_effect=['{"actor":"agent"}', "{}", ""]
        ) as requests:
            api.request("PATCH", "/api/notes/note", b'{"title":"Updated"}')
            api.request("DELETE", "/api/notes/note")
        self.assertEqual(
            requests.call_args_list[0].args, ("/api/auth/web/me", "test-credential")
        )
        self.assertEqual(requests.call_count, 3)
        self.assertEqual(requests.call_args_list[1].kwargs, {"method": "PATCH"})
        self.assertEqual(requests.call_args_list[2].kwargs, {"method": "DELETE"})

    def test_non_agent_or_unverifiable_identity_never_sends_mutation(self):
        for identity in ['{"actor":"user"}', "{}", "[]", "not json"]:
            with (
                self.subTest(identity=identity),
                patch.object(reader, "read_api", return_value=identity) as requests,
            ):
                with self.assertRaises(ValueError):
                    reader.AuthenticatedAPI("test-credential").request(
                        "POST", "/api/notes", b"{}"
                    )
                requests.assert_called_once_with("/api/auth/web/me", "test-credential")
        with patch.object(
            reader, "read_api", side_effect=HTTPError("url", 401, "expired", {}, None)
        ) as requests:
            with self.assertRaises(HTTPError):
                reader.AuthenticatedAPI("test-credential").request(
                    "DELETE", "/api/notes/note"
                )
            self.assertEqual(requests.call_count, 1)

    def test_get_never_checks_identity_or_follows_an_external_path(self):
        requests, output = self.invoke("get", "/api/notes?limit=1", responses=["[]"])
        requests.assert_called_once_with(
            "/api/notes?limit=1", "test-credential", None, method="GET"
        )
        self.assertEqual(json.loads(output), [])
        for path in [
            "https://example.com/api/notes",
            "//example.com/api/notes",
            "/api/notes#fragment",
            "/api/notes\n",
        ]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.invoke("post", path)

    def test_json_argument_and_stdin_are_validated_before_requests(self):
        for method in ["post", "put", "patch", "delete"]:
            requests, _ = self.invoke(
                method,
                "/api/notes",
                "--json",
                '{"title":"Draft"}',
                responses=['{"actor":"agent"}', "{}"],
            )
            self.assertEqual(requests.call_args.args[2], b'{"title":"Draft"}')
            self.assertEqual(requests.call_args.kwargs, {"method": method.upper()})
        with patch("sys.stdin", io.StringIO('["unicode: \u2603"]')):
            requests, _ = self.invoke(
                "post",
                "/api/records",
                "--data-stdin",
                responses=['{"actor":"agent"}', "{}"],
            )
        self.assertEqual(json.loads(requests.call_args.args[2]), ["unicode: \u2603"])
        for body in ['{"title":', "", '{"count":NaN}']:
            with (
                self.subTest(body=body),
                self.assertRaisesRegex(ValueError, "Invalid JSON body"),
            ):
                self.invoke("post", "/api/notes", "--json", body)

    def test_http_errors_include_status_and_validation_details(self):
        detail = {
            "detail": [
                {"loc": ["body", "query"], "msg": "Field required", "type": "missing"}
            ]
        }
        error = HTTPError(
            "url", 422, "invalid", {}, io.BytesIO(json.dumps(detail).encode())
        )
        rendered = reader.http_error(error)
        self.assertIn("HTTP 422", rendered)
        self.assertEqual(json.loads(rendered.split("\n", 1)[1]), detail)
        error = HTTPError(
            "url", 502, "gateway", {}, io.BytesIO(b"upstream unavailable")
        )
        self.assertIn("upstream unavailable", reader.http_error(error))

    def test_http_transport_preserves_verb_json_and_bearer_header(self):
        with patch.object(reader, "build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = b"{}"
            self.assertEqual(
                reader.read_api(
                    "/api/notes/note", "test-credential", b"{}", method="PATCH"
                ),
                "{}",
            )
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.get_method(), "PATCH")
        self.assertEqual(request.data, b"{}")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-credential")
        self.assertIs(opener.call_args.args[0], reader.NoRedirect)


if __name__ == "__main__":
    unittest.main()
