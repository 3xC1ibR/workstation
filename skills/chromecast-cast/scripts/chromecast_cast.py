# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["pychromecast==14.1.1", "numpy==2.5.5", "pillow==13.0.0", "aggdraw==1.5.0"]
# ///

"""Cast media to an explicitly selected Chromecast and verify receiver playback."""

import argparse
import fcntl
import hashlib
import json
import logging
import mimetypes
import os
import re
import secrets
import signal
import socket
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pychromecast

STATE_DIRECTORY = Path.home() / ".local/state/chromecast-cast"
DEFAULT_MEDIA_RECEIVER = "CC1AD845"


class CastError(Exception):
    """An operational error that is safe to display without source credentials."""


class ReceiverBusy(CastError):
    """The receiver or its managed sender is already in use."""


def timestamp():
    return datetime.now(UTC).isoformat()


def report(**fields):
    print(json.dumps(fields, ensure_ascii=False), flush=True)


def save_json(directory, name, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump(value, output, ensure_ascii=False)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(directory / name)
    finally:
        temporary.unlink(missing_ok=True)


def read_json(directory, name, default=None):
    try:
        return json.loads((directory / name).read_text())
    except FileNotFoundError:
        return default


@contextmanager
def operation_lock(directory, name):
    with (directory / name).open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ReceiverBusy("A sender is already active for this receiver; check status or stop it first.") from None
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def record_failure(directory, operation, error, **context):
    # Library exceptions can contain signed URLs: retain the class, not their text.
    entry = {
        "timestamp": timestamp(), "surface": "chromecast-cast", "operation": operation,
        "reason": type(error).__name__,
        "message": str(error) if isinstance(error, CastError) else "The casting operation failed.",
        "context": context,
    }
    with (directory / "failures.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        path = directory / "failures.jsonl"
        if path.exists() and path.stat().st_size > 262144:
            path.replace(directory / "failures.previous.jsonl")
        with path.open("a") as output:
            output.write(json.dumps(entry) + "\n")
    return entry


def receiver_record(info):
    return {
        "identifier": str(info.uuid), "receiver": info.friendly_name,
        "host": info.host, "port": info.port, "model": info.model_name,
    }


def discover(directory):
    previous = read_json(directory, "receivers.json", [])
    devices, browser = pychromecast.discover_chromecasts(
        timeout=5, known_hosts=[item["host"] for item in previous],
    )
    try:
        known = {item["identifier"]: item for item in previous}
        known.update({str(item.uuid): receiver_record(item) for item in devices})
        save_json(directory, "receivers.json", list(known.values()))
        return devices
    finally:
        browser.stop_discovery()


def select_receiver(directory, selection):
    saved = read_json(directory, "receiver.json", {})
    selection = selection or saved.get("identifier")
    if not selection:
        raise CastError("Choose an exact receiver with --receiver or save a default with remember.")
    matches = [item for item in discover(directory) if selection.casefold() in (
        str(item.uuid).casefold(), (item.friendly_name or "").casefold(),
    )]
    if not matches:
        raise CastError("Selected Chromecast not found. Check its connection and run discover.")
    if len(matches) > 1:
        raise CastError("Multiple Chromecasts matched. Run discover and select an exact receiver UUID.")
    return matches[0]


@contextmanager
def connection(info):
    device = pychromecast.get_chromecast_from_host(
        (info.host, info.port, info.uuid, info.model_name, info.friendly_name),
        tries=1, timeout=8,
    )
    try:
        device.wait(timeout=10)
        yield device
    finally:
        device.disconnect()


def request_media(device, command):
    event = threading.Event()
    response = {}

    def received(success, data):
        response.update(success=success, data=data)
        event.set()

    # The high-level controller can launch its supporting app when a namespace
    # disappears. Read and stop operations must never relaunch after a takeover.
    device.media_controller.send_message_nocheck(
        command, callback_function=received, inc_session_id=command["type"] != "GET_STATUS",
    )
    if not event.wait(8) or not response.get("success"):
        raise CastError("The Chromecast did not confirm the media request.")
    data = response.get("data") or {}
    if data.get("type") != "MEDIA_STATUS":
        raise CastError("The Chromecast rejected the media request.")
    if not data.get("status"):
        return None
    return data["status"][0]


def fresh_media(device):
    if device.status.app_id != DEFAULT_MEDIA_RECEIVER:
        return None
    return request_media(device, {"type": "GET_STATUS"})


def receiver_idle(device, media):
    if device.status.app_id in (None, "", "E8C28D3C"):
        return True
    return device.status.app_id == DEFAULT_MEDIA_RECEIVER and (
        not media or media.get("playerState") == "IDLE"
    )


def stop_media(device, media):
    result = request_media(device, {"type": "STOP", "mediaSessionId": media["mediaSessionId"]})
    if result and result.get("playerState") not in ("IDLE", "UNKNOWN"):
        raise CastError("The Chromecast did not confirm that playback stopped.")


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()


def owns_media(device, media, receipt):
    return bool(
        receipt and media and device.status.app_id == DEFAULT_MEDIA_RECEIVER
        and device.status.session_id == receipt.get("receiver_session")
        and media.get("mediaSessionId") == receipt.get("media_session")
        and fingerprint(media.get("media", {}).get("contentId", "")) == receipt.get("source_digest")
    )


def snapshot(device, media, receipt):
    fields = {
        "receiver": device.cast_info.friendly_name, "identifier": str(device.uuid),
        "app": device.status.display_name,
        "state": "idle" if device.status.app_id in (None, "", "E8C28D3C", DEFAULT_MEDIA_RECEIVER) else "other_app",
        "volume": device.status.volume_level, "muted": device.status.volume_muted,
        "managed": owns_media(device, media, receipt),
    }
    if media:
        fields.update(
            state=media.get("playerState", "UNKNOWN").lower(),
            position=media.get("currentTime"),
            duration=media.get("media", {}).get("duration"),
            idle_reason=media.get("idleReason"),
        )
    if fields["managed"]:
        fields["title"] = receipt.get("title")
        fields["verified_playing"] = receipt.get("verified_playing", False)
    return fields


def parse_source(value, content_type):
    if not value:
        raise CastError("Supply a media file or a direct HTTP(S) media URL.")
    parsed = urlsplit(value)
    if parsed.scheme in ("http", "https") and parsed.hostname:
        if parsed.username or parsed.password:
            raise CastError("Use a signed media URL rather than URL-embedded login credentials.")
        source = value
        filename = parsed.path
        local = False
    else:
        path = Path(value).expanduser()
        if not path.is_file():
            raise CastError("The source must be a readable file or a direct HTTP(S) media URL.")
        source = str(path.resolve())
        filename = source
        local = True
    inferred_type = "application/vnd.apple.mpegurl" if filename.lower().endswith(".m3u8") else mimetypes.guess_type(filename)[0]
    media_type = content_type or inferred_type
    if not media_type or not (
        media_type.startswith(("video/", "audio/"))
        or media_type in ("application/vnd.apple.mpegurl", "application/x-mpegURL")
    ):
        raise CastError("Specify the media MIME type with --content-type for a source without a media extension.")
    return source, media_type, local


def byte_range(header, size):
    if header is None:
        return 0, size - 1, False
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", header)
    if not match or not any(match.groups()):
        raise ValueError("Unsupported range")
    lower, upper = match.groups()
    if lower:
        start, end = int(lower), min(int(upper), size - 1) if upper else size - 1
    else:
        suffix = int(upper)
        if suffix <= 0:
            raise ValueError("Empty range")
        start, end = max(0, size - suffix), size - 1
    if start > end or start >= size:
        raise ValueError("Unsatisfiable range")
    return start, end, True


@contextmanager
def serve_file(path, receiver_host, media_type, directory):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
        route.connect((receiver_host, 8009))
        address = route.getsockname()[0]
    media_path = "/" + secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_HEAD(self):
            self.send_file(False)

        def do_GET(self):
            self.send_file(True)

        def send_file(self, body):
            if self.path != media_path:
                self.send_error(404)
                return
            try:
                with path.open("rb") as source:
                    size = os.fstat(source.fileno()).st_size
                    try:
                        start, end, partial = byte_range(self.headers.get("Range"), size)
                    except ValueError:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self.send_response(206 if partial else 200)
                    self.send_header("Content-Type", media_type)
                    self.send_header("Content-Length", str(max(0, end - start + 1)))
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    if partial:
                        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                    self.end_headers()
                    if body:
                        source.seek(start)
                        remaining = end - start + 1
                        while remaining > 0:
                            block = source.read(min(65536, remaining))
                            if not block:
                                break
                            self.wfile.write(block)
                            remaining -= len(block)
            except (BrokenPipeError, ConnectionResetError):
                # Receivers deliberately close a range when seeking or changing media.
                return
            except OSError as error:
                record_failure(directory, "serve_media", error)

    server = ThreadingHTTPServer((address, 0), Handler)
    server.daemon_threads = True
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://{address}:{server.server_port}{media_path}"
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


@contextmanager
def media_url(source, local, info, content_type, directory):
    if local:
        with serve_file(Path(source), info.host, content_type, directory) as url:
            yield url
    else:
        yield source


def save_receipt(directory, info, receipt, state, **fields):
    receipt.update(state=state, updated_at=timestamp(), **fields)
    save_json(directory, f"playback-{info.uuid}.json", receipt)


def capture_message_sound(device, volume):
    if device.status.volume_level is None or device.status.volume_muted is None:
        raise CastError("The Chromecast did not report its sound settings; message sound was left alone.")
    return {"volume": device.status.volume_level, "muted": device.status.volume_muted,
            "applied_volume": volume, "volume_applied": False, "mute_applied": False,
            "viewer_adjusted": False}


def apply_message_sound(device, volume, original=None):
    original = capture_message_sound(device, volume) if original is None else original
    device.set_volume(volume)
    original["volume_applied"] = True
    device.set_volume_muted(False)
    original["mute_applied"] = True
    return original


class MessageSoundObserver:
    def __init__(self, original):
        self.original = original

    def new_cast_status(self, status):
        if status.volume_level is not None and (
            abs(status.volume_level - self.original["applied_volume"]) >= 0.005
            or status.volume_muted is not False
        ):
            self.original["viewer_adjusted"] = True


def restore_message_sound(device, original):
    if original["viewer_adjusted"]:
        return False
    if not original["volume_applied"]:
        return True
    expected_mute = False if original["mute_applied"] else original["muted"]
    unchanged = (
        device.status.volume_level is not None
        and abs(device.status.volume_level - original["applied_volume"]) < 0.005
        and device.status.volume_muted == expected_mute
    )
    if not unchanged:
        return False
    # Restore mute first so returning to a louder saved level cannot make a sound.
    device.set_volume_muted(original["muted"])
    device.set_volume(original["volume"])
    return True


def verify_playback(device, url, directory, info, receipt):
    deadline = time.monotonic() + 40
    first = None
    while time.monotonic() < deadline:
        media = fresh_media(device)
        if media and media.get("media", {}).get("contentId") == url:
            receipt.update(
                receiver_session=device.status.session_id,
                media_session=media.get("mediaSessionId"),
            )
            state = media.get("playerState")
            if state == "IDLE" and media.get("idleReason") == "ERROR":
                raise CastError("The Chromecast could not play the media source.")
            if state == "PLAYING":
                position = media.get("currentTime", 0)
                if first is None:
                    first = position
                elif position >= first + 1:
                    save_receipt(
                        directory, info, receipt, "playing", verified_playing=True,
                        receiver_session=device.status.session_id,
                        media_session=media.get("mediaSessionId"), position=position,
                        duration=media.get("media", {}).get("duration"),
                    )
                    report(**snapshot(device, media, receipt))
                    return
        time.sleep(1)
    raise CastError("The Chromecast did not confirm PLAYING with advancing media position.")


def monitor(device, directory, info, receipt, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        media = fresh_media(device)
        if not owns_media(device, media, receipt):
            # An empty status can be the natural end; never relaunch after takeover.
            if device.status.app_id == DEFAULT_MEDIA_RECEIVER and not media:
                state = "ended"
            else:
                state = "interrupted"
            save_receipt(directory, info, receipt, state)
            report(state=state, receiver=info.friendly_name)
            return
        state = media.get("playerState", "UNKNOWN").lower()
        if state == "idle":
            reason = media.get("idleReason")
            if reason == "ERROR":
                raise CastError("The Chromecast reported a media playback error.")
            state = "ended" if reason == "FINISHED" else "stopped"
            save_receipt(directory, info, receipt, state)
            report(state=state, receiver=info.friendly_name)
            return
        save_receipt(directory, info, receipt, state, position=media.get("currentTime"))
        time.sleep(2)
    media = fresh_media(device)
    if owns_media(device, media, receipt):
        stop_media(device, media)
    raise CastError("The sender reached its playback time limit and stopped its media session.")


def play(args, directory, info, *, require_idle=False, temporary_volume=None,
         receipt_fields=None, on_verified=None):
    if args.stdin:
        value = sys.stdin.readline().strip()
    elif args.source_file:
        value = Path(args.source_file).expanduser().read_text().strip()
    else:
        value = args.source
    source, content_type, local = parse_source(value, args.content_type)
    receipt = {
        **receiver_record(info), "title": args.title, "started_at": timestamp(),
        "local": local, "verified_playing": False,
        **(receipt_fields or {}),
    }
    with (
        operation_lock(directory, f"playback-{info.uuid}.lock"),
        connection(info) as device,
        media_url(source, local, info, content_type, directory) as url,
    ):
        if require_idle and not receiver_idle(device, fresh_media(device)):
            raise ReceiverBusy("The receiver is in use. The message will wait.")
        receipt["source_digest"] = fingerprint(url)
        save_receipt(directory, info, receipt, "starting")
        original_sound = None
        try:
            device.media_controller.play_media(
                url, content_type, title=args.title,
                stream_type="LIVE" if args.live else "BUFFERED",
                autoplay=temporary_volume is None,
            )
            device.media_controller.block_until_active(timeout=20)
            if temporary_volume is not None:
                media = fresh_media(device)
                if not media or media.get("media", {}).get("contentId") != url:
                    raise CastError("The Chromecast did not confirm the prepared message.")
                receipt.update(receiver_session=device.status.session_id, media_session=media["mediaSessionId"])
                original_sound = capture_message_sound(device, temporary_volume)
                apply_message_sound(device, temporary_volume, original_sound)
                device.register_status_listener(MessageSoundObserver(original_sound))
                request_media(device, {"type": "PLAY", "mediaSessionId": media["mediaSessionId"]})
            verify_playback(device, url, directory, info, receipt)
            if on_verified:
                on_verified(receipt)
            monitor(device, directory, info, receipt, args.timeout)
        except BaseException as error:
            # Close only our own session before its temporary file server exits.
            try:
                media = fresh_media(device)
                if owns_media(device, media, receipt):
                    stop_media(device, media)
            except Exception as cleanup_error:  # noqa: BLE001 - preserve the primary failure
                record_failure(directory, "stop_after_failure", cleanup_error, **receiver_record(info))
            save_receipt(directory, info, receipt, "failed", reason=type(error).__name__)
            raise
        finally:
            if original_sound:
                try:
                    restored = restore_message_sound(device, original_sound)
                    save_receipt(directory, info, receipt, receipt["state"], sound_restored=restored)
                except Exception as error:  # noqa: BLE001 - preserve delivery and record cleanup failure
                    record_failure(directory, "restore_message_sound", error, **receiver_record(info))
                    save_receipt(directory, info, receipt, receipt["state"], sound_restored=False)
    return receipt


def run(args, directory):
    if args.command in ("message", "messages", "deliver-message"):
        import chromecast_message

        if args.command == "message":
            chromecast_message.enqueue(args, directory)
        elif args.command == "messages":
            chromecast_message.list_messages(directory, args.identifier)
        else:
            chromecast_message.deliver(args.identifier, directory)
        return
    if args.command == "discover":
        for item in discover(directory):
            report(state="available", **receiver_record(item))
        return
    info = select_receiver(directory, args.receiver)
    if args.command == "remember":
        save_json(directory, "receiver.json", receiver_record(info))
        report(state="default_saved", **receiver_record(info))
        return
    if args.command == "play":
        play(args, directory, info)
        return
    receipt = read_json(directory, f"playback-{info.uuid}.json", {})
    with connection(info) as device:
        media = fresh_media(device)
        if args.command == "status":
            report(**snapshot(device, media, receipt))
            return
        if not owns_media(device, media, receipt):
            report(state="no_managed_cast", receiver=info.friendly_name)
            return
        stop_media(device, media)
        save_receipt(directory, info, receipt, "stopped")
        report(state="stopped", receiver=info.friendly_name)


def positive_seconds(value):
    value = int(value)
    if value <= 0:
        raise argparse.ArgumentTypeError("Use a positive number of seconds.")
    return value


def volume_level(value):
    value = float(value)
    if not 0 <= value <= 1:
        raise argparse.ArgumentTypeError("Use a volume level from 0 to 1.")
    return value


def main():
    sys.dont_write_bytecode = True
    parser = argparse.ArgumentParser(description=__doc__)
    operations = parser.add_subparsers(dest="command", required=True)
    operations.add_parser("discover")
    for name in ("status", "stop"):
        operations.add_parser(name).add_argument("--receiver")
    operations.add_parser("remember").add_argument("receiver")
    play_parser = operations.add_parser("play")
    play_parser.add_argument("--receiver")
    play_parser.add_argument("--title")
    play_parser.add_argument("--content-type")
    play_parser.add_argument("--live", action="store_true")
    play_parser.add_argument("--timeout", type=positive_seconds, default=21600)
    source = play_parser.add_mutually_exclusive_group(required=True)
    source.add_argument("source", nargs="?")
    source.add_argument("--stdin", action="store_true")
    source.add_argument("--source-file", help="Read a media URL or path from a private text file.")
    message = operations.add_parser("message", help="Speak an agent message with cyan ribbon visualization.")
    message.add_argument("--from", dest="sender", required=True)
    message.add_argument("--receiver")
    message.add_argument("--volume", type=volume_level, default=0.35)
    message.add_argument("--wait-seconds", type=positive_seconds, default=600)
    message.add_argument("--request-id")
    text = message.add_mutually_exclusive_group(required=True)
    text.add_argument("text", nargs="?")
    text.add_argument("--stdin", action="store_true")
    operations.add_parser("messages", help="Inspect recent spoken-message delivery records.").add_argument("identifier", nargs="?")
    operations.add_parser("deliver-message", help="Deliver a queued spoken message.").add_argument("identifier")
    args = parser.parse_args()
    os.umask(0o077)
    STATE_DIRECTORY.mkdir(parents=True, exist_ok=True)
    def terminated(_number, _frame):
        raise CastError("The managed sender was terminated.")

    signal.signal(signal.SIGTERM, terminated)
    # External library log records may contain source URLs, including signatures.
    logging.disable(logging.CRITICAL)
    try:
        run(args, STATE_DIRECTORY)
    except (Exception, KeyboardInterrupt) as error:  # noqa: BLE001 - sanitize all CLI failures
        entry = record_failure(STATE_DIRECTORY, args.command, error, receiver=getattr(args, "receiver", None))
        report(state="error", reason=entry["reason"], message=entry["message"])
        return 1
    return 0


if __name__ == "__main__":
    sys.modules["chromecast_cast"] = sys.modules[__name__]
    raise SystemExit(main())
