import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import files


TOKEN = "test-token-for-local-requests"
GRANT = "https://test.s3.us-east-1.amazonaws.com/file?X-Amz-Signature=private-value"


class Storage:
    """Exercise the real transport and journal without any network connection."""
    def __init__(self):
        self.record = None
        self.actor = "agent"
        self.body = b""
        self.part_size = 5
        self.multipart = False
        self.expected_requests = {}
        self.messages = {}
        self.part_numbers = []
        self.receipts = {}
        self.accepted_bytes = hashlib.sha256()
        self.fail_part = None
        self.fail_send = False
        self.fail_receipt = False
        self.fail_completion = False
        self.damage = False
        self.large = False
        self.expire_grant = False
        self.fail_single_response = False
        self.change_ready_on_retry = False
        self.large_read_limit = 0
        self.s3_gets = 0
        self.s3_puts = 0
        self.requests = []
        self.instances = set()

    def fail(self, request, code):
        raise HTTPError(request.full_url, code, "sensitive " + GRANT, {}, None)

    def open(self, request, timeout):
        target = urlsplit(request.full_url)
        method = request.get_method()
        headers = {key.lower(): value for key, value in request.header_items()}
        if target.hostname == "test.s3.us-east-1.amazonaws.com":
            assert "authorization" not in headers
            assert "x-stoic-client-instance" not in headers
            if method == "GET":
                self.s3_gets += 1
                return io.BytesIO(b"wrong" if self.damage else self.body)
            self.s3_puts += 1
            if self.expire_grant:
                self.expire_grant = False
                self.fail(request, 403)
            if self.fail_part == self.part_number:
                raise URLError("failed " + GRANT)
            if self.change_ready_on_retry:
                self.fail(request, 412)
            accumulated = hashlib.sha256()
            content = bytearray()
            size = 0
            while chunk := request.data.read(8 * files.BLOCK):
                self.large_read_limit = max(self.large_read_limit, len(chunk))
                accumulated.update(chunk)
                self.accepted_bytes.update(chunk)
                if not self.large:
                    content.extend(chunk)
                size += len(chunk)
            assert size == int(headers["content-length"])
            assert accumulated.hexdigest() == self.expect_sha
            self.part_numbers.append(self.part_number)
            self.body += bytes(content)
            if self.fail_single_response:
                self.fail_single_response = False
                self.change_ready_on_retry = True
                raise URLError("lost accepted PUT response")
            return io.BytesIO()
        assert target.hostname == "tryblume.ai"
        assert headers["authorization"] == "Bearer " + TOKEN
        self.instances.add(headers["x-stoic-client-instance"])
        query = parse_qs(target.query, keep_blank_values=True)
        data = json.loads(request.data) if request.data is not None else {}
        path = target.path
        self.requests.append((method, path, data, query))
        if path == "/api/auth/web/me":
            result = {"actor": self.actor, "id": "account"}
        elif path == "/api/files" and method == "GET":
            if "path" in query:
                if self.record is None or self.record["path"] != query["path"][0]:
                    self.fail(request, 404)
                result = self.record
            else:
                second = query.get("cursor") == ["next"]
                result = {"files": [self.record] if second else [], "folders": [] if second else ["reports"],
                          "next_cursor": None if second else "next"}
        elif path == "/api/files" and method == "POST":
            request_id = data["request_id"]
            if self.record and request_id not in self.expected_requests and not data["replace"]:
                self.fail(request, 409)
            if request_id not in self.expected_requests:
                self.expected_requests[request_id] = data
                self.record = {**data, "id": uuid4().hex, "state": "pending"}
            assert self.expected_requests[request_id] == data
            self.expect_sha = data["sha256"]
            self.part_number = 0
            result = {"file": self.record, "mode": "multipart" if self.multipart else "single",
                      "part_size": self.part_size, "put": {"url": GRANT, "headers": {"Content-Type": data["content_type"]}}}
            if self.record["state"] == "ready":
                result = {"file": self.record, "mode": "ready", "part_size": None, "put": None}
        elif path.endswith("/parts"):
            self.expect_sha = data["sha256"]
            self.part_number = data["part_number"]
            result = {"url": GRANT, "headers": {"x-amz-checksum-sha256": "signed"}}
        elif path.endswith("/complete"):
            assert self.accepted_bytes.hexdigest() == self.record["sha256"]
            self.record["state"] = "ready"
            if self.fail_completion:
                raise URLError("lost completion response")
            result = self.record
        elif self.record and path == "/api/files/" + self.record["id"]:
            if method == "DELETE":
                self.record["state"] = "deleted"
            result = self.record
        elif path.endswith("/download"):
            assert query["redirect"] == ["false"]
            result = {"url": GRANT}
        elif path.endswith("/download-receipts"):
            self.receipts[data["request_id"]] = data
            if self.fail_receipt:
                raise URLError("lost receipt response")
            result = {}
        elif path.endswith("/messages"):
            self.messages.setdefault(data["request_id"], {"id": uuid4().hex, **data})
            assert self.messages[data["request_id"]]["attachments"] == data["attachments"]
            if self.fail_send:
                raise URLError("lost message response")
            result = self.messages[data["request_id"]]
        else:
            raise AssertionError((path, method))
        return io.BytesIO(json.dumps(result).encode())


class FileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.path = self.directory / "input.pdf"
        self.path.write_bytes(b"abcde12345!")
        self.storage = Storage()
        opener = patch.object(files, "build_opener", return_value=self.storage)
        self.opener = opener.start()
        self.addCleanup(opener.stop)
        pause = patch.object(files.time, "sleep")
        pause.start()
        self.addCleanup(pause.stop)
        self.client = self.client_for_installation()

    def client_for_installation(self):
        journal = files.Journal(self.directory / "journal")
        self.addCleanup(journal.db.close)
        return files.Files(files.API(TOKEN, journal.instance), journal)

    def test_actor_and_private_persistent_installation(self):
        self.storage.actor = "user"
        with self.assertRaises(files.TransferError):
            self.client_for_installation()
        self.assertEqual(len(self.storage.instances), 1)
        self.assertEqual((self.directory / "journal").stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.directory / "journal/operations.sqlite3").stat().st_mode & 0o777, 0o600)
        self.assertEqual([r[0] for r in self.storage.requests], ["GET", "GET"])

    def test_accepted_single_put_can_lose_response(self):
        self.storage.fail_single_response = True
        result = self.client.upload(self.path)
        self.assertEqual(result["state"], "ready")
        self.assertEqual(self.storage.part_numbers, [0])

    def test_expired_grants_are_refreshed(self):
        self.storage.expire_grant = True
        self.client.upload(self.path)
        plans = [r for r in self.storage.requests if r[:2] == ("POST", "/api/files")]
        self.assertEqual(len(plans), 2)
        self.assertEqual(plans[0][2], plans[1][2])

    def test_ready_response_after_completion_connection_failure(self):
        self.storage.fail_completion = True
        with self.assertRaises(files.ServiceError):
            self.client.upload(self.path)
        self.client_for_installation().upload(self.path)
        self.assertEqual(self.storage.s3_puts, 1)
        self.assertEqual(len(self.storage.expected_requests), 1)

    def test_multipart_resumes_only_outstanding_parts(self):
        self.storage.multipart = True
        self.storage.fail_part = 2
        with self.assertRaises(files.ServiceError):
            self.client.upload(self.path)
        self.storage.fail_part = None
        complete = self.client_for_installation().upload(self.path)
        self.assertEqual(complete["state"], "ready")
        self.assertEqual(self.storage.part_numbers, [1, 2, 3])
        self.assertEqual(len(self.storage.expected_requests), 1)

    def test_attachment_send_response_loss_reuses_id_and_exact_version(self):
        self.storage.fail_send = True
        original = self.path.read_bytes()
        with self.assertRaises(files.ServiceError) as caught:
            self.client.send("q", "verify", [str(self.path)])
        self.assertNotIn(GRANT, str(caught.exception))
        self.path.write_bytes(b"changed later")
        self.storage.fail_send = False
        client = self.client_for_installation()
        result = client.send("q", "verify", [str(self.path)])
        self.assertEqual(result["attachments"], [self.storage.record["id"]])
        self.assertEqual(len(self.storage.messages), 1)
        self.assertEqual(original, self.storage.body)
        # No flushed result yet. Another process can recover the acknowledged send.
        client = self.client_for_installation()
        self.assertEqual(client.send("q", "verify", [str(self.path)]), result)
        client.report_success()
        self.path.write_bytes(original)
        client.send("q", "verify", [str(self.path)])
        self.assertEqual(len(self.storage.messages), 2)
        self.assertEqual(self.storage.s3_puts, 1)
        for member in (self.directory / "journal").iterdir():
            data = member.read_bytes()
            for sensitive in (TOKEN, GRANT, "verify", str(self.path)):
                self.assertNotIn(sensitive.encode(), data)

    def test_explicit_send_uuid_replays_after_success(self):
        client = self.client
        supplied = str(uuid4())
        one = client.send("personal", "received", [], supplied)
        client.report_success()
        two = client.send("personal", "received", [], supplied)
        self.assertEqual(one, two)
        self.assertEqual(len(self.storage.messages), 1)

    def test_download_receipt_retry_uses_verified_destination(self):
        record = self.client.upload(self.path)
        destination = self.directory / "download"
        self.storage.fail_receipt = True
        message_id = uuid4().hex
        with self.assertRaises(files.ServiceError):
            self.client.download(record["id"], destination, message_id)
        self.assertEqual(destination.read_bytes(), self.path.read_bytes())
        self.storage.fail_receipt = False
        self.client_for_installation().download(record["id"], destination, message_id)
        self.assertEqual(self.storage.s3_gets, 1)
        self.assertEqual(len(self.storage.receipts), 1)
        receipt, = self.storage.receipts.values()
        self.assertEqual(receipt["message_id"], message_id)
        self.assertEqual(receipt["sha256"], hashlib.sha256(self.path.read_bytes()).hexdigest())

    def test_bad_download_preserves_destination_and_emits_no_receipt(self):
        record = self.client.upload(self.path)
        self.storage.damage = True
        destination = self.directory / "download"
        destination.write_bytes(b"preserve")
        with self.assertRaisesRegex(files.TransferError, "verification"):
            self.client.download(record["id"], destination)
        self.assertEqual(destination.read_bytes(), b"preserve")
        self.assertEqual(self.storage.receipts, {})

    def test_download_filename_and_unexpected_destinations(self):
        self.assertEqual(files.safe_name("../../outside/name.pdf"), "name.pdf")
        self.assertEqual(files.safe_name(r"..\outside\name.pdf"), "name.pdf")
        for value in ["..", ".", "/"]:
            with self.assertRaises(files.TransferError):
                files.safe_name(value)
        for bad in ["https://evil.invalid", "https://s3.amazonaws.com.evil.invalid",
                    "https://joe@s3.amazonaws.com/key", "http://s3.amazonaws.com/key"]:
            with self.assertRaises(files.TransferError):
                files.s3_request({"url": bad}, "GET")
        with self.assertRaises(files.TransferError):
            files.s3_request({"url": GRANT, "headers": {"Authorization": TOKEN}}, "PUT")
        self.assertIsNone(files.NoRedirect().redirect_request(None, None, 307, None, None, GRANT))
        self.opener.assert_called_with(files.NoRedirect)

    def test_list_pages_and_trash(self):
        record = self.client.upload(self.path)
        self.assertEqual(list(self.client.list_pages(""))[1]["files"][0]["id"], record["id"])
        self.assertEqual(self.client.remove("path:input.pdf")["state"], "deleted")
        self.assertEqual(self.storage.requests[-1][:2], ("DELETE", "/api/files/" + record["id"]))

    def test_conflicting_local_attachment_requires_explicit_replace(self):
        first = self.client.upload(self.path)
        self.client.report_success()
        self.path.write_bytes(b"new content")
        with self.assertRaisesRegex(files.TransferError, "different bytes"):
            self.client.send("q", "read", [str(self.path)])
        self.assertEqual(self.storage.s3_puts, 1)
        with self.assertRaises(files.ServiceError) as conflict:
            self.client.upload(self.path)
        self.assertEqual(conflict.exception.status, 409)
        self.storage.accepted_bytes = hashlib.sha256()
        replacement = self.client.upload(self.path, replace=True)
        self.assertNotEqual(first["id"], replacement["id"])
        self.assertEqual(replacement["sha256"], hashlib.sha256(self.path.read_bytes()).hexdigest())

    def test_reject_unexpected_attachment_count_before_upload(self):
        with self.assertRaisesRegex(files.TransferError, "ten attachments"):
            self.client.send("q", "read", [str(self.path)] * 11)
        self.assertEqual(self.storage.s3_puts, 0)
        self.assertEqual(len(self.storage.messages), 0)

    def test_read_bounded_gibibyte_multipart_and_verify(self):
        self.storage.multipart = self.storage.large = True
        self.storage.part_size = 100 * files.BLOCK
        size = 1024 * files.BLOCK
        with self.path.open("wb") as stream:
            stream.truncate(size)
        record = self.client.upload(self.path)
        self.assertEqual(record["size_bytes"], size)
        self.assertEqual(self.storage.part_numbers, list(range(1, 12)))
        self.assertEqual(self.storage.large_read_limit, files.BLOCK)
        self.assertEqual(self.storage.accepted_bytes.hexdigest(), record["sha256"])


if __name__ == "__main__":
    unittest.main()
