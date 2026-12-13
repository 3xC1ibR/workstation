"""Ribbon Field browser API fixture for the Status loopback and paired-browser tests."""
import io
import json
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit


class ConversationQueue:
    closure = "The thread closed. Reopen it to resume queued messages."

    def __init__(self, session_id, *, paused=(), ask=None):
        session = quote(session_id, safe="")
        self.thread_path = "/api/browser/threads/" + session
        self.session_path = "/api/browser/sessions/" + session
        self.rows = [{"state": "paused", "error": reason} for reason in paused]
        self.attention, self.quiet = "archived", True
        self.messages, self.operations = [], []
        self.ask = {**ask, "session_id": session_id, "status": "open"} if ask else None
        self.resolutions = []
        self.reject_first_submission = False
        self.attempts = []

    def respond(self, method, path, headers, body):
        if method == "GET" and path == "/api/browser/config":
            return 200, {"token": "csrf-token", "askKinds": {}}
        if headers.get("x-agent-coord-token") != "csrf-token":
            return 403, {"error": "Invalid token."}
        if self.ask and path == f"/api/browser/asks/{self.ask['id']}":
            if method == "GET":
                return 200, {**self.ask, "thread_closed": self.attention == "archived"}
            if method == "POST":
                self.operations.append("resolve")
                self.resolutions.append(body)
                self.ask["status"] = "resolved"
                return 200, self.ask
        if method == "POST" and path == self.thread_path:
            if headers.get("prefer") != "return=minimal" or body != {"attention": "now", "quiet": False}:
                return 400, {"error": "Invalid thread update."}
            self.operations.append("reopen")
            self.attention, self.quiet = body["attention"], body["quiet"]
            return 204, None
        if method == "GET" and urlsplit(path).path == self.session_path:
            self.operations.append("inspect")
            return 200, {"queuedMessages": self.rows}
        if method == "POST" and path == self.session_path + "/queue":
            if self.attention == "archived":
                return 409, {"error": "Reopen this thread before changing its queued messages."}
            if body == {"action": "resume"}:
                self.operations.append("resume")
                self.rows = [dict(state="queued", error=None) for row in self.rows]
                return 200, {"queuedMessages": self.rows}
            self.attempts.append(body)
            if self.reject_first_submission and len(self.attempts) == 1:
                return 403, {"error": "Refresh the token."}
            self.operations.append("enqueue")
            self.messages.append(body)
            return 200, {"queued": True, "id": "queued-message"}
        return 404, {"error": "Work thread not found in this workspace."}

    def open(self, request, timeout):
        address = urlsplit(request.full_url)
        path = address.path + ("?" + address.query if address.query else "")
        headers = {key.lower(): value for key, value in request.header_items()}
        status, result = self.respond(request.get_method(), path, headers, json.loads(request.data) if request.data else None)
        response = io.BytesIO(json.dumps(result).encode() if result is not None else b"")
        if status >= 400:
            raise HTTPError(request.full_url, status, "Request failed", {}, response)
        return response
