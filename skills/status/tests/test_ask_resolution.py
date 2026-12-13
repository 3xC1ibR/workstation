import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ribbon_field_queue_fixture import ConversationQueue
from ribbon_field_asks import AskReopenError, queue_message, reopen_ask, reply_message, reply_to_ask, resolve_ask  # noqa: E402

ADDRESS = "http://127.0.0.1:57523/"


class RecordingOpener:
    def __init__(self, failure=None):
        self.requests, self.failure = [], failure

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        if request.full_url.endswith("api/browser/config"):
            return io.BytesIO(json.dumps({"token": "csrf-token"}).encode())
        if self.failure:
            raise self.failure
        if request.get_method() == "GET":
            return io.BytesIO(json.dumps({"id": 7, "status": "open", "session_id": "thread", "stale": True}).encode())
        return io.BytesIO(json.dumps({"id": 7, "status": "resolved"}).encode())


class ResolveAskTests(unittest.TestCase):
    def test_forwards_resolution_with_ribbon_field_token(self):
        opener = RecordingOpener()
        result = resolve_ask(7, {"resolution": "done", "note": "Uploaded"}, address=ADDRESS, opener=opener)
        self.assertEqual(result["status"], "resolved")
        self.assertEqual([request.get_method() for request in opener.requests], ["GET", "GET", "POST"])
        post = opener.requests[-1]
        self.assertEqual(post.full_url, ADDRESS + "api/browser/asks/7")
        self.assertEqual(post.get_method(), "POST")
        self.assertEqual(post.get_header("X-agent-coord-token"), "csrf-token")
        self.assertEqual(json.loads(post.data), {"resolution": "done", "note": "Uploaded"})

    def test_approval_reopens_and_resumes_a_closed_conversation_before_resolving(self):
        queue = ConversationQueue("approving thread/7", paused=[ConversationQueue.closure], ask={"id": 7})
        approval = {"resolution": "approved", "note": "Proceed with the release."}
        result = resolve_ask(7, approval, address=ADDRESS, opener=queue.open)
        self.assertEqual(result["status"], "resolved")
        self.assertEqual((queue.attention, queue.quiet), ("now", False))
        self.assertEqual(queue.operations, ["reopen", "inspect", "resume", "resolve"])
        self.assertEqual(queue.rows, [{"state": "queued", "error": None}])
        self.assertEqual(queue.resolutions, [approval])
        self.assertEqual(queue.messages, [])

    def test_approval_can_reach_the_inbox_without_resuming_an_unrelated_pause(self):
        queue = ConversationQueue("approving thread", paused=[ConversationQueue.closure, "Delivery needs review."], ask={"id": 7})
        resolve_ask(7, {"resolution": "approved"}, address=ADDRESS, opener=queue.open)
        self.assertEqual(queue.operations, ["reopen", "inspect", "resolve"])
        self.assertEqual([row["state"] for row in queue.rows], ["paused", "paused"])

    def test_snooze_uses_snooze_endpoint_and_only_until(self):
        opener = RecordingOpener()
        resolve_ask(7, {"until": 1795400000}, snooze=True, address=ADDRESS, opener=opener)
        self.assertEqual(opener.requests[1].full_url, ADDRESS + "api/browser/asks/7/snooze")
        with self.assertRaises(ValueError):
            resolve_ask(7, {"resolution": "done"}, snooze=True, address=ADDRESS, opener=RecordingOpener())

    def test_rejects_invalid_identifiers_and_fields(self):
        for ask_id in (0, -1, True, "7"):
            with self.assertRaises(ValueError):
                resolve_ask(ask_id, {"resolution": "done"}, address=ADDRESS, opener=RecordingOpener())
        with self.assertRaises(ValueError):
            resolve_ask(7, {"resolution": "done", "session_id": "x"}, address=ADDRESS, opener=RecordingOpener())

    def test_reports_ribbon_field_refusal(self):
        failure = urllib.error.HTTPError(ADDRESS, 409, "Conflict", {}, io.BytesIO(b'{"error": "Ask 7 is already resolved."}'))
        with self.assertRaisesRegex(ValueError, "already resolved"):
            resolve_ask(7, {"resolution": "done"}, address=ADDRESS, opener=RecordingOpener(failure))


class ReopenAskTests(unittest.TestCase):
    def opener(self, result=None, *, status=200, capability=True, failure=None):
        requests = []

        def open_request(request, timeout):
            requests.append(request)
            if request.full_url.endswith("/config"):
                return io.BytesIO(json.dumps({"token": "csrf-token", "askReopen": capability}).encode())
            if failure:
                raise failure
            response = io.BytesIO(json.dumps(result).encode())
            response.status = status
            return response

        return open_request, requests

    def test_forwards_one_empty_post_with_same_origin_and_token(self):
        result = {"id": 7, "status": "open", "resolution": None, "resolved_at": None}
        opener, requests = self.opener(result)
        self.assertEqual(reopen_ask(7, address=ADDRESS, opener=opener), result)
        config, post = requests
        self.assertEqual(config.full_url, ADDRESS + "api/browser/config")
        self.assertEqual((post.get_method(), post.full_url, post.data), ("POST", ADDRESS + "api/browser/asks/7/reopen", b"{}"))
        self.assertEqual(post.get_header("X-agent-coord-token"), "csrf-token")
        self.assertEqual(post.get_header("Content-type"), "application/json")
        self.assertEqual(post.get_header("Origin"), ADDRESS.rstrip("/"))

    def test_refusal_unavailability_and_invalid_confirmation(self):
        cases = [
            (400, {"failure": urllib.error.HTTPError(ADDRESS, 400, "Bad request", {}, io.BytesIO(b'{"error":"Only dismissed asks can be reopened."}'))}, "Only dismissed"),
            (502, {"failure": urllib.error.HTTPError(ADDRESS, 500, "Server failure", {}, io.BytesIO(b""))}, "could not reopen"),
            (503, {"failure": urllib.error.URLError("Unavailable")}, "Could not reach"),
            (502, {"result": {"id": 7, "status": "open"}, "status": 201}, "did not confirm"),
            (502, {"result": {"id": 8, "status": "open"}}, "did not confirm"),
            (502, {"result": {"id": 7, "status": "resolved"}}, "did not confirm"),
        ]
        for expected, options, message in cases:
            with self.subTest(expected=expected, message=message):
                opener, requests = self.opener(**options)
                with self.assertRaisesRegex(AskReopenError, message) as failure:
                    reopen_ask(7, address=ADDRESS, opener=opener)
                self.assertEqual(failure.exception.status, expected)
                self.assertEqual(len(requests), 2)

    def test_invalid_id_and_unsupported_runtime_send_no_write(self):
        opener, requests = self.opener(capability=False)
        for ask_id in (0, -1, True, "7"):
            with self.subTest(ask_id=ask_id), self.assertRaisesRegex(ValueError, "Choose an ask"):
                reopen_ask(ask_id, address=ADDRESS, opener=opener)
        self.assertEqual(requests, [])
        with self.assertRaisesRegex(AskReopenError, "Update Ribbon Field"):
            reopen_ask(7, address=ADDRESS, opener=opener)
        self.assertEqual(len(requests), 1)


class AskReplyTests(unittest.TestCase):
    ASK = {"id": 7, "session_id": "thread a/1", "title": "Which export format?", "thread_closed": True, "stale": True}

    def test_reply_is_queued_as_a_user_message_in_the_asking_conversation(self):
        queue = ConversationQueue(self.ASK["session_id"], paused=[ConversationQueue.closure])
        reply_to_ask(self.ASK, "  Neither: use Parquet.  ", address=ADDRESS, opener=queue.open)
        self.assertEqual(queue.operations, ["reopen", "inspect", "resume", "enqueue"])
        self.assertEqual((queue.attention, queue.quiet), ("now", False))
        self.assertEqual(queue.rows, [{"state": "queued", "error": None}])
        body, = queue.messages
        self.assertEqual(body["message"], reply_message(7, "Which export format?", "Neither: use Parquet."))
        self.assertIn("ask #7", body["message"])
        self.assertIn("Which export format?", body["message"])
        self.assertIn("still open", body["message"])
        self.assertTrue(body["requestId"].startswith("review-page-reply-"))

    def test_missing_thread_is_reported_before_queueing(self):
        queue = ConversationQueue("existing")
        with self.assertRaisesRegex(ValueError, "Work thread not found"):
            queue_message("missing", "Explain.", address=ADDRESS, opener=queue.open)
        self.assertEqual(queue.operations, [])

    def test_a_queue_with_another_pause_requires_review(self):
        queue = ConversationQueue("existing", paused=[ConversationQueue.closure, "The server restarted."])
        with self.assertRaisesRegex(ValueError, "Review the paused queue"):
            queue_message("existing", "Explain.", address=ADDRESS, opener=queue.open)
        self.assertEqual(queue.operations, ["reopen", "inspect"])
        self.assertEqual([row["state"] for row in queue.rows], ["paused", "paused"])

    def test_empty_or_oversized_replies_are_refused_before_any_request(self):
        for text in ("", "   ", None, "x" * 8001):
            opener = RecordingOpener()
            with self.subTest(text=str(text)[:10]), self.assertRaises(ValueError):
                reply_to_ask(self.ASK, text, address=ADDRESS, opener=opener)
            self.assertEqual(opener.requests, [])


if __name__ == "__main__":
    unittest.main()
