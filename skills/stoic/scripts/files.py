#!/usr/bin/env python3
"""Upload, download, and exchange immutable Stoic files using an agent credential."""
import argparse
from contextlib import closing, contextmanager
import hashlib
import http.client
import json
import mimetypes
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import build_opener, Request
from uuid import UUID, uuid4

from read_context import NoRedirect, ORIGIN, agent_token


BLOCK = 1024 * 1024
FILE_ID = re.compile(r"[a-fA-F0-9]{32}")
NETWORK_ERRORS = (URLError, TimeoutError, ConnectionError, http.client.HTTPException)


class TransferError(Exception):
    pass


class ServiceError(TransferError):
    def __init__(self, service, status):
        self.status = status
        message = f"{service} returned HTTP {status}." if status else f"{service} connection failed."
        super().__init__(message)


def retry(operation, *, refresh_grant=False):
    for attempt in range(4):
        try:
            return operation()
        except ServiceError as error:
            temporary = error.status in {0, 408, 429, 500, 502, 503, 504}
            if refresh_grant and error.status == 403:
                temporary = True
            if not temporary or attempt == 3:
                raise
            time.sleep(2 ** attempt)


@contextmanager
def open_request(request, service):
    # The API token and grants stay inside their own requests. A redirect from
    # either origin must never replay the original headers at a new origin.
    try:
        with build_opener(NoRedirect).open(request, timeout=90) as response:
            yield response
    except HTTPError as error:
        error.close()
        raise ServiceError(service, error.code) from None
    except NETWORK_ERRORS:
        raise ServiceError(service, 0) from None


def s3_request(grant, method, body=None, size=None):
    target = urlsplit(grant["url"])
    if (target.scheme != "https" or not target.hostname or target.username is not None
            or target.password is not None or target.port not in (443, None) or target.fragment
            or not re.fullmatch(r"(?:[a-z0-9.-]+\.)?s3(?:[.-][a-z0-9-]+)*\.amazonaws\.com", target.hostname)):
        raise TransferError("Stoic returned an invalid S3 destination.")
    headers = {}
    for name, value in grant.get("headers", {}).items():
        field = name.lower()
        if field in {"content-type", "content-length", "if-none-match", "content-md5"} or field.startswith("x-amz-"):
            headers[field] = value
        else:
            raise TransferError("Stoic returned an unexpected S3 request header.")
    if size is not None:
        headers["content-length"] = str(size)
    return Request(grant["url"], method=method, headers=headers, data=body)


class API:
    def __init__(self, token, instance):
        self.headers = {"Authorization": "Bearer " + token, "X-Stoic-Client-Instance": instance}

    def call(self, method, route, body=None, **query):
        if not route.startswith("/api/"):
            raise TransferError("Invalid Stoic API route.")
        if query:
            route += "?" + urlencode({k: v for k, v in query.items() if v is not None})
        headers = dict(self.headers)
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        request = Request(ORIGIN + route, method=method, headers=headers, data=data)

        def perform():
            with open_request(request, "Stoic") as response:
                content = response.read()
            return json.loads(content) if content else {}

        return retry(perform)


class Journal:
    """Only opaque operation fingerprints, IDs, and confirmed part numbers reach disk."""
    def __init__(self, directory):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
        path = directory / "operations.sqlite3"
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
        os.chmod(path, 0o600)
        self.db = sqlite3.connect(path, timeout=30)
        with self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS installation (id INTEGER PRIMARY KEY, uuid TEXT)")
            self.db.execute("INSERT OR IGNORE INTO installation VALUES (1, ?)", (str(uuid4()),))
            self.db.execute("""CREATE TABLE IF NOT EXISTS operations (
                fingerprint TEXT PRIMARY KEY, request_id TEXT NOT NULL, phase TEXT, attachments TEXT)""")
            self.db.execute("CREATE TABLE IF NOT EXISTS parts (request_id TEXT, number INTEGER, PRIMARY KEY(request_id, number))")
        self.instance = self.db.execute("SELECT uuid FROM installation WHERE id = 1").fetchone()[0]

    def start(self, account, action, intent, supplied=None):
        encoded = json.dumps([account, action, intent, supplied], sort_keys=True).encode()
        fingerprint = hashlib.sha256(encoded).hexdigest()
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO operations VALUES (?, ?, '', NULL)",
                            (fingerprint, supplied or str(uuid4())))
            row = self.db.execute("SELECT request_id, phase, attachments FROM operations WHERE fingerprint = ?",
                                  (fingerprint,)).fetchone()
        return fingerprint, *row

    def phase(self, key, value):
        with self.db:
            self.db.execute("UPDATE operations SET phase = ? WHERE fingerprint = ?", (value, key))

    def attachments(self, key, ids):
        with self.db:
            self.db.execute("UPDATE operations SET attachments = ? WHERE fingerprint = ?", (json.dumps(ids), key))

    def confirmed_parts(self, request_id):
        return {row[0] for row in self.db.execute("SELECT number FROM parts WHERE request_id = ?", (request_id,))}

    def accept_part(self, request_id, number):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO parts VALUES (?, ?)", (request_id, number))

    def finish(self, key, request_id):
        with self.db:
            self.db.execute("DELETE FROM operations WHERE fingerprint = ? AND request_id = ?", (key, request_id))
            self.db.execute("DELETE FROM parts WHERE request_id = ?", (request_id,))


class FileSection:
    def __init__(self, stream, offset, size):
        self.stream = stream
        self.stream.seek(offset)
        self.remaining = size

    def read(self, requested=BLOCK):
        amount = min(self.remaining, BLOCK, requested if requested >= 0 else BLOCK)
        if not amount:
            return b""
        data = self.stream.read(amount)
        if not data:
            raise TransferError("The local file became shorter during upload.")
        self.remaining -= len(data)
        return data


def checksum(stream, offset, size):
    digest = hashlib.sha256()
    section = FileSection(stream, offset, size)
    while chunk := section.read():
        digest.update(chunk)
    return digest.hexdigest()


def safe_name(path):
    name = PurePosixPath(path.replace("\\", "/")).name
    name = "".join(c if c.isprintable() else "_" for c in name)
    if name in {"", ".", ".."}:
        raise TransferError("Specify the download destination with -o.")
    return name


def file_id(value):
    if not FILE_ID.fullmatch(value):
        raise TransferError("Expected a Stoic file or message ID.")
    return value.lower()


def valid_request_id(value):
    try:
        parsed = UUID(value)
        if parsed.version == 4:
            return str(parsed)
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("expected a UUIDv4")


def public_file(record):
    return {k: record[k] for k in ("id", "path", "state", "size_bytes", "sha256") if k in record}


class Files:
    def __init__(self, api, journal):
        self.api = api
        self.journal = journal
        actor = api.call("GET", "/api/auth/web/me")
        if actor.get("actor") != "agent" or not actor.get("id"):
            raise TransferError("Stoic must authenticate this credential as an agent.")
        self.account = actor["id"]
        self.acknowledged = []

    def report_success(self):
        # A process killed before stdout is flushed retains the original request ID.
        for key, request_id in self.acknowledged:
            self.journal.finish(key, request_id)
        self.acknowledged.clear()

    def lookup(self, identifier):
        if identifier.startswith("id:"):
            return self.api.call("GET", "/api/files/" + file_id(identifier[3:]))
        if FILE_ID.fullmatch(identifier):
            return self.api.call("GET", "/api/files/" + identifier)
        return self.api.call("GET", "/api/files", path=identifier.removeprefix("path:"))

    @staticmethod
    def put_bytes(grant, stream, offset, size):
        request = s3_request(grant, "PUT", FileSection(stream, offset, size), size)
        with open_request(request, "S3"):
            pass

    def upload(self, local, path=None, replace=False, supplied=None, reuse_existing=False):
        with local.open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            digest = checksum(stream, 0, size)
            path = path or local.name
            if reuse_existing:
                try:
                    current = self.lookup("path:" + path)
                except ServiceError as error:
                    if error.status != 404:
                        raise
                else:
                    if current["sha256"] == digest and current["size_bytes"] == size and current["state"] == "ready":
                        return current
                    raise TransferError("Attachment path already contains different bytes. Upload with --path or --replace first.")
            body = {"path": path, "content_type": mimetypes.guess_type(path)[0] or "application/octet-stream",
                    "size_bytes": size, "sha256": digest, "replace": replace}
            key, request_id, phase, _ = self.journal.start(self.account, "upload", body, supplied)
            body["request_id"] = request_id

            def initiate():
                return self.api.call("POST", "/api/files", body)

            plan = initiate()
            record = plan["file"]
            route = "/api/files/" + file_id(record["id"])
            if plan["mode"] != "ready" and record["state"] != "ready":
                if phase != "uploaded":
                    if plan["mode"] == "single":
                        def upload_single():
                            nonlocal plan
                            if plan is None:
                                plan = initiate()
                            grant, plan = plan, None
                            if grant["mode"] != "ready":
                                self.put_bytes(grant["put"], stream, 0, size)
                        try:
                            retry(upload_single, refresh_grant=True)
                        except ServiceError as error:
                            # A previous PUT may have succeeded before the connection failed.
                            if error.status != 412:
                                raise
                    elif plan["mode"] == "multipart":
                        part_size = int(plan["part_size"])
                        if part_size < 1:
                            raise TransferError("Stoic supplied an invalid multipart size.")
                        confirmed = self.journal.confirmed_parts(request_id)
                        for number, offset in enumerate(range(0, size, part_size), 1):
                            if number in confirmed:
                                continue
                            length = min(size - offset, part_size)
                            part = {"part_number": number, "sha256": checksum(stream, offset, length)}

                            def upload_part():
                                grant = self.api.call("POST", route + "/parts", part)
                                self.put_bytes(grant, stream, offset, length)

                            retry(upload_part, refresh_grant=True)
                            self.journal.accept_part(request_id, number)
                    else:
                        raise TransferError("Stoic supplied an unknown upload mode.")
                    self.journal.phase(key, "uploaded")
                record = self.api.call("POST", route + "/complete", {})
                deadline = time.monotonic() + 1800
                while record["state"] == "pending":
                    if time.monotonic() >= deadline:
                        raise TransferError("Verification is still pending. Run the same upload command to resume.")
                    time.sleep(2)
                    record = self.api.call("GET", route)
            if record["state"] != "ready" or record["size_bytes"] != size or record["sha256"] != digest:
                raise TransferError("Stoic did not verify this upload.")
            self.acknowledged.append((key, request_id))
            return record

    def download(self, identifier, output=None, message_id=None):
        record = self.lookup(identifier)
        route = "/api/files/" + file_id(record["id"])
        dest = output if output is not None else Path(safe_name(record["path"]))
        query = {"redirect": "false"}
        receipt = {"sha256": record["sha256"]}
        if message_id is not None:
            query["message_id"] = receipt["message_id"] = file_id(message_id)
        intent = [record["id"], str(dest.absolute()), message_id]
        key, request_id, phase, _ = self.journal.start(self.account, "download", intent)
        # Publish only verified bytes. If a receipt was interrupted, first check
        # the already published local copy before contacting S3 again.
        installed = False
        if phase == "verified" and dest.is_file() and not dest.is_symlink():
            with dest.open("rb") as stream:
                size = os.fstat(stream.fileno()).st_size
                installed = size == record["size_bytes"] and checksum(stream, 0, size) == record["sha256"]
        if not installed:
            if output is None and (dest.exists() or dest.is_symlink()):
                raise TransferError("Download destination exists. Use -o to replace it.")

            def fetch():
                grant = self.api.call("GET", route + "/download", **query)
                request = s3_request(grant, "GET")
                with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as temporary:
                    name = Path(temporary.name)
                    try:
                        digest = hashlib.sha256()
                        count = 0
                        with open_request(request, "S3") as response:
                            while chunk := response.read(BLOCK):
                                count += len(chunk)
                                if count > record["size_bytes"]:
                                    raise TransferError("Downloaded file exceeds its registered size.")
                                digest.update(chunk)
                                temporary.write(chunk)
                        if count != record["size_bytes"] or digest.hexdigest() != record["sha256"]:
                            raise TransferError("Downloaded file failed size or SHA-256 verification.")
                        temporary.flush()
                        os.fsync(temporary.fileno())
                        self.journal.phase(key, "verified")
                        if output is None:
                            os.link(name, dest)  # Refuse a concurrent destination collision.
                        else:
                            os.replace(name, dest)
                    finally:
                        name.unlink(missing_ok=True)

            retry(fetch, refresh_grant=True)
        self.api.call("POST", route + "/download-receipts", {**receipt, "request_id": request_id})
        self.acknowledged.append((key, request_id))
        return {"id": record["id"], "output": str(dest), "size_bytes": record["size_bytes"], "sha256": record["sha256"]}

    def attachment(self, value):
        if value.startswith(("id:", "path:")) or FILE_ID.fullmatch(value):
            record = self.lookup(value)
        else:
            local = Path(value).expanduser()
            record = self.upload(local, reuse_existing=True) if local.is_file() else self.lookup("path:" + value)
        if record["state"] != "ready":
            raise TransferError("Attachment must be a ready file.")
        return file_id(record["id"])

    def send(self, mailbox, text, attachments, supplied=None):
        if not 1 <= len(text.strip()) <= 16000 or len(attachments) > 10:
            raise TransferError("Send requires 1 to 16,000 text characters and at most ten attachments.")
        intent = [mailbox, text, attachments, str(Path.cwd()) if attachments else None]
        key, request_id, _, saved = self.journal.start(self.account, "send", intent, supplied)
        if saved is None:
            ids = [self.attachment(value) for value in attachments]
            if len(ids) != len(set(ids)):
                raise TransferError("Specify each attachment once.")
            self.journal.attachments(key, ids)
        else:
            ids = json.loads(saved)
        record = self.api.call("POST", f"/api/agent-inbox/{mailbox}/messages",
                               {"request_id": request_id, "text": text, "attachments": ids})
        message_id = file_id(record["id"])
        self.acknowledged.append((key, request_id))
        return {"id": message_id, "request_id": request_id, "mailbox": mailbox, "attachments": ids}

    def list_pages(self, folder):
        cursor = None
        while True:
            page = self.api.call("GET", "/api/files", folder=folder, cursor=cursor)
            yield {"folders": page["folders"], "files": [public_file(record) for record in page["files"]]}
            cursor = page.get("next_cursor")
            if not cursor:
                break

    def remove(self, identifier):
        key, request_id, _, saved = self.journal.start(self.account, "remove", identifier)
        if saved is None:
            identity = file_id(self.lookup(identifier)["id"])
            self.journal.attachments(key, [identity])
        else:
            identity, = json.loads(saved)
        try:
            self.api.call("DELETE", "/api/files/" + identity)
        except ServiceError as error:
            if error.status != 404 or saved is None:
                raise
        self.acknowledged.append((key, request_id))
        return {"id": identity, "state": "deleted"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    put = commands.add_parser("put", help="Upload a local file")
    put.add_argument("local", type=Path)
    put.add_argument("--path")
    put.add_argument("--replace", action="store_true")
    put.add_argument("--request-id", type=valid_request_id)
    get = commands.add_parser("get", help="Download and verify a file")
    get.add_argument("identifier")
    get.add_argument("-o", "--output", type=Path)
    get.add_argument("--message-id", help="Inbox message carrying this attachment")
    listing = commands.add_parser("ls", help="List a folder, one JSON object per page")
    listing.add_argument("folder", nargs="?", default="")
    remove = commands.add_parser("rm", help="Move a file to the trash")
    remove.add_argument("identifier")
    send = commands.add_parser("send", help="Send an inbox message with optional local or stored files")
    send.add_argument("text")
    send.add_argument("--mailbox", choices=["q", "personal"], required=True)
    send.add_argument("--attach", action="append", default=[], metavar="FILE")
    send.add_argument("--request-id", type=valid_request_id)
    args = parser.parse_args()
    base = Path(os.environ.get("XDG_STATE_HOME", "~/.local/state")).expanduser()
    journal = Journal(base / "stoic" / "file-transfers")
    with closing(journal.db):
        files = Files(API(agent_token(), journal.instance), journal)
        if args.command == "put":
            result = public_file(files.upload(args.local, args.path, args.replace, args.request_id))
        elif args.command == "get":
            result = files.download(args.identifier, args.output, args.message_id)
        elif args.command == "rm":
            result = files.remove(args.identifier)
        elif args.command == "send":
            result = files.send(args.mailbox, args.text, args.attach, args.request_id)
        else:
            for page in files.list_pages(args.folder):
                print(json.dumps(page))
            return
        print(json.dumps(result), flush=True)
        files.report_success()


if __name__ == "__main__":
    try:
        main()
    except TransferError as exc:
        sys.exit(str(exc))
    except (OSError, sqlite3.Error):
        sys.exit("Local file or transfer journal operation failed. Check the path, permissions, and free space.")
    except (KeyError, TypeError, ValueError):
        sys.exit("Invalid Stoic credential, API response, or transfer input.")
