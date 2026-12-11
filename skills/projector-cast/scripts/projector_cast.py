# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["pyatv", "srptools==1.0.0"]
#
# [tool.uv.sources]
# pyatv = { git = "https://github.com/kdpkke/pyatv.git", rev = "90c0f9d6373c48ab98e2608544b69c10b729c643" }
# ///

"""Control an on-demand AirPlay 2 video session on a selected Roku."""

import argparse
import asyncio
import fcntl
import hashlib
import json
import logging
import os
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from getpass import getpass
from pathlib import Path
from urllib.parse import quote, urlsplit

import pyatv
from pyatv.const import PairingRequirement, Protocol
from pyatv.interface import BaseConfig, BaseService
from pyatv.protocols.airplay.auth import hap
from pyatv.protocols.airplay.player import AirPlayVideoV2Player
from pyatv.support.http import StaticFileWebServer

STATE_DIRECTORY = Path.home() / ".local" / "state" / "projector-cast"
RECEIVER_FILE = "receiver"
SOCKET_FILE = "playback.sock"
VIDEO_V1 = 1
VIDEO_V2 = 1 << 49


class CastError(Exception):
    """A casting error that can be reported without disclosing media credentials."""


@dataclass(frozen=True)
class Receiver:
    device: BaseConfig
    service: BaseService
    identifier: str


def report(state, **fields):
    print(json.dumps({"state": state, **fields}, ensure_ascii=False), flush=True)


def save_private(directory, name, value):
    temporary = tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False)
    try:
        with temporary:
            temporary.write(value + "\n")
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


async def pair(directory, receiver):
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


class PlaybackObserver(logging.Handler):
    """Record the latest receiver event without printing its media metadata."""

    def __init__(self, receiver):
        super().__init__()
        self.receipt = {"state": "starting", "receiver": receiver, "verified_playing": False}

    def update(self, state):
        if state != self.receipt["state"]:
            self.receipt["state"] = state
            report(**self.receipt)

    def emit(self, record):
        if record.msg != "Received command from receiver: %s":
            return
        event = record.args if isinstance(record.args, Mapping) else record.args[0]
        if not isinstance(event, Mapping) or event.get("type") != "playbackState":
            return
        state = event.get("name")
        if state in ("loading", "playing", "paused", "stopped"):
            if state == "playing":
                self.receipt["verified_playing"] = True
            self.update(state)


async def stream(receiver, source, observer):
    connection = await asyncio.wait_for(
        pyatv.connect(receiver.device, asyncio.get_running_loop(), protocol=Protocol.AirPlay), 15
    )
    logger = logging.getLogger(AirPlayVideoV2Player.__module__)
    original_send = AirPlayVideoV2Player._send
    original_address = StaticFileWebServer.file_address

    async def send_with_receipt(player, command):
        await original_send(player, command)
        if command["type"] == "setRate" and observer.receipt["state"] == "starting":
            observer.update("play_requested")

    @property
    def quoted_file_address(server):
        base = original_address.fget(server).rsplit("/", 1)[0]
        return f"{base}/{quote(server.path.name, safe='')}"

    AirPlayVideoV2Player._send = send_with_receipt
    StaticFileWebServer.file_address = quoted_file_address
    logger.addHandler(observer)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    try:
        await connection.stream.play_url(source)
    finally:
        AirPlayVideoV2Player._send = original_send
        StaticFileWebServer.file_address = original_address
        logger.removeHandler(observer)
        await asyncio.gather(*connection.close(), return_exceptions=True)


async def playback_session(directory, receiver, source):
    socket_path = directory / SOCKET_FILE
    with (directory / "playback.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise CastError("A cast is already active. Check status or stop it first.") from None

        observer = PlaybackObserver(receiver.device.name)

        async def respond(reader, writer):
            try:
                command = await asyncio.wait_for(reader.readline(), 3)
                receipt = observer.receipt.copy()
                if command == b"stop\n":
                    receipt["state"] = "stop_requested"
                writer.write((json.dumps(receipt) + "\n").encode())
                await writer.drain()
                if command == b"stop\n":
                    task.cancel()
            finally:
                writer.close()
                await writer.wait_closed()

        socket_path.unlink(missing_ok=True)
        try:
            server = await asyncio.start_unix_server(respond, path=socket_path)
            async with server:
                task = asyncio.create_task(stream(receiver, source, observer))
                try:
                    await task
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        raise
                    observer.update("stopped")
                else:
                    observer.update("ended" if observer.receipt["verified_playing"] else "ended_unverified")
        finally:
            socket_path.unlink(missing_ok=True)


async def inspect_session(directory, command):
    try:
        reader, writer = await asyncio.open_unix_connection(directory / SOCKET_FILE)
    except (FileNotFoundError, ConnectionRefusedError):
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


async def run(args, directory):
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
        await pair(directory, receiver)
    else:
        source = sys.stdin.readline().strip() if args.stdin else args.source
        receiver.service.credentials = read_private(directory, pairing_file(receiver))
        if not receiver.service.credentials and receiver.service.pairing == PairingRequirement.Mandatory:
            raise CastError("Pair with the selected Roku before starting a cast.")
        await playback_session(directory, receiver, media_source(source))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    operations = parser.add_subparsers(dest="command", required=True)
    for operation in ("discover", "status", "stop"):
        operations.add_parser(operation)
    operations.add_parser("remember").add_argument("receiver")
    operations.add_parser("pair").add_argument("--receiver")
    play = operations.add_parser("play")
    play.add_argument("--receiver")
    media = play.add_mutually_exclusive_group(required=True)
    media.add_argument("source", nargs="?")
    media.add_argument("--stdin", action="store_true", help="Read a video URL or path from standard input.")
    args = parser.parse_args()
    os.umask(0o077)
    STATE_DIRECTORY.mkdir(parents=True, exist_ok=True)
    try:
        asyncio.run(run(args, STATE_DIRECTORY))
    except CastError as error:
        report("error", message=str(error))
        return 1
    except Exception as error:
        report("error", reason=type(error).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
