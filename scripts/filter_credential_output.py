#!/usr/bin/env python3
"""Withhold known credential values from tool output before the model reads it.

Runs as a PostToolUse hook in Claude Code and Codex. It compares output with
the exact values stored on this Mac, never with patterns, so hashes and
identifiers are not affected. Any failure leaves the output unchanged.

    filter_credential_output.py claude|codex   (hook input on stdin)
    filter_credential_output.py names          (list the protected names)
"""

import json
import os
import re
import sys
import time

HOME = os.path.expanduser("~")
CREDENTIAL_DIRECTORY = "/opt/projects/secrets"
CREDENTIAL_FILES = tuple(os.path.join(HOME, name) for name in (
    ".zshrc", ".config/stoic/codex-token", ".config/grafana/service-account-token",
    ".local/state/aos/stoic-home-token", ".local/state/agent-coord/state.sqlite3.external-work-token",
    ".codex/auth.json", ".gemini/oauth_creds.json", ".config/muse/auth.json", ".config/gh/hosts.yml",
)) + ("/opt/projects/stoic/.env", "/opt/projects/rig/apps/rig/.env")
LOG_PATH = os.path.join(HOME, ".local/state/credential-output-filter/events.jsonl")
LOG_LIMIT = 1_000_000

SECRET_NAME = re.compile(r"key|token|secret|passw|credential|private|(^|_)pat(_|$)", re.I)
PUBLIC_NAME = re.compile(r"key_?id|_file|_path|public|\.pub$|username|email|login$|tokens$|url$|account_id|authorized_entry"
                         r"|arn|kms", re.I)
ASSIGNMENT = re.compile(r"\s*#?\s*(?:export\s+)?#?([\w.-]+)\s*[=:]\s*(.+)")
TOKEN_TEXT = re.compile(r"[A-Za-z0-9+/=_.\-]{16,}")
CHUNK = 8        # Every fragment of 2 * CHUNK - 1 characters contains one aligned chunk.
FRAGMENT = 20    # Shorter fragments can be public, such as the account number in a Stripe key.
MINIMUM = 10     # Shorter values could be ordinary words.


def leaves(value, name=""):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from leaves(item, str(key))
    elif isinstance(value, list):
        for item in value:
            yield from leaves(item, name)
    elif isinstance(value, str):
        yield name, value


def file_values(path):
    """Yield (name, value) for each credential in one file."""
    base = os.path.basename(path)
    if PUBLIC_NAME.search(base) or os.path.getsize(path) > 100_000:
        return
    with open(path, encoding="utf-8", errors="replace") as file:
        text = file.read().strip()
    if text.startswith("{"):
        for name, value in leaves(json.loads(text)):
            if "PRIVATE KEY" in value:
                yield from ((base + ":" + name, line) for line in private_key_lines(value))
            elif (SECRET_NAME.search(name) or name == "d") and not PUBLIC_NAME.search(name):
                yield base + ":" + name, value
    elif "PRIVATE KEY" in text:
        yield from ((base, line) for line in private_key_lines(text))
    elif "\n" not in text and not re.match(r"[A-Z][A-Z0-9_]*=", text):
        yield base, text
    else:
        for line in text.splitlines():
            assigned = ASSIGNMENT.match(line)
            if assigned:
                name, value = assigned.groups()
                if SECRET_NAME.search(name) and not PUBLIC_NAME.search(name):
                    yield base + ":" + name, re.split(r"\s+#", value)[0]
            elif path.startswith(CREDENTIAL_DIRECTORY) and len(line.strip()) >= 24 and " " not in line.strip():
                yield base, line


def private_key_lines(text):
    lines = [line.strip() for line in text.replace("\\n", "\n").splitlines() if line.strip() and "---" not in line]
    return [line for line in lines[1:] if len(line) >= FRAGMENT]  # The first line is a common header.


def load_values(directory=CREDENTIAL_DIRECTORY, files=CREDENTIAL_FILES):
    values, paths = {}, list(files)
    for parent, _, names in os.walk(directory):
        paths += [os.path.join(parent, name) for name in names]
    for path in sorted(paths):
        try:
            for name, value in file_values(path):
                value = value.strip().strip("\"'")
                if len(value) >= MINIMUM and not value.isalpha() and " " not in value \
                        and not value.startswith(("/", "~", "$", "http")):
                    values.setdefault(value, name)
        except (OSError, ValueError):
            continue  # An unreadable file must not disable protection for the others.
    return values


def private_part(value):
    """Drop the parts of a credential that also appear in public identifiers."""
    if value.startswith("eyJ") and value.count(".") == 2:
        return value.rsplit(".", 1)[1]
    if value.startswith(("sk_live_", "sk_test_", "rk_live_", "rk_test_")):
        return value[32:]
    return value


class Filter:
    def __init__(self, values):
        self.whole = sorted(values.items(), key=lambda item: -len(item[0]))
        self.chunks = {}
        for value, name in values.items():
            part = private_part(value)
            if len(part) >= FRAGMENT:
                for start in range(0, len(part) - CHUNK + 1, CHUNK):
                    self.chunks.setdefault(part[start:start + CHUNK], (part, start, name))
        self.found = {}

    def withhold(self, name):
        self.found[name] = self.found.get(name, 0) + 1
        return "[credential withheld: " + name + "]"

    def token(self, match):
        text = match.group()
        for index in range(len(text) - CHUNK + 1):
            known = self.chunks.get(text[index:index + CHUNK])
            if known is None:
                continue
            part, start, name = known
            left = right = 0
            while left < min(index, start) and text[index - left - 1] == part[start - left - 1]:
                left += 1
            end, limit = index + CHUNK, start + CHUNK
            while end + right < len(text) and limit + right < len(part) and text[end + right] == part[limit + right]:
                right += 1
            if left + CHUNK + right >= FRAGMENT:
                return text[:index - left] + self.withhold(name) + TOKEN_TEXT.sub(self.token, text[end + right:])
        return text

    def text(self, text):
        for value, name in self.whole:
            if value in text:
                text = text.replace(value, self.withhold(name))
        return TOKEN_TEXT.sub(self.token, text)

    def apply(self, value):
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self.apply(item) for item in value]
        if isinstance(value, dict):
            return {key: self.apply(item) for key, item in value.items()}
        return value


def record(entry):
    os.makedirs(os.path.dirname(LOG_PATH), mode=0o700, exist_ok=True)
    if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > LOG_LIMIT:
        os.replace(LOG_PATH, LOG_PATH + ".1")
    with open(LOG_PATH, "a", encoding="utf-8") as file:
        file.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **entry}) + "\n")


def respond(client, event, values):
    """Return (hook output or None, names found)."""
    failed = event.get("hook_event_name") == "PostToolUseFailure"
    original = event.get("error") if failed else event.get("tool_response")
    filtering = Filter(values)
    filtered = filtering.apply(original)
    if not filtering.found or failed:  # Neither client can replace the output of a failed Claude command.
        return None, filtering.found
    if client == "codex":
        text = filtered if isinstance(filtered, str) else json.dumps(filtered)
        return {"decision": "block", "reason": "The command completed. Its output, with credentials withheld:\n" + text}, \
            filtering.found
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "updatedToolOutput": filtered}}, filtering.found


def main(arguments):
    if arguments == ["names"]:
        print("\n".join(sorted(set(load_values().values()))))
        return
    client = arguments[0] if arguments else "claude"
    context = {"client": client}
    try:
        event = json.load(sys.stdin)
        context.update(session=event.get("session_id"), tool=event.get("tool_name"))
        output, found = respond(client, event, load_values())
        if output:
            print(json.dumps(output))
        if found:
            record({**context, "names": found, "outcome": "withheld" if output else "exposed"})
    except Exception as error:  # Fail open. The exception text could quote the output, so only its type is kept.
        try:
            record({**context, "outcome": "failed", "error": type(error).__name__})
        except OSError:
            pass


if __name__ == "__main__":
    main(sys.argv[1:])
