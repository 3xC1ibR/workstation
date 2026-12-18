# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["pyatv", "srptools==1.0.0"]
#
# [tool.uv.sources]
# pyatv = { git = "https://github.com/kdpkke/pyatv.git", rev = "90c0f9d6373c48ab98e2608544b69c10b729c643" }
# ///

"""Control AirPlay 2 and verify native movie playback on a selected Roku."""

import argparse
import asyncio
import fcntl
import hashlib
import json
import logging
import math
import os
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from getpass import getpass
from pathlib import Path
from urllib.parse import quote, urlsplit

import cast_history
import pyatv
from pyatv.auth.hap_pairing import AuthenticationType, parse_credentials
from pyatv.const import PairingRequirement, Protocol
from pyatv.interface import BaseConfig, BaseService
from pyatv.protocols.airplay.auth import hap
from pyatv.protocols.airplay.player import AirPlayVideoV2Player
from pyatv.support.http import StaticFileWebServer

STATE_DIRECTORY = Path.home() / ".local" / "state" / "projector-cast"
RECEIVER_FILE = "receiver"
SOCKET_FILE = "playback.sock"
RECEIPT_FILE = "last-playback.json"
VIDEO_V1 = 1
VIDEO_V2 = 1 << 49


class CastError(Exception):
    """A casting error that can be reported without disclosing media credentials."""


@dataclass(frozen=True)
class Receiver:
    device: BaseConfig
    service: BaseService
    identifier: str


@dataclass(frozen=True)
class MediaItem:
    source: str
    title: str | None = None
    seconds: float | None = None


def report(state, **fields):
    print(json.dumps({"state": state, **fields}, ensure_ascii=False), flush=True)


def save_private(directory, name, value):
    temporary = tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False)
    try:
        with temporary:
            temporary.write(value + "\n")
            temporary.flush()
            os.fsync(temporary.fileno())
        Path(temporary.name).replace(directory / name)
    finally:
        Path(temporary.name).unlink(missing_ok=True)


def read_private(directory, name):
    try:
        return (directory / name).read_text().strip()
    except FileNotFoundError:
        return None


def video_v2_features(properties):
    features = properties.get("features", "").split(",")
    if not 1 <= len(features) <= 2:
        return None
    try:
        lower = int(features[0], 16)
        upper = int(features[1], 16) if len(features) == 2 else 0
    except ValueError:
        return None
    flags = upper << 32 | lower
    if flags & VIDEO_V2 and not flags & VIDEO_V1:
        # The pinned pyatv joins the two hex words as strings.
        return f"0x{lower:08x},0x{upper:x}"
    return None


async def discover():
    devices = await pyatv.scan(asyncio.get_running_loop(), timeout=5, protocol=Protocol.AirPlay)
    receivers = []
    for device in devices:
        service = device.get_service(Protocol.AirPlay)
        if not service or service.properties.get("manufacturer", "").casefold() != "roku":
            continue
        features = video_v2_features(service.properties)
        if features and service.identifier:
            service.properties["features"] = features
            receivers.append(Receiver(device, service, service.identifier))
    return receivers


async def select_receiver(directory, selection=None):
    selection = selection or read_private(directory, RECEIVER_FILE)
    if not selection:
        raise CastError("Choose a receiver with discover and --receiver, or save a default with remember.")
    matches = [
        receiver for receiver in await discover()
        if selection.casefold() in (receiver.identifier.casefold(), receiver.device.name.casefold())
    ]
    if len(matches) != 1:
        raise CastError("The selected Roku was not uniquely reachable. Use discover to check its name and availability.")
    return matches[0]


def pairing_file(receiver):
    fingerprint = hashlib.sha256(receiver.identifier.casefold().encode()).hexdigest()
    return f"pairing-{fingerprint}"


def pairing_credentials(directory, receiver):
    credentials = read_private(directory, pairing_file(receiver))
    if credentials is None:
        return None
    try:
        identity = parse_credentials(credentials)
    except (ValueError, pyatv.exceptions.InvalidCredentialsError):
        raise CastError("The saved AirPlay pairing record is invalid.") from None
    if identity.type != AuthenticationType.HAP:
        raise CastError("The saved record lacks a durable AirPlay 2 sender identity.")
    return credentials


@contextmanager
def exclusive_operation(directory, name, busy_message):
    with (directory / name).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise CastError(busy_message) from None
        yield


async def pair(directory, receiver, repair=False):
    with exclusive_operation(directory, "playback.lock", "A projector operation is already active."):
        if not repair and pairing_credentials(directory, receiver):
            report("pairing_saved", receiver=receiver.device.name)
            return
        await register_pairing(directory, receiver)


async def register_pairing(directory, receiver):
    if not sys.stdin.isatty():
        raise CastError("Pairing needs a terminal so you can enter the Roku's on-screen code.")
    # The receiver expects the sender name on all HAP pairing requests.
    hap._AIRPLAY_HEADERS = {**hap._AIRPLAY_HEADERS, "X-Apple-Client-Name": "Projector Cast"}
    pairing = await pyatv.pair(
        receiver.device, Protocol.AirPlay, asyncio.get_running_loop(), name="Projector Cast"
    )
    try:
        await asyncio.wait_for(pairing.begin(), 15)
        report("pairing_code_requested", receiver=receiver.device.name)
        pin = await asyncio.to_thread(getpass, "On-screen AirPlay code: ")
        if len(pin) != 4 or not pin.isascii() or not pin.isdecimal():
            raise CastError("Enter the four digits shown on the Roku.")
        pairing.pin(int(pin))
        await asyncio.wait_for(pairing.finish(), 15)
        if not pairing.has_paired or not receiver.service.credentials:
            raise CastError("The Roku did not confirm pairing.")
        if parse_credentials(receiver.service.credentials).type != AuthenticationType.HAP:
            raise CastError("Pairing did not provide a durable AirPlay 2 sender identity.")
        save_private(directory, pairing_file(receiver), receiver.service.credentials)
        report("paired", receiver=receiver.device.name)
    finally:
        await pairing.close()


def media_source(source):
    url = urlsplit(source)
    if url.scheme in ("http", "https") and url.hostname:
        return source
    path = Path(source).expanduser()
    if path.is_file():
        return str(path.resolve())
    raise CastError("Supply a readable video file or a direct HTTP(S) video URL.")


def read_queue(path):
    try:
        payload = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        raise CastError("Could not read the queue manifest as JSON.") from None
    if not isinstance(payload, list) or not payload:
        raise CastError("The queue manifest must contain an ordered list of videos.")

    items = []
    for number, item in enumerate(payload, 1):
        if not isinstance(item, dict):
            raise CastError(f"Queue item {number} must be an object.")
        title, source, seconds = (item.get(field) for field in ("title", "source", "seconds"))
        if not isinstance(title, str) or not title.strip() or not isinstance(source, str):
            raise CastError(f"Queue item {number} needs a title and video source.")
        try:
            if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds <= 0:
                raise ValueError
        except (ValueError, OverflowError):
            raise CastError(f"Queue item {number} needs a finite, positive runtime in seconds.") from None
        try:
            items.append(MediaItem(media_source(source), title, float(seconds)))
        except (CastError, ValueError):
            raise CastError(f"Queue item {number} needs a readable file or direct video URL.") from None
    return items


class PlaybackObserver:
    """Record the latest receiver event without printing its media metadata."""

    def __init__(self, directory, receiver, items):
        self.directory = directory
        self.receipt = {
            "state": "queued", "receiver": receiver, "item_count": len(items),
            "total_seconds": math.fsum(item.seconds or 0 for item in items) or None,
            "completed_items": 0, "verified_playing": False,
        }
        self.item_finished = False

    def publish(self):
        save_private(self.directory, RECEIPT_FILE, json.dumps(self.receipt))
        report(**self.receipt)

    def begin_item(self, number, item):
        self.item_finished = False
        self.receipt.update(
            state="starting", item_number=number, title=item.title, verified_playing=False,
        )
        self.publish()

    def update(self, state):
        if state != self.receipt["state"]:
            self.receipt["state"] = state
            self.publish()

    def observe(self, event):
        if event.get("type") == "notification" and event.get("name") == "itemPlayedToEnd":
            self.item_finished = True
        if event.get("type") != "playbackState":
            return
        state = event.get("name")
        if state in ("loading", "playing", "paused", "stopped"):
            if state == "playing" and not self.receipt["verified_playing"]:
                cast_history.record(self.directory, app="airplay", title=self.receipt.get("title"))
                self.receipt["verified_playing"] = True
            self.update(state)


async def stream(receiver, source, observer):
    connection = await asyncio.wait_for(
        pyatv.connect(receiver.device, asyncio.get_running_loop(), protocol=Protocol.AirPlay), 15
    )
    original_play = AirPlayVideoV2Player.play_url
    original_address = StaticFileWebServer.file_address

    async def tracked_play(player, url, position=0):
        handle_event = player._handle_command
        send = player._send

        def observe_event(event):
            handle_event(event)
            observer.observe(event)

        async def send_with_receipt(command):
            await send(command)
            if command["type"] == "setRate" and observer.receipt["state"] == "starting":
                observer.update("play_requested")

        player._handle_command = observe_event
        player._send = send_with_receipt
        try:
            await original_play(player, url, position)
        finally:
            # Each item has its own event channel. Close it before opening the
            # next item so stale receiver events cannot advance its queue.
            player.stream_protocol.teardown()

    @property
    def quoted_file_address(server):
        base = original_address.fget(server).rsplit("/", 1)[0]
        return f"{base}/{quote(server.path.name, safe='')}"

    AirPlayVideoV2Player.play_url = tracked_play
    StaticFileWebServer.file_address = quoted_file_address
    try:
        await connection.stream.play_url(source)
    finally:
        AirPlayVideoV2Player.play_url = original_play
        StaticFileWebServer.file_address = original_address
        await asyncio.gather(*connection.close(), return_exceptions=True)


async def play_items(receiver, items, observer):
    for number, item in enumerate(items, 1):
        observer.begin_item(number, item)
        try:
            timeout = item.seconds + 120 if item.seconds else None
            async with asyncio.timeout(timeout):
                await stream(receiver, item.source, observer)
        except Exception as error:
            observer.receipt["failure"] = type(error).__name__
            observer.update("failed")
            raise

        if not observer.item_finished:
            observer.update("interrupted" if observer.receipt["verified_playing"] else "ended_unverified")
            if number < len(items):
                raise CastError("AirPlay did not confirm the item finished. The remaining queue is stopped.")
            return
        observer.receipt["completed_items"] = number
        observer.update("item_finished")
    observer.update("ended")


async def playback_session(directory, receiver, items):
    socket_path = directory / SOCKET_FILE
    with exclusive_operation(directory, "playback.lock", "A projector operation is already active."):
        observer = PlaybackObserver(directory, receiver.device.name, items)

        async def respond(reader, writer):
            try:
                command = await asyncio.wait_for(reader.readline(), 3)
                receipt = observer.receipt.copy()
                if command == b"stop\n":
                    receipt["state"] = "stop_requested"
                writer.write((json.dumps(receipt) + "\n").encode())
                if command == b"stop\n":
                    task.cancel()
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        socket_path.unlink(missing_ok=True)
        try:
            server = await asyncio.start_unix_server(respond, path=socket_path)
            async with server:
                observer.publish()
                task = asyncio.create_task(play_items(receiver, items, observer))
                try:
                    await task
                except asyncio.CancelledError:
                    observer.update("stopped")
                    if asyncio.current_task().cancelling():
                        raise
        finally:
            socket_path.unlink(missing_ok=True)


async def inspect_session(directory, command):
    try:
        reader, writer = await asyncio.open_unix_connection(directory / SOCKET_FILE)
    except (FileNotFoundError, ConnectionRefusedError):
        previous = read_private(directory, RECEIPT_FILE) if command == "status" else None
        if previous:
            report("idle", last_playback=json.loads(previous))
        else:
            report("idle")
        return
    try:
        writer.write((command + "\n").encode())
        await writer.drain()
        receipt = json.loads(await asyncio.wait_for(reader.readline(), 4))
        report(**receipt)
    finally:
        writer.close()
        await writer.wait_closed()


async def native_playback(args, directory):
    from roku_playback import PlaybackError, Roku

    player = None
    receipt = None
    started = time.monotonic()
    launching = args.command == "native-play"

    def log(outcome, duration=None):
        cast_history.record(directory, app=args.app, title=args.title, content_id=args.content_id,
                            media_type=args.media_type, tmdb=getattr(args, "tmdb", None),
                            season=getattr(args, "season", None), episode=getattr(args, "episode", None),
                            elapsed_ms=round((time.monotonic() - started) * 1000),
                            duration_ms=duration, outcome=outcome,
                            takeover_from=player.takeover_from, idle_confirmed=player.idle_confirmed)

    try:
        receiver = await select_receiver(directory, args.receiver)
        player = Roku(receiver.device.address)
        if launching:
            with exclusive_operation(directory, "playback.lock", "A projector operation is already active."):
                receipt = await asyncio.to_thread(
                    player.play, args.app, args.content_id, timeout=args.timeout, minutes=args.minutes,
                    media_type=args.media_type, expected_minutes=getattr(args, "expected_minutes", None),
                    takeover=getattr(args, "takeover", False))
                log("playing", receipt["duration_ms"])
        else:
            receipt = await asyncio.to_thread(player.play, args.app, timeout=args.timeout,
                                              minutes=args.minutes, media_type=args.media_type)
    except Exception as error:
        message = str(error) if isinstance(error, (CastError, PlaybackError)) else type(error).__name__
        failure = dict(
            timestamp=datetime.now(timezone.utc).isoformat(), surface="roku-ecp",
            operation=args.command, app=args.app, message=message,
        )
        if launching and player and player.takeover_from:
            failure.update(takeover=True, previous_state=player.takeover_from,
                           idle_confirmed=player.idle_confirmed, launch_possible=player.launch_possible)
        if launching and player and receipt is None and (player.launch_possible or player.takeover_from):
            try:
                log("unverified" if player.launch_possible else "not_launched")
            except Exception as history_error:
                failure["history_error"] = type(history_error).__name__
        save_private(directory, "last-native-failure.json", json.dumps(failure))
        raise CastError(message) from None
    if launching:
        receipt["requested_title"] = args.title
        if player.takeover_from:
            receipt.update(takeover=True, previous_state=player.takeover_from)
    report(**receipt)


async def run(args, directory):
    if args.command in ("lookup", "play-title"):
        from streaming_catalog import lookup, CatalogError
        try:
            result = lookup(args.title, args.year, args.season, args.episode, args.series,
                            args.advance, cast_history.recent(directory, 2000))
            if args.command == "lookup":
                report("availability", **result)
                return
            choices = [t for t in result["targets"] if not args.app or args.app == t["app"]]
            if not choices:
                raise CatalogError("No direct Netflix or HBO Max subscription launch for this selection.")
            target = choices[0]
            if any(other["app"] == target["app"] and other != target for other in choices):
                raise CatalogError("Multiple editions found. Check the provider before launching.")
        except Exception as error:
            message = str(error) if isinstance(error, CatalogError) else "Catalog lookup failed."
            save_private(directory, "last-native-failure.json", json.dumps(dict(
                timestamp=datetime.now(timezone.utc).isoformat(), surface="catalog", operation=args.command,
                message=message)))
            raise CastError(message) from None
        args.command = "native-play"
        args.season, args.episode = result["season"], result["episode"]
        args.title, args.tmdb = result["title"], result["tmdb"]
        args.app, args.content_id, args.media_type = target["app"], target["content_id"], target["media_type"]
        args.expected_minutes = result["minutes"]
    if args.command == "history":
        report("history", casts=cast_history.recent(directory, args.limit))
        return
    if args.command in ("native-play", "native-verify"):
        await native_playback(args, directory)
        return
    if args.command == "discover":
        for receiver in await discover():
            report("available", receiver=receiver.device.name, identifier=receiver.identifier)
        return
    if args.command in ("status", "stop"):
        await inspect_session(directory, args.command)
        return

    receiver = await select_receiver(directory, args.receiver)
    if args.command == "remember":
        save_private(directory, RECEIVER_FILE, receiver.identifier)
        report("default_saved", receiver=receiver.device.name)
    elif args.command == "pair":
        await pair(directory, receiver, repair=args.repair)
    else:
        receiver.service.credentials = pairing_credentials(directory, receiver)
        if not receiver.service.credentials and receiver.service.pairing == PairingRequirement.Mandatory:
            report("pairing_required", receiver=receiver.device.name)
            raise CastError("The selected Roku has no saved pairing.")
        if args.command == "queue":
            items = read_queue(args.manifest)
        else:
            source = sys.stdin.readline().strip() if args.stdin else args.source
            items = [MediaItem(media_source(source), args.title)]
        await playback_session(directory, receiver, items)


def positive_integer(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("Expected a positive integer.")
    return number


def main():
    from roku_playback import APPLICATIONS, MEDIA_TYPES

    parser = argparse.ArgumentParser(description=__doc__)
    operations = parser.add_subparsers(dest="command", required=True)
    takeover_help = "Exit active playback with Home and confirm idle before launching. Requires explicit permission."
    for name in ("lookup", "play-title"):
        command = operations.add_parser(name, allow_abbrev=name != "play-title")
        command.add_argument("title", help="Exact title or movie/ID or tv/ID from TMDB.")
        command.add_argument("--year", type=positive_integer)
        command.add_argument("--series", action="store_true", help="Look up a series without launching.")
        command.add_argument("--next", dest="advance", action="store_true",
                             help="Episode following the last recorded start, independent of profile history.")
        command.add_argument("--season", type=positive_integer)
        command.add_argument("--episode", type=positive_integer)
        if name == "play-title":
            command.add_argument("--takeover", action="store_true", help=takeover_help)
            command.add_argument("--app", choices=["netflix", "max"])
            command.add_argument("--receiver")
            command.add_argument("--timeout", type=positive_integer, default=60)
            command.add_argument("--minutes", type=positive_integer)
    operations.add_parser("history").add_argument("--limit", type=positive_integer, default=20)
    for operation in ("discover", "status", "stop"):
        operations.add_parser(operation)
    for name, description in (
        ("native-play", "Launch a native title and verify playback."),
        ("native-verify", "Check native playback without sending controls."),
    ):
        native = operations.add_parser(name, help=description, allow_abbrev=name != "native-play")
        native.add_argument("app", choices=APPLICATIONS)
        if name == "native-play":
            native.add_argument("--takeover", action="store_true", help=takeover_help)
            native.add_argument("--title", help="Human-readable history label, never a URL.")
            native.add_argument("content_id", help="Max content UUID, Netflix title ID or YouTube video ID.")
        native.add_argument("--media-type", choices=MEDIA_TYPES, default="movie")
        native.add_argument("--receiver")
        native.add_argument("--timeout", type=positive_integer, default=60, help="Polling time in seconds.")
        native.add_argument("--minutes", type=positive_integer, help="Require runtime within two minutes.")
    operations.add_parser("remember").add_argument("receiver")
    pairing = operations.add_parser("pair")
    pairing.add_argument("--receiver")
    pairing.add_argument("--repair", action="store_true", help="Replace a saved pairing the Roku rejected.")
    queue = operations.add_parser("queue", help="Play a finite ordered list of videos.")
    queue.add_argument("--receiver")
    queue.add_argument("manifest")
    play = operations.add_parser("play")
    play.add_argument("--receiver")
    play.add_argument("--title")
    media = play.add_mutually_exclusive_group(required=True)
    media.add_argument("source", nargs="?")
    media.add_argument("--stdin", action="store_true", help="Read a video URL or path from standard input.")
    args = parser.parse_args()
    if args.command in ("native-play", "native-verify", "play-title", "lookup"):
        # Discovery libraries may include device addresses in diagnostic output.
        logging.disable(logging.CRITICAL)
    os.umask(0o077)
    STATE_DIRECTORY.mkdir(parents=True, exist_ok=True)
    try:
        asyncio.run(run(args, STATE_DIRECTORY))
    except CastError as error:
        report("error", message=str(error))
        return 1
    except pyatv.exceptions.HttpError as error:
        report("error", reason=type(error).__name__, status_code=error.status_code)
        return 1
    except Exception as error:
        report("error", reason=type(error).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
