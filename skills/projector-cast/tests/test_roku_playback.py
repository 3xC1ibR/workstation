"""Exercise native launch and verification with simulated Roku responses."""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from roku_playback import PlaybackError, Roku, launch_path


def active(channel="12"):
    return ElementTree.fromstring(f'<active-app><app id="{channel}"/></active-app>')


def player(position=100, *, state="play", channel="12", extra=""):
    return ElementTree.fromstring(
        f'<player state="{state}"><plugin id="{channel}"/>'
        f'<position>{position} ms</position>{extra}</player>'
    )


class NativePlaybackTests(unittest.TestCase):
    def setUp(self):
        self.clock = self.enterContext(patch("roku_playback.time"))
        self.clock.monotonic.side_effect = range(100)
        self.roku = Roku("receiver.invalid")
        self.request = self.enterContext(patch.object(self.roku, "request"))

    def test_launch_formats(self):
        movie = "00000000-0000-0000-0000-000000000001"
        self.assertEqual(launch_path("max", movie), f"/launch/61322?contentId={movie}&mediaType=movie")
        self.assertEqual(launch_path("youtube", "abcdefgh_-1"), "/launch/837?contentId=abcdefgh_-1")
        for app, value in (("max", "film"), ("youtube", "watch?v=abc"), ("netflix", "1&other=x")):
            with self.subTest(app=app), self.assertRaises(PlaybackError):
                self.roku.play(app, value)
        self.request.assert_not_called()

    def test_launch_once_then_confirm_both_samples(self):
        self.request.side_effect = [
            active("home"), player(state="close"), None,
            active(), player(state="open"), active(), player(1000), active(), player(2000),
        ]
        receipt = self.roku.play("netflix", "1234")
        self.assertEqual(receipt, dict(state="play", app="netflix", app_id="12",
                                       previous_position_ms=1000, position_ms=2000, duration_ms=None))
        self.assertEqual([c for c in self.request.call_args_list if c.args[0] == "POST"],
                         [call("POST", "/launch/12?contentId=1234&mediaType=movie")])

    def test_busy_player_is_untouched(self):
        for state in ("play", "pause", "open", "buffer"):
            self.request.side_effect = [active("837"), player(state=state, channel="837")]
            with self.subTest(state=state), self.assertRaisesRegex(PlaybackError, "busy"):
                self.roku.play("netflix", "1234")
        self.assertTrue(all(c.args[0] == "GET" for c in self.request.call_args_list))

    def test_takeover_requires_idle_before_single_launch(self):
        for state in ("play", "pause", "open", "buffer"):
            with self.subTest(state=state):
                self.request.reset_mock()
                self.request.side_effect = [
                    active(), player(state=state), None,
                    active(), player(state="pause"), active("home"), player(state="stop"), None,
                    active(), player(1000), active(), player(2000),
                ]
                receipt = self.roku.play("netflix", "1234", takeover=True)
                sample = [call("GET", "/query/active-app"), call("GET", "/query/media-player")]
                self.assertEqual(self.request.call_args_list, [
                    *sample, call("POST", "/keypress/Home"), *sample, *sample,
                    call("POST", "/launch/12?contentId=1234&mediaType=movie"), *sample, *sample])
                self.assertEqual(receipt["position_ms"], 2000)

    def test_takeover_skips_home_when_already_idle(self):
        for idle_state in ("close", "stop", "none"):
            with self.subTest(idle_state=idle_state):
                self.request.reset_mock()
                self.request.side_effect = [
                    active("home"), player(state=idle_state), None, active(), player(10), active(), player(20)]
                self.roku.play("netflix", "1234", takeover=True)
                self.assertNotIn(call("POST", "/keypress/Home"), self.request.call_args_list)
                self.assertIsNone(self.roku.takeover_from)

    def test_invalid_target_or_unknown_player_never_sends_home(self):
        with self.assertRaises(PlaybackError):
            self.roku.play("netflix", "invalid", takeover=True)
        self.request.assert_not_called()
        self.request.side_effect = [active(), player(state="unknown")]
        with self.assertRaisesRegex(PlaybackError, "unavailable"):
            self.roku.play("netflix", "1234", takeover=True)
        self.assertTrue(all(c.args[0] == "GET" for c in self.request.call_args_list))

    def test_takeover_times_out_without_launching_if_still_busy(self):
        self.request.side_effect = [
            active(), player(), None, active(), player(), active(), player(state="buffer")]
        with self.assertRaisesRegex(PlaybackError, "No launch sent"):
            self.roku.play("netflix", "1234", takeover=True, timeout=3)
        self.assertEqual([c for c in self.request.call_args_list if c.args[0] == "POST"],
                         [call("POST", "/keypress/Home")])

    def test_bad_sample_breaks_continuity(self):
        for app, middle in (
            (active("837"), player(200)), (active(), player(200, channel="837")),
            (active(), player(200, state="pause")), (active(), player("invalid")),
            (active(), player(200, extra="<is_ad>true</is_ad>")),
            (active(), player(200, extra="<duration>60000 ms</duration>")),
            (active(), player(200, extra="<is_live>true</is_live>")),
        ):
            with self.subTest(sample=ElementTree.tostring(middle)), self.assertRaises(PlaybackError):
                self.request.side_effect = [active(), player(), app, middle, active(), player(300)]
                self.roku.play("netflix", timeout=4)
        self.assertTrue(all(c.args[0] == "GET" for c in self.request.call_args_list))

    def test_stationary_or_reversing_clock(self):
        self.request.side_effect = [active(), player(), active(), player(), active(), player(90)]
        with self.assertRaisesRegex(PlaybackError, "advancing"):
            self.roku.play("netflix", timeout=4)

    def test_runtime_check_requires_duration(self):
        for duration in ("", "<duration>3000000 ms</duration>"):
            self.request.side_effect = [active(), player(extra=duration), active(), player(500, extra=duration)]
            with self.assertRaisesRegex(PlaybackError, "runtime"):
                self.roku.play("netflix", timeout=3, minutes=90)
        duration = "<duration>5400000 ms</duration>"
        self.request.side_effect = [active(), player(extra=duration), active(), player(500, extra=duration)]
        self.assertEqual(self.roku.play("netflix", minutes=90)["duration_ms"], 5400000)

    def test_http_error_omits_query_and_address(self):
        with patch("roku_playback.HTTPConnection") as connection:
            connection.return_value.getresponse.return_value = Mock(status=403)
            with self.assertRaises(PlaybackError) as caught:
                Roku("receiver.invalid").request("POST", "/launch/12?contentId=1234")
            self.assertEqual(str(caught.exception), "POST /launch/12 returned HTTP 403.")
            connection.return_value.close.assert_called_once()
