"""Exercise both clients through their shared urllib transport."""

import io
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import call, patch
from urllib.error import HTTPError, URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import read_context
import tasks


def refusal(seconds="1", code=429):
    headers = {"Retry-After": seconds} if seconds else {}
    return HTTPError(
        "https://example.test", code, "refused", headers, io.BytesIO(b"detail")
    )


class ReadRetries(unittest.TestCase):
    def setUp(self):
        opener = self.enterContext(patch.object(read_context, "build_opener"))
        self.open = opener.return_value.open
        self.sleep = self.enterContext(patch.object(read_context.time, "sleep"))
        self.clock = self.enterContext(
            patch.object(read_context.time, "monotonic", return_value=0)
        )

    def test_tasks_get_waits_and_preserves_session_and_credential(self):
        refused = refusal("60")
        self.open.side_effect = [refused, io.BytesIO(b'{"items": []}')]
        with patch.dict(os.environ, AGENT_COORD_SESSION_ID="local-session"):
            client = tasks.TaskClient(read_context.AuthenticatedAPI("credential"))
            self.assertEqual(client.tasks(), [])
        self.sleep.assert_called_once_with(60)
        self.assertTrue(refused.closed)
        first, second = self.open.call_args_list
        self.assertEqual(first, second)
        request = first.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer credential")
        self.assertRegex(request.get_header("X-stoic-agent-session"), r"^[a-f0-9]{32}$")

    def test_session_hint_is_stable_and_distinguishes_shared_credential_users(self):
        self.open.side_effect = [io.BytesIO() for _ in range(3)]
        for session in ("first", "first", "second"):
            with patch.dict(
                os.environ, AGENT_COORD_SESSION_ID="", CODEX_THREAD_ID=session
            ):
                read_context.read_api("/api/tasks", "credential")
        first, again, second = [
            request.args[0].get_header("X-stoic-agent-session")
            for request in self.open.call_args_list
        ]
        self.assertEqual(first, again)
        self.assertNotEqual(first, second)

    def test_read_only_posts_keep_json_and_use_bounded_fallback(self):
        for path in ("/api/assistant/context", "/api/rag/semantic-memory-search"):
            self.sleep.reset_mock()
            self.open.side_effect = [
                refusal(None),
                refusal("invalid"),
                io.BytesIO(b"{}"),
            ]
            self.assertEqual(read_context.read_api(path, "token", b"{}"), "{}")
            self.assertEqual(self.sleep.call_args_list, [call(1), call(2)])
            request = self.open.call_args.args[0]
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(request.data, b"{}")

    def test_attempt_bound_preserves_last_error(self):
        errors = [refusal("0") for _ in range(4)]
        self.open.side_effect = errors
        with self.assertRaises(HTTPError) as caught:
            read_context.read_api("/api/tasks")
        self.assertEqual(self.sleep.call_args_list, [call(1)] * 3)
        self.assertIs(caught.exception, errors[-1])
        self.assertIn("detail", read_context.http_error(caught.exception))

    def test_elapsed_time_includes_requests_and_limits_remaining_timeout(self):
        self.open.side_effect = [refusal("60"), refusal("30")]
        self.clock.side_effect = [0, 15, 75, 76]
        with self.assertRaises(HTTPError):
            read_context.read_api("/api/tasks")
        self.assertEqual(self.open.call_args.kwargs["timeout"], 15)
        self.sleep.assert_called_once_with(60)

    def test_no_replay_of_mutations_or_ambiguous_errors(self):
        for method in ("POST", "PATCH", "PUT", "DELETE", "GET"):
            errors = [refusal(code=500), URLError("disconnected"), TimeoutError()]
            if method != "GET":
                errors.append(refusal())
            for error in errors:
                with self.subTest(method=method, error=error):
                    self.open.reset_mock()
                    self.open.side_effect = error
                    with self.assertRaises(type(error)):
                        read_context.read_api("/api/tasks", "token", method=method)
                    self.open.assert_called_once()
                    self.sleep.assert_not_called()
