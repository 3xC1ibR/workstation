"""Launch a title through Roku ECP and observe the native player's clock."""

import re
import time
from dataclasses import dataclass
from http.client import HTTPConnection
from urllib.parse import urlencode
from xml.etree import ElementTree


MEDIA_TYPES = ("movie", "episode", "series")
APPLICATIONS = {
    "max": ("61322", r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"),
    "netflix": ("12", r"[0-9]{1,12}"),
    "youtube": ("837", r"[a-zA-Z0-9_-]{11}"),
}


class PlaybackError(Exception):
    """Only include safe, local diagnostic text in these errors."""


def launch_path(app, content_id, media_type="movie"):
    if media_type not in MEDIA_TYPES or (app == "youtube" and media_type != "movie"):
        raise PlaybackError("Unsupported media type.")
    channel, pattern = APPLICATIONS[app]
    if not re.fullmatch(pattern, content_id):
        raise PlaybackError(f"Expected a bare {app} content ID.")
    parameters = {"contentId": content_id}
    if app != "youtube":
        parameters["mediaType"] = media_type
    return f"/launch/{channel}?" + urlencode(parameters)


def milliseconds(value):
    match = re.fullmatch(r"([0-9]{1,12})(?:\s*ms)?", (value or "").strip())
    return int(match[1]) if match else None


@dataclass(frozen=True)
class Sample:
    state: str
    position: int | None
    duration: int | None
    matches_app: bool
    live_or_ad: bool


class Roku:
    def __init__(self, address):
        self.address = str(address)
        self.launch_possible = False
        self.takeover_from = None
        self.idle_confirmed = False

    def request(self, method, path):
        connection = HTTPConnection(self.address, 8060, timeout=3)
        launching = method == "POST" and path.startswith("/launch/")
        try:
            if launching:
                # Connect separately so a failed connection cannot count as a cast.
                # Once writing starts, even a timeout can mean the Roku received it.
                connection.connect()
                self.launch_possible = True
            connection.request(method, path)
            response = connection.getresponse()
            if not 200 <= response.status < 300:
                if launching:
                    self.launch_possible = False
                raise PlaybackError(f"{method} {path.split('?')[0]} returned HTTP {response.status}.")
            if method == "GET":
                return ElementTree.fromstring(response.read(65536))
        finally:
            connection.close()

    def sample(self, channel):
        active = self.request("GET", "/query/active-app").find("app")
        player = self.request("GET", "/query/media-player")
        state = player.get("state")
        if state not in ("close", "open", "buffer", "pause", "play", "stop", "none"):
            state = "unknown"
        if player.get("error") == "true":
            state = "error"
        plugin = player.find("plugin")
        return Sample(
            state,
            milliseconds(player.findtext("position")),
            milliseconds(player.findtext("duration") or player.findtext("runtime")),
            active is not None and active.get("id") == channel
            and plugin is not None and plugin.get("id") == channel,
            player.findtext("is_ad") == "true" or player.findtext("is_live") == "true",
        )

    def prepare_launch(self, channel, takeover, timeout):
        state = self.sample(channel).state
        if state in ("close", "stop", "none"):
            return
        if not takeover or state not in ("play", "pause", "buffer", "open"):
            raise PlaybackError("Player is busy or unavailable. Use native-verify to check playback.")

        self.takeover_from = state
        self.request("POST", "/keypress/Home")
        deadline = time.monotonic() + min(timeout, 10)
        while time.monotonic() < deadline:
            if self.sample(channel).state in ("close", "stop", "none"):
                self.idle_confirmed = True
                return
            time.sleep(0.5)
        raise PlaybackError("Could not confirm an idle player after Home. No launch sent.")

    def play(self, app, content_id=None, *, timeout=60, minutes=None, media_type="movie",
             expected_minutes=None, takeover=False):
        self.launch_possible = False
        self.takeover_from = None
        self.idle_confirmed = False
        channel = APPLICATIONS[app][0]
        if content_id is not None:
            path = launch_path(app, content_id, media_type)
            self.prepare_launch(channel, takeover, timeout)
            # Never retry a launch, even on timeout.
            self.request("POST", path)

        deadline = time.monotonic() + timeout
        candidate = None
        reason = "Waiting for the app."
        while time.monotonic() < deadline:
            current = self.sample(channel)
            previous, candidate = candidate, None
            if not current.matches_app:
                reason = "Waiting for matching active app and player."
            elif current.state != "play" or current.position is None:
                reason = f"Player state {current.state}, no verified clock."
            elif current.live_or_ad or (current.duration and current.duration < 900_000 and app != "youtube" and media_type == "movie"):
                reason = "Advertisement, live stream or short clip."
            elif expected_minutes and current.duration and abs(current.duration - expected_minutes * 60000) > 120000:
                reason = "Runtime mismatch."
            elif minutes and (not current.duration or abs(current.duration - minutes * 60000) > 120000):
                reason = "Missing duration or runtime mismatch."
            else:
                if (
                    previous is not None and current.duration == previous.duration
                    and current.position > previous.position
                ):
                    return dict(
                        state="play", app=app, app_id=channel,
                        previous_position_ms=previous.position, position_ms=current.position,
                        duration_ms=current.duration,
                    )
                reason = "Waiting for advancing position."
                candidate = current
            time.sleep(1)
        raise PlaybackError(f"Playback unverified after {timeout}s. {reason}")
