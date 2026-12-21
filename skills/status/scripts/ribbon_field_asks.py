"""Read asks from Ribbon Field without copying them into the Status store.

Ribbon Field owns asks. This reader runs its command-line listing and keeps the
result in memory; page refreshes read that copy while one background thread
renews it. When the listing is unavailable the reason is reported, never an
empty list presented as "no asks".
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

FIELDS = ("id", "kind", "blocking", "context", "unblocks", "effort_minutes", "link", "due_at", "session_id",
          "thread_id", "created_at", "thread_title", "project_label", "cwd", "stale", "overdue", "thread_closed", "options", "resolutions", "fields", "values", "answer", "note", "resolution", "resolved_at", "snoozed_until")
TITLE_LIMIT = 140
SENTENCE_END = re.compile(r"(?<=[.?!])\s+")


def title_and_detail(question):
    """Lead with one line: the first line, or its first sentence when that line is long. The rest is the detail."""
    lines = str(question).strip().splitlines() or [""]
    first, rest = lines[0].strip(), "\n".join(lines[1:]).strip()
    if len(first) > TITLE_LIMIT:
        sentence = SENTENCE_END.split(first, maxsplit=1)
        if len(sentence) == 2 and sentence[0]:
            first, rest = sentence[0], (sentence[1] + ("\n" + rest if rest else "")).strip()
    return first, rest or None


def command_path():
    configured = os.environ.get("AGENT_COORD_CLI")
    if configured:
        return configured
    launcher = Path.home() / ".local/bin/agent-coord"
    return str(launcher) if launcher.exists() else shutil.which("agent-coord")


def ask_owner(ask):
    """An absent owner field on an older thread ask is distinct from an explicitly vacant role."""
    if "owner_session_id" in ask:
        return ask["owner_session_id"]
    return None if ask.get("role_id") else ask.get("session_id") or ask.get("thread_id")


def read_asks(command=None, timeout=8):
    """Keep open, unsnoozed asks in the queue and other statuses in a separate history for detail pages."""
    command = command or command_path()
    if not command:
        return {"available": False, "reason": "Ribbon Field's command-line interface is not installed on this machine.", "asks": []}
    environment = {**os.environ, "PATH": os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])}
    for name in ("AGENT_COORD_SESSION_ID", "CODEX_THREAD_ID"):
        environment.pop(name, None)             # a read for the user, not on behalf of any agent session
    try:
        completed = subprocess.run([command, "ask", "--list", "--all-sessions", "--status", "all"], capture_output=True,
                                   text=True, timeout=timeout, stdin=subprocess.DEVNULL, env=environment)
    except FileNotFoundError:
        return {"available": False, "reason": "Ribbon Field's command-line interface is not installed on this machine.", "asks": []}
    except subprocess.TimeoutExpired:
        return {"available": False, "reason": "Ribbon Field did not answer in time. Its asks are not shown.", "asks": []}
    except OSError:
        return {"available": False, "reason": "Ribbon Field's command-line interface could not be run.", "asks": []}
    if completed.returncode != 0:
        if "unrecognized arguments" in completed.stderr or "invalid choice" in completed.stderr:
            return {"available": False, "asks": [],
                    "reason": "The installed Ribbon Field does not provide the asks listing yet. Open Ribbon Field to see what agents need from you."}
        return {"available": False, "reason": "Ribbon Field could not list its asks. Open Ribbon Field to see them.", "asks": []}
    try:
        listing = json.loads(completed.stdout)
        listing = listing.get("asks", listing.get("result")) if isinstance(listing, dict) else listing
        if not isinstance(listing, list):
            raise ValueError("Unexpected listing")
        asks, history = [], []
        for record in listing:
            status = record.get("status", "open")
            if status == "open" and record.get("snoozed"):
                status = "snoozed"
            title, detail = title_and_detail(record["question"])
            session = str(record.get("session_id") or record["thread_id"])
            owner = ask_owner(record)
            ownership = {key: record[key] for key in ("role_id", "role_name", "owner_session_id") if key in record}
            destination = asks if status == "open" else history
            destination.append({"status": status, **{field: record.get(field) for field in FIELDS},
                                "title": title, "detail": detail, "session_id": session,
                                **ownership, "thread_link": "agentcoord://thread/" + urllib.parse.quote(owner, safe="") if owner else None})
    except (ValueError, KeyError, TypeError, AttributeError):
        return {"available": False, "reason": "Ribbon Field returned an asks listing this page cannot read.", "asks": []}
    return {"available": True, "reason": None, "asks": asks, "history": history}


def reviewable_asks(listing):
    """Asks that are awaiting a response, including ones the owner snoozed."""
    yield from listing["asks"]
    yield from (ask for ask in listing.get("history", []) if ask.get("status") == "snoozed")


class AskReader:
    """Share one listing among page refreshes without making them wait for Ribbon Field.

    The first read, and the first read after invalidate(), wait for the command.
    Every other read returns the last listing at once; a listing older than its
    lifetime starts one background refresh, and later reads see its result.
    """

    def __init__(self, reader=read_asks, lifetime=20):
        self.reader, self.lifetime = reader, lifetime
        self.lock = threading.Lock()                # guards the fields below; never held while the command runs
        self.waiting = threading.Lock()             # readers with no listing share one command
        self.value, self.read_at, self.refreshing, self.generation = None, 0.0, False, 0

    def current(self):
        with self.lock:
            if self.value is not None:
                if time.monotonic() - self.read_at > self.lifetime and not self.refreshing:
                    self.refreshing = True
                    threading.Thread(target=self._refresh, args=(self.generation,), name="ask-listing-refresh", daemon=True).start()
                return self.value
        with self.waiting:
            with self.lock:
                if self.value is not None:          # another waiting reader has just read it
                    return self.value
                generation = self.generation
            value = self.reader()
            self._keep(value, generation)
            return value

    def _keep(self, value, generation):
        """Retain a listing unless invalidate() was called after its command started."""
        with self.lock:
            if generation == self.generation:
                self.value, self.read_at = value, time.monotonic()

    def _refresh(self, generation):
        try:
            self._keep(self.reader(), generation)
        finally:
            with self.lock:
                self.refreshing = False

    def invalidate(self):
        """Read Ribbon Field again on the next request, after the user resolved an ask there."""
        with self.lock:
            self.value, self.generation = None, self.generation + 1


def shared_workspaces(operations):
    """Workspaces that hold more than one operation, such as a shared projects root."""
    seen, shared = set(), set()
    for operation in operations:
        workspace = operation.get("origin", {}).get("workspace")
        if workspace:
            (shared if workspace in seen else seen).add(workspace)
    return shared


def shared_threads(items):
    """Conversations that published more than one distinct operation or delivery series (such as a standing agent)."""
    seen, shared = set(), set()
    for item in items:
        for thread in set(item.get("threads") or ()):
            if thread:
                (shared if thread in seen else seen).add(thread)
    return shared


def for_operation(asks, operation, shared=frozenset(), shared_conversations=frozenset()):
    """Asks explicitly named by the operation, filed from its dedicated conversations, or from its exclusive workspace.

    A workspace or standing-agent conversation shared by several operations says nothing about which operation
    an ask belongs to, so shared conversations require an explicit ask reference.
    """
    explicit = {str(value).strip().lstrip("#") for value in (operation.get("explicit_asks") or ()) if str(value).strip()}
    threads = set(operation["threads"]) - set(shared_conversations)
    workspace = operation["origin"].get("workspace")
    by_workspace = bool(workspace) and workspace not in shared
    return [ask for ask in asks
            if str(ask.get("id")) in explicit
            or ask["session_id"] in threads
            or (by_workspace and ask.get("cwd") == workspace)]

RESOLUTION_FIELDS = {"resolution", "option", "answer", "note", "values"}


def ribbon_field_address():
    """The loopback address of the running Ribbon Field runtime, from its discovery record."""
    database = Path(os.environ.get("AGENT_COORD_DB") or Path.home() / ".local/state/agent-coord/state.sqlite3")
    discovery = database.parent / f".{database.name}.runtime" / "discovery.json"
    try:
        address = json.loads(discovery.read_text()).get("url")
    except (OSError, ValueError) as error:
        raise ValueError("Ribbon Field is not running on this Mac. Open it and try again.") from error
    if not isinstance(address, str) or not re.match(r"^http://(127\.0\.0\.1|localhost):\d+/$", address):
        raise ValueError("Ribbon Field's local address could not be read. Answer in Ribbon Field.")
    return address


REPLY_LIMIT = 8000


def reply_message(ask_id, title, text):
    """The user message a reply becomes. The page's script builds the same words on the tailnet address."""
    return (f"Reply to ask #{ask_id} ({title}), sent from the review page without resolving it:\n\n{text}\n\n"
            f"Ask #{ask_id} is still open. Resolve it, replace it or withdraw it once you have acted on this reply.")


class AskOwnerChanged(ValueError):
    """The backend refused the reply before accepting a user message."""


def role_owned(ask):
    return bool(ask.get("role_id")) or ask_owner(ask) != ask.get("session_id")


def open_ask(request, ask_id):
    current = request(f"api/browser/asks/{ask_id}")
    if not isinstance(current, dict) or current.get("id", ask_id) != ask_id or current.get("status") != "open":
        raise ValueError("This ask is no longer open. Refresh the page.")
    return current


def reply_to_ask(ask, text, *, request_id=None, address=None, opener=None):
    """Recheck the ask before delivery. Only ordinary conversations use the composer queue."""
    if not isinstance(text, str) or not text.strip() or len(text) > REPLY_LIMIT:
        raise ValueError(f"Write a reply of at most {REPLY_LIMIT} characters.")
    if request_id is None:
        request_id = "review-page-reply-" + uuid.uuid4().hex
    if not isinstance(request_id, str) or not re.fullmatch(r"review-page-reply-[a-zA-Z0-9_-]{1,120}", request_id):
        raise ValueError("Invalid reply request ID.")
    ask_id = ask["id"]
    config, request = browser_connection(address, opener)
    current = open_ask(request, ask_id)
    owner = ask_owner(current)
    if role_owned(ask) or role_owned(current):
        if config.get("askOwners") is not True or not role_owned(current) or "owner_session_id" not in current:
            raise ValueError("Ribbon Field could not verify the role. Refresh and try again.")
        if not owner:
            raise AskOwnerChanged("This role has no holder. You can still answer the ask for the next holder.")
        result = request(f"api/browser/asks/{ask_id}/reply",
                         {"text": text.strip(), "requestId": request_id, "owner_session_id": owner})
        receipt = result.get("reply_delivery") if isinstance(result, dict) else None
        if (not isinstance(receipt, dict) or result.get("id") != ask_id or receipt.get("thread_id") != owner
                or receipt.get("request_id") != request_id):
            raise ValueError("Ribbon Field did not confirm this reply. Check the conversation before retrying.")
        return result
    if not owner or owner != ask_owner(ask):
        raise ValueError("The asking conversation changed. Refresh the page.")
    message = reply_message(ask_id, ask["title"], text.strip())
    validate_message(owner, message)
    return enqueue_message(request, owner, message, request_id)


MESSAGE_LIMIT = 16000
SESSION = re.compile(r"[^\x00-\x1f]{1,200}\Z")        # any conversation id Ribbon Field issues; the address quotes it


def reopen_conversation(request, thread):
    request("api/browser/threads/" + thread, {"attention": "now", "quiet": False},
            headers={"Prefer": "return=minimal"}, read_json=False)


def prepare_conversation_queue(request, thread, *, require_clear=True):
    reopen_conversation(request, thread)
    session_path = "api/browser/sessions/" + thread
    detail = request(session_path + "?limit=1", headers={"X-Agent-Coord-History-View": "recent"})
    rows = detail.get("queuedMessages") if isinstance(detail, dict) else None
    if not isinstance(rows, list):
        raise ValueError("Ribbon Field did not return the conversation's queue.")
    if any(row["state"] == "paused" for row in rows):
        # Resume affects the entire queue, including failures that need review.
        def closed(row):
            return row["state"] == "paused" and row.get("error") == "The thread closed. Reopen it to resume queued messages."

        if all(row["state"] == "queued" or closed(row) for row in rows):
            request(session_path + "/queue", {"action": "resume"}, read_json=False)
        elif require_clear:
            raise ValueError("Review the paused queue in Ribbon Field before sending this message.")
    return session_path + "/queue"


def browser_connection(address, opener):
    """Use one Ribbon Field configuration and token for the read and its corresponding write."""
    address = address or ribbon_field_address()
    opener = opener or urllib.request.urlopen

    def request(path, payload=None, *, headers=None, read_json=True):
        authorization = {"X-Agent-Coord-Token": config["token"]} if config else {}
        req = urllib.request.Request(address + path, data=json.dumps(payload).encode() if payload is not None else None,
                                     headers={"Content-Type": "application/json", **authorization, **(headers or {})})
        try:
            with opener(req, timeout=15 if config else 5) as response:
                if read_json:
                    return json.load(response)
        except urllib.error.HTTPError as error:
            with error:
                try:
                    refusal = json.load(error)
                    message = refusal.get("error")
                except (ValueError, AttributeError, OSError):
                    message = None
                else:
                    if error.code == 409 and refusal.get("code") == "ask_owner_changed":
                        raise AskOwnerChanged(message or "The holder changed. Review the ask and send again.") from error
            raise ValueError(message or f"Ribbon Field refused this request (HTTP {error.code}).") from error
        except (OSError, json.JSONDecodeError, UnicodeError) as error:
            raise ValueError("Could not reach Ribbon Field on this Mac. Your text is still here. Try again.") from error

    config = None
    config = request("api/browser/config")
    if not isinstance(config, dict) or not isinstance(config.get("token"), str) or not config["token"]:
        raise ValueError("Ribbon Field did not supply a token.")
    return config, request


def queue_message(session_id, message, prefix="review-page-message-", *, address=None, opener=None):
    """Queue a user message in one Ribbon Field conversation, delivered when that conversation is idle."""
    validate_message(session_id, message)
    _, request = browser_connection(address, opener)
    return enqueue_message(request, session_id, message, prefix + uuid.uuid4().hex)


def validate_message(session_id, message):
    if not isinstance(session_id, str) or not SESSION.match(session_id):
        raise ValueError("This item has no Ribbon Field conversation to send to.")
    if not isinstance(message, str) or not message.strip() or len(message) > MESSAGE_LIMIT:
        raise ValueError(f"Write a message of at most {MESSAGE_LIMIT} characters.")


def enqueue_message(request, session_id, message, request_id):
    path = prepare_conversation_queue(request, urllib.parse.quote(session_id, safe=""))
    return request(path, {"message": message, "requestId": request_id})


def resolve_ask(ask_id, body, *, snooze=False, role_expected=False, address=None, opener=None):
    """Send the user's resolution to Ribbon Field's loopback browser API.

    Ribbon Field authorizes loopback requests itself; this adds no authority beyond what any
    process on this Mac already has. The Status service calls it only for its own local page.
    """
    if not isinstance(ask_id, int) or isinstance(ask_id, bool) or ask_id <= 0:
        raise ValueError("Choose an ask to answer.")
    allowed = {"until"} if snooze else RESOLUTION_FIELDS
    if not isinstance(body, dict) or not body or body.keys() - allowed:
        raise ValueError("Provide a resolution, an option or an answer.")
    if "values" in body and not isinstance(body["values"], dict):
        raise ValueError("Values must be an object keyed by field ID.")
    config, request = browser_connection(address, opener)
    if role_expected and not snooze and config.get("askOwners") is not True:
        raise ValueError("Ribbon Field could not verify the role. Refresh and try again.")
    if not snooze and (body.get("resolution") != "dismissed" or "values" in body):
        ask = open_ask(request, ask_id)
        # Role resolutions go straight to Ribbon Field, which chooses the holder at commit time
        # or holds the answer through a vacancy. Never reopen a role's former conversation.
        if role_expected and not role_owned(ask):
            raise ValueError("Ribbon Field could not verify the role. Refresh and try again.")
        if not role_owned(ask) and ask_owner(ask):
            thread = urllib.parse.quote(ask_owner(ask), safe="")
            if ask.get("thread_closed"):
                prepare_conversation_queue(request, thread, require_clear=False)
            elif "values" in body:
                reopen_conversation(request, thread)
    return request(f"api/browser/asks/{ask_id}" + ("/snooze" if snooze else ""), body)


class AskReopenError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def reopen_ask(ask_id, *, role_expected=False, address=None, opener=None):
    """Ask Ribbon Field to reopen a dismissal in one write and verify its response."""
    import http.client

    if type(ask_id) is not int or ask_id <= 0:
        raise ValueError("Choose an ask to reopen.")
    opener = opener or urllib.request.urlopen
    try:
        address = address or ribbon_field_address()
        with opener(urllib.request.Request(address + "api/browser/config"), timeout=5) as response:
            config = json.load(response)
        if role_expected and config.get("askOwners") is not True:
            raise AskReopenError(503, "Update Ribbon Field to reopen role asks here.")
        if config.get("askReopen") is not True:
            raise AskReopenError(503, "Update Ribbon Field to reopen dismissed asks here.")
        token = config["token"]
        if not isinstance(token, str) or not token:
            raise ValueError("Ribbon Field did not supply a token.")
    except AskReopenError:
        raise
    except (OSError, ValueError, KeyError, AttributeError, http.client.HTTPException) as error:
        raise AskReopenError(503, "Could not reach Ribbon Field. Open it on this Mac and try again.") from error

    request = urllib.request.Request(address + f"api/browser/asks/{ask_id}/reopen", data=b"{}", method="POST",
        headers={"Content-Type": "application/json", "X-Agent-Coord-Token": token, "Origin": address.rstrip("/")})
    try:
        with opener(request, timeout=10) as response:
            result = json.load(response)
            if response.status == 200 and result.get("id") == ask_id and result.get("status") == "open":
                return result
    except urllib.error.HTTPError as error:
        with error:
            if error.code == 400:
                try:
                    message = json.load(error).get("error")
                except (ValueError, AttributeError, OSError, http.client.HTTPException):
                    message = None
                raise AskReopenError(400, message or "Ribbon Field rejected the reopen. Refresh and check the ask in Closed.") from error
        raise AskReopenError(502, "Ribbon Field could not reopen this ask. Try again from Closed.") from error
    except (OSError, http.client.HTTPException) as error:
        raise AskReopenError(503, "Could not reach Ribbon Field. Open it on this Mac and try again.") from error
    except (ValueError, AttributeError):
        pass
    raise AskReopenError(502, "Ribbon Field did not confirm the reopen. Refresh to check where the ask is.")
