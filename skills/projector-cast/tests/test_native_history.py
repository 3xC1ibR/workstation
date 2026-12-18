"""Exercise the native command path against simulated HTTP and a temporary ledger."""

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import cast_history
import streaming_catalog

# No AirPlay installation or device discovery is needed for native history.
with patch.dict(sys.modules, {name: Mock() for name in (
    "pyatv", "pyatv.auth.hap_pairing", "pyatv.const", "pyatv.interface",
    "pyatv.protocols.airplay.auth", "pyatv.protocols.airplay.player", "pyatv.support.http",
)}):
    import projector_cast


def response(body=b"", status=200):
    result = Mock(status=status)
    result.read.return_value = body
    return result


class NativeHistoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        receiver = SimpleNamespace(device=SimpleNamespace(address="receiver.invalid"))
        self.enterContext(patch.object(projector_cast, "select_receiver", return_value=receiver))
        self.enterContext(patch.object(projector_cast, "report"))
        self.enterContext(patch("roku_playback.time")).monotonic.side_effect = range(100)
        self.active = response(b'<active-app><app id="12"/></active-app>')
        self.idle = response(b'<player state="close"/>')
        self.connection = self.enterContext(patch("roku_playback.HTTPConnection")).return_value
        self.args = SimpleNamespace(command="native-play", app="netflix", content_id="1234",
                                    title="Example", media_type="movie", receiver=None,
                                    timeout=10, minutes=None, year=None, series=False,
                                    season=None, episode=None, advance=False)

    def check_timeout(self, expected):
        with self.assertRaisesRegex(projector_cast.CastError, "TimeoutError"):
            asyncio.run(projector_cast.run(self.args, self.directory))
        failure = json.loads((self.directory / "last-native-failure.json").read_text())
        self.assertEqual(failure["message"], "TimeoutError")
        history = cast_history.recent(self.directory)
        self.assertEqual([(row["content_id"], row["outcome"]) for row in history], expected)
        return history

    def test_play_title_response_timeout_records_one_unverified_launch(self):
        self.args.command = "play-title"
        target = dict(app="netflix", content_id="5678", media_type="movie")
        result = dict(targets=[target], title="Example (2020)", tmdb="movie/9",
                      minutes=90, season=None, episode=None)
        self.connection.getresponse.side_effect = [self.active, self.idle, TimeoutError()]
        with patch.object(streaming_catalog, "lookup", return_value=result):
            history = self.check_timeout([("5678", "unverified")])
        self.assertEqual(history[0]["title"], result["title"])
        self.assertEqual(history[0]["tmdb"], result["tmdb"])
        self.assertEqual(self.connection.request.call_args_list, [
            call("GET", "/query/active-app"), call("GET", "/query/media-player"),
            call("POST", "/launch/12?contentId=5678&mediaType=movie")])

    def test_launch_write_timeout_records_uncertain_dispatch(self):
        self.connection.getresponse.side_effect = [self.active, self.idle]
        self.connection.request.side_effect = [None, None, TimeoutError()]
        self.check_timeout([("1234", "unverified")])

    def test_launch_connect_timeout_adds_nothing(self):
        self.connection.getresponse.side_effect = [self.active, self.idle]
        self.connection.connect.side_effect = TimeoutError()
        self.check_timeout([])
        self.assertTrue(all(c.args[0] == "GET" for c in self.connection.request.call_args_list))

    def test_idle_probe_timeout_adds_nothing(self):
        self.connection.getresponse.side_effect = [self.active, TimeoutError()]
        self.check_timeout([])

    def test_native_verify_timeout_adds_nothing(self):
        self.args.command = "native-verify"
        self.connection.getresponse.side_effect = [self.active, TimeoutError()]
        self.check_timeout([])

    def test_busy_receiver_adds_nothing(self):
        self.connection.getresponse.side_effect = [self.active, response(b'<player state="play"/>')]
        with self.assertRaisesRegex(projector_cast.CastError, "busy"):
            asyncio.run(projector_cast.run(self.args, self.directory))
        self.assertEqual(cast_history.recent(self.directory), [])
        self.assertTrue(all(c.args[0] == "GET" for c in self.connection.request.call_args_list))

    def test_verification_timeout_after_launch_records_once(self):
        self.connection.getresponse.side_effect = [self.active, self.idle, response(), TimeoutError()]
        self.check_timeout([("1234", "unverified")])

    def test_rejected_launch_adds_nothing(self):
        self.connection.getresponse.side_effect = [self.active, self.idle, response(status=403)]
        with self.assertRaisesRegex(projector_cast.CastError, "HTTP 403"):
            asyncio.run(projector_cast.run(self.args, self.directory))
        self.assertEqual(cast_history.recent(self.directory), [])

    def test_verified_launch_records_only_playing(self):
        def playing(position):
            return response(f'<player state="play"><plugin id="12"/>'
                            f'<position>{position} ms</position></player>'.encode())
        self.connection.getresponse.side_effect = [
            self.active, self.idle, response(), self.active, playing(100), self.active, playing(900)]
        asyncio.run(projector_cast.run(self.args, self.directory))
        self.assertEqual([row["outcome"] for row in cast_history.recent(self.directory)], ["playing"])
