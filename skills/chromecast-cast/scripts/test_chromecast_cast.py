"""Offline checks for source isolation, seek support, and cast ownership."""

import importlib.util
import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

SPEC = importlib.util.spec_from_file_location(
    "chromecast_cast", Path(__file__).with_name("chromecast_cast.py"),
)
sender = importlib.util.module_from_spec(SPEC)
sys.modules["chromecast_cast"] = sender
SPEC.loader.exec_module(sender)


class SenderTests(unittest.TestCase):
    def test_status_distinguishes_missing_and_ambiguous_receivers(self):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch

        devices = [SimpleNamespace(uuid=str(i), friendly_name="Den") for i in range(2)]
        for found, expected in (([], "not found"), (devices, "multiple")):
            with (self.subTest(expected=expected), tempfile.TemporaryDirectory() as temporary,
                  patch.object(sys, "argv", ["cast", "status", "--receiver", "Den"]),
                  patch.object(sender, "STATE_DIRECTORY", Path(temporary)),
                  patch.object(sender.signal, "signal"), patch.object(sender.logging, "disable"),
                  patch.object(sender, "discover", return_value=found),
                  patch.object(sender, "connection") as connect, redirect_stdout(io.StringIO()) as output):
                self.assertEqual(sender.main(), 1)
                connect.assert_not_called()
                stored = json.loads((Path(temporary) / "failures.jsonl").read_text())
                self.assertEqual(stored["message"], json.loads(output.getvalue())["message"])
                self.assertIn(expected, stored["message"].lower())

    def test_read_and_stop_requests_cannot_launch_a_receiver_app(self):
        requests = []

        def send(command, *, callback_function, inc_session_id):
            requests.append((command, inc_session_id))
            callback_function(True, {"type": "MEDIA_STATUS", "status": []})

        device = SimpleNamespace(
            status=SimpleNamespace(app_id=sender.DEFAULT_MEDIA_RECEIVER),
            media_controller=SimpleNamespace(send_message_nocheck=send),
        )
        self.assertIsNone(sender.fresh_media(device))
        sender.stop_media(device, {"mediaSessionId": 8})
        self.assertEqual(requests, [
            ({"type": "GET_STATUS"}, False),
            ({"type": "STOP", "mediaSessionId": 8}, True),
        ])
        device.status.app_id = "OTHER_APP"
        self.assertIsNone(sender.fresh_media(device))
        self.assertEqual(len(requests), 2)

    def test_file_server_serves_only_the_selected_file_and_supports_seeking(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            media = directory / "example.mp4"
            media.write_bytes(b"0123456789")
            with sender.serve_file(media, "127.0.0.1", "video/mp4", directory) as url:
                request = urllib.request.Request(url, headers={"Range": "bytes=3-5"})
                with urllib.request.urlopen(request) as response:
                    self.assertEqual(response.status, 206)
                    self.assertEqual(response.headers["Content-Range"], "bytes 3-5/10")
                    self.assertEqual(response.read(), b"345")
                request = urllib.request.Request(url, headers={"Range": "bytes=-2"})
                with urllib.request.urlopen(request) as response:
                    self.assertEqual(response.read(), b"89")
                with urllib.request.urlopen(urllib.request.Request(url, method="HEAD")) as response:
                    self.assertEqual(response.headers["Content-Length"], "10")
                    self.assertEqual(response.read(), b"")
                request = urllib.request.Request(url, headers={"Range": "bytes=15-20"})
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(request)
                self.assertEqual(caught.exception.code, 416)
                for suffix in ("/example.mp4", "/../example.mp4", "/"):
                    with self.assertRaises(urllib.error.HTTPError) as caught:
                        urllib.request.urlopen(url.rsplit("/", 1)[0] + suffix)
                    self.assertEqual(caught.exception.code, 404)

    def test_replacement_sessions_do_not_belong_to_the_sender(self):
        device = SimpleNamespace(status=SimpleNamespace(
            app_id=sender.DEFAULT_MEDIA_RECEIVER, session_id="receiver-session",
        ))
        media = {"mediaSessionId": 8, "media": {"contentId": "https://example.test/video.mp4"}}
        receipt = {
            "receiver_session": "receiver-session", "media_session": 8,
            "source_digest": sender.fingerprint("https://example.test/video.mp4"),
        }
        self.assertTrue(sender.owns_media(device, media, receipt))
        media["mediaSessionId"] = 9
        self.assertFalse(sender.owns_media(device, media, receipt))
        media["mediaSessionId"] = 8
        device.status.session_id = "replacement-session"
        self.assertFalse(sender.owns_media(device, media, receipt))
        self.assertFalse(sender.owns_media(device, None, receipt))

    def test_failures_do_not_persist_signed_sources_and_have_bounded_retention(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / "failures.jsonl").write_text("x" * 262145)
            sender.record_failure(directory, "play", RuntimeError("https://example.test/video?secret=credential"))
            current = (directory / "failures.jsonl").read_text()
            entry = json.loads(current)
            self.assertNotIn("credential", current)
            self.assertEqual(entry["operation"], "play")
            self.assertEqual(entry["reason"], "RuntimeError")
            self.assertTrue((directory / "failures.previous.jsonl").exists())

    def test_source_requires_media_and_does_not_treat_a_watch_page_as_video(self):
        with self.assertRaises(sender.CastError):
            sender.parse_source("https://example.test/watch?id=123", None)
        with self.assertRaises(sender.CastError):
            sender.parse_source("https://user:password@example.test/video.mp4", None)
        source, content_type, local = sender.parse_source("https://example.test/live.m3u8", None)
        self.assertEqual(source, "https://example.test/live.m3u8")
        self.assertEqual(content_type, "application/vnd.apple.mpegurl")
        self.assertFalse(local)


if __name__ == "__main__":
    unittest.main()
