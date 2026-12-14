"""Prepare, queue and deliver spoken agent messages to the Den Chromecast."""

import fcntl
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

import chromecast_cast as sender
from message_visualization import render_video

VOICE = {
    "voice_id": "klHXweKCxxmBYweAPtk4", "name": "Malia", "model_id": "eleven_v4",
    "voice_settings": {"stability": 0.5, "similarity_boost": 0.75},
    "language_code": "en", "seed": 20261211, "apply_text_normalization": "auto",
}
KEY_FILE = Path("/opt/projects/secrets/ramble_elevenlabs_api_key")
TERMINAL_STATES = {"ended", "stopped", "interrupted", "failed", "expired"}


def message_directory(directory, identifier):
    if not re.fullmatch(r"[a-f0-9]{32}", identifier):
        raise sender.CastError("The message identifier is invalid.")
    return directory / "messages" / identifier


def update_message(path, state=None, **fields):
    with (path / "record.lock").open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        entry = sender.read_json(path, "message.json")
        entry.update(updated_at=sender.timestamp(), **fields)
        if state is not None:
            entry["state"] = state
        sender.save_json(path, "message.json", entry)
    return entry


def public_message(entry):
    return {key: entry.get(key) for key in (
        "id", "state", "sender", "created_at", "updated_at", "receiver", "job_id",
        "voice", "seconds", "verified_playing", "sound_restored", "reason",
    ) if entry.get(key) is not None}


def speech_text(text):
    text = re.sub(r"!?\[([^\]]*)\]\((?:[^()\s]|\([^()]*\))+(?:\s+.*?)?\)", r"\1", text)
    text = re.sub(r"<?\b(?:https?://|www\.)[^\s<>]+>?", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"(?m)^\s{0,3}(?:#{1,6}|>|[-+*])\s+", "", text)
    text = text.translate(str.maketrans({"*": "", "_": " ", "~": "", "`": "", "|": " "}))
    return " ".join(text.split())


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def eleven_request(endpoint, body=None):
    key_file = Path(os.environ.get("CHROMECAST_ELEVENLABS_KEY_FILE", KEY_FILE)).expanduser()
    if not key_file.is_file():
        raise sender.CastError("The ElevenLabs credential file is unavailable on this machine.")
    headers = {"xi-api-key": key_file.read_text().strip(), "Content-Type": "application/json"}
    request = Request("https://api.elevenlabs.io/v1/" + endpoint, headers=headers,
                      data=json.dumps(body).encode() if body is not None else None)
    with build_opener(NoRedirect()).open(request, timeout=120) as response:
        if body is None:
            return json.load(response), dict(response.headers)
        if not response.headers.get_content_type().startswith("audio/"):
            raise sender.CastError("The voice service did not return audio.")
        return response.read(), dict(response.headers)


def audio_cache_key(text):
    return hashlib.sha256(json.dumps({"text": text, **VOICE}, sort_keys=True).encode()).hexdigest()


def synthesize(text, directory):
    cache = directory / "speech" / audio_cache_key(text)
    cache.mkdir(parents=True, exist_ok=True)
    with (cache / "generation.lock").open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        audio = cache / "original.mp3"
        if audio.is_file() and sender.read_json(cache, "receipt.json"):
            os.utime(cache, None)
            return audio
        pending = cache / "pending.json"
        if pending.exists():
            raise sender.CastError("An earlier voice request has an uncertain result. Check its receipt before generating again.")
        voice, _headers = eleven_request("voices/" + VOICE["voice_id"])
        available = any(item.get("language") == "en" and item.get("model_id") == VOICE["model_id"]
                        for item in voice.get("verified_languages", []))
        if voice.get("voice_id") != VOICE["voice_id"] or not available:
            raise sender.CastError("Malia is not currently verified for English Eleven v4. No substitute voice was used.")
        sender.save_json(cache, "pending.json", {
            "created_at": sender.timestamp(), "characters": len(text), "voice_id": VOICE["voice_id"],
            "model_id": VOICE["model_id"], "text_digest": hashlib.sha256(text.encode()).hexdigest(),
        })
        try:
            data, headers = eleven_request(
                "text-to-speech/" + VOICE["voice_id"] + "?output_format=mp3_44100_128",
                {"text": text, **{key: value for key, value in VOICE.items() if key not in ("voice_id", "name")}},
            )
        except HTTPError as error:
            if error.code in (400, 401, 403, 404, 422, 429):
                pending.unlink(missing_ok=True)
            raise sender.CastError(f"The voice service rejected the request (HTTP {error.code}).") from None
        except Exception as error:
            raise sender.CastError("The voice request did not finish. Its receipt needs checking before another paid attempt.") from error
        with tempfile.NamedTemporaryFile(dir=cache, delete=False) as output:
            temporary = Path(output.name)
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(audio)
        sender.save_json(cache, "receipt.json", {
            "created_at": sender.timestamp(), "voice": VOICE,
            "characters": len(text), "audio_digest": hashlib.sha256(data).hexdigest(),
            "request_id": headers.get("request-id") or headers.get("Request-Id"),
        })
        pending.unlink()
    return audio


def prepare_audio(source, destination):
    measurement = subprocess.run([
        "ffmpeg", "-nostdin", "-hide_banner", "-i", str(source), "-af", "ebur128=peak=true",
        "-f", "null", "-",
    ], capture_output=True, text=True, check=True, timeout=30)
    summary = measurement.stderr[measurement.stderr.rfind("Summary:"):]
    loudness = re.search(r"I:\s*(-?[0-9.]+) LUFS", summary)
    peak = re.search(r"Peak:\s*(-?[0-9.]+) dBFS", summary)
    if not loudness or not peak:
        raise sender.CastError("The voice recording could not be measured.")
    gain = min(-24 - float(loudness[1]), -2 - float(peak[1]))
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(source), "-af", f"volume={gain}dB",
        "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", str(destination),
    ], capture_output=True, check=True, timeout=30)
    return {"source_lufs": float(loudness[1]), "source_peak_db": float(peak[1]),
            "gain_db": gain, "target_lufs": -24, "peak_ceiling_db": -2}


def prepare_message(entry, directory, path):
    spoken = speech_text(entry["text"])
    spoken_digest = hashlib.sha256(spoken.encode()).hexdigest()
    video = path / "message.mp4"
    prepared = sender.read_json(path, "render.json")
    if video.is_file() and prepared and prepared.get("spoken_digest") == spoken_digest:
        return video, prepared["seconds"]
    update_message(path, "preparing")
    source = synthesize(spoken, directory)
    audio = path / "speech.wav"
    level = prepare_audio(source, audio)
    temporary = path / "message.partial.mp4"
    started = time.monotonic()
    seconds = render_video(audio, temporary, entry["sender"])
    render_seconds = time.monotonic() - started
    temporary.replace(video)
    sender.save_json(path, "render.json", {"seconds": seconds, "render_seconds": render_seconds,
                                          "normalization": level, "voice": VOICE,
                                          "spoken_digest": spoken_digest})
    update_message(path, "ready", seconds=seconds)
    return video, seconds


def enqueue(args, directory):
    text = sys.stdin.read().strip() if args.stdin else args.text
    if not text or not any(character.isalnum() for character in speech_text(text)):
        raise sender.CastError("Give the voice a message to read.")
    if not args.sender.strip() or len(args.sender) > 80:
        raise sender.CastError("Use a sender name between 1 and 80 characters.")
    if len(text) > 5000:
        raise sender.CastError("Keep spoken messages under 5,000 characters; cast a prepared reading for longer material.")
    identifier = hashlib.sha256(args.request_id.encode()).hexdigest()[:32] if args.request_id else uuid.uuid4().hex
    path = message_directory(directory, identifier)
    path.mkdir(parents=True, exist_ok=True)
    receiver = args.receiver or sender.read_json(directory, "receiver.json", {}).get("identifier")
    if not receiver:
        raise sender.CastError("Save a default receiver or give its exact name with --receiver.")
    payload = {"sender": args.sender.strip(), "text": text, "receiver": receiver,
               "volume": args.volume, "wait_seconds": args.wait_seconds}
    with sender.operation_lock(path, "submission.lock"):
        existing = sender.read_json(path, "message.json")
        if existing:
            if existing.get("payload") != payload:
                raise sender.CastError("That request ID already belongs to a different message.")
            sender.report(**public_message(existing))
            return
        entry = {
            "id": identifier, **payload, "payload": payload, "voice": VOICE["name"],
            "created_at": sender.timestamp(), "updated_at": sender.timestamp(),
            "state": "queued", "verified_playing": False,
        }
        sender.save_json(path, "message.json", entry)
        command = [
            "agent-coord", "job", "start", "--job-id", "den-message-" + identifier,
            "--timeout", str(args.wait_seconds + 900), "--", "/usr/bin/caffeinate", "-i",
            "uv", "run", "--locked", "--script", str(Path(sender.__file__).resolve()),
            "deliver-message", identifier,
        ]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=30, check=True)
            receipt = json.loads(result.stdout)
            entry = update_message(path, job_id=receipt["job_id"])
        except Exception as error:
            update_message(path, "failed", reason=type(error).__name__)
            raise
    prune(directory)
    sender.report(**public_message(entry))


def wait_for_idle(info, path, deadline):
    update_message(path, "waiting")
    with sender.connection(info) as device:
        while time.monotonic() < deadline:
            media = sender.fresh_media(device)
            if sender.receiver_idle(device, media):
                return
            time.sleep(3)
    update_message(path, "expired")
    raise sender.CastError("The Den stayed in use until the message expired; playback was left alone.")


def deliver(identifier, directory):
    path = message_directory(directory, identifier)
    entry = sender.read_json(path, "message.json")
    if not entry:
        raise sender.CastError("That message does not exist.")
    if entry["state"] in TERMINAL_STATES:
        sender.report(**public_message(entry))
        return
    with sender.operation_lock(path, "delivery.lock"):
        try:
            info = sender.select_receiver(directory, entry["payload"]["receiver"])
            update_message(path, receiver=info.friendly_name, receiver_identifier=str(info.uuid))
            deadline = time.monotonic() + entry["wait_seconds"]
            wait_for_idle(info, path, deadline)
            video, seconds = prepare_message(entry, directory, path)
            args = SimpleNamespace(source=str(video), source_file=None, stdin=False,
                                   content_type="video/mp4", title=f"Message from {entry['sender']}",
                                   live=False, timeout=math.ceil(seconds) + 60)
            while True:
                try:
                    update_message(path, "starting")
                    receipt = sender.play(
                        args, directory, info, require_idle=True, temporary_volume=entry["volume"],
                        receipt_fields={"kind": "message", "message_id": identifier, "sender": entry["sender"]},
                        on_verified=lambda value: update_message(path, "playing", verified_playing=True, seconds=seconds),
                    )
                    final = update_message(path, receipt["state"], verified_playing=receipt["verified_playing"],
                                           sound_restored=receipt.get("sound_restored"))
                    sender.report(**public_message(final))
                    return
                except sender.ReceiverBusy:
                    wait_for_idle(info, path, deadline)
        except BaseException as error:
            state = sender.read_json(path, "message.json")["state"]
            if state != "expired":
                update_message(path, "failed", reason=type(error).__name__)
            raise


def list_messages(directory, identifier=None):
    paths = [message_directory(directory, identifier)] if identifier else sorted(
        (directory / "messages").glob("*"), key=lambda path: path.stat().st_mtime, reverse=True,
    )[:20]
    for path in paths:
        entry = sender.read_json(path, "message.json")
        if entry:
            sender.report(**public_message(entry))


def prune(directory):
    import shutil

    cutoff = time.time() - 30 * 86400
    paths = sorted((directory / "messages").glob("*"), key=lambda path: path.stat().st_mtime, reverse=True)
    for number, path in enumerate(paths):
        entry = sender.read_json(path, "message.json", {})
        if entry.get("state") in TERMINAL_STATES and (number >= 100 or path.stat().st_mtime < cutoff):
            shutil.rmtree(path)
    for path in (directory / "speech").glob("*"):
        if path.stat().st_mtime < cutoff and not (path / "pending.json").exists():
            shutil.rmtree(path)
