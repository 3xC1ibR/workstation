"""Message delivery, voice billing and sound ownership invariants."""

import contextlib
import io
import json
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import chromecast_cast as sender
import chromecast_message as messages
import numpy as np
from message_visualization import STYLE, analyze_audio, render_frame


class SoundDevice:
    def __init__(self):
        self.status = SimpleNamespace(volume_level=0.08, volume_muted=True)

    def set_volume(self, value):
        self.status.volume_level = value

    def set_volume_muted(self, value):
        self.status.volume_muted = value


class MessageTests(unittest.TestCase):
    def test_prepared_message_speaks_only_the_supplied_text_and_replaces_an_old_render(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            path = directory / "message"
            path.mkdir()
            entry = {"sender": "Rook", "text": "Hello Ronnie.", "state": "ready"}
            sender.save_json(path, "message.json", entry)
            sender.save_json(path, "render.json", {"seconds": 9})
            (path / "message.mp4").write_bytes(b"old-recording-with-sender-introduction")

            def render(_audio, destination, _sender):
                destination.write_bytes(b"new-recording")
                return 3.0

            with (
                patch.object(messages, "synthesize", return_value=directory / "speech.mp3") as speech,
                patch.object(messages, "prepare_audio", return_value={}),
                patch.object(messages, "render_video", side_effect=render),
            ):
                video, seconds = messages.prepare_message(entry, directory, path)
                self.assertEqual(video.read_bytes(), b"new-recording")
                self.assertEqual(seconds, 3.0)
                speech.assert_called_once_with("Hello Ronnie.", directory)
                messages.prepare_message(entry, directory, path)
                self.assertEqual(speech.call_count, 1)

    def test_same_delivery_request_launches_once_and_cannot_change_its_text(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            sender.save_json(directory, "receiver.json", {"identifier": "receiver-uuid"})
            args = SimpleNamespace(text="The report is ready.", stdin=False, sender="Rook", receiver=None,
                                   volume=0.35, wait_seconds=600, request_id="report-ready")
            result = SimpleNamespace(stdout=json.dumps({"job_id": "message-job"}))
            with patch.object(messages.subprocess, "run", return_value=result) as launch, contextlib.redirect_stdout(io.StringIO()):
                messages.enqueue(args, directory)
                messages.enqueue(args, directory)
                self.assertEqual(launch.call_count, 1)
                args.text = "A different message."
                with self.assertRaises(sender.CastError):
                    messages.enqueue(args, directory)
            entry = json.loads(next((directory / "messages").glob("*/message.json")).read_text())
            self.assertEqual(entry["payload"]["receiver"], "receiver-uuid")

    def test_successful_speech_is_reused_without_another_paid_call(self):
        voice = {"voice_id": messages.VOICE["voice_id"], "verified_languages": [
            {"language": "en", "model_id": "eleven_v4"},
        ]}
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with patch.object(messages, "eleven_request", side_effect=[(voice, {}), (b"audio-bytes", {"request-id": "provider-request"})]) as request:
                first = messages.synthesize("The report is ready.", directory)
                second = messages.synthesize("The report is ready.", directory)
                self.assertEqual(first, second)
                self.assertEqual(first.read_bytes(), b"audio-bytes")
                self.assertEqual(request.call_count, 2)
            self.assertFalse(first.with_name("pending.json").exists())
            self.assertEqual(json.loads(first.with_name("receipt.json").read_text())["request_id"], "provider-request")

    def test_uncertain_speech_blocks_another_charge(self):
        voice = {"voice_id": messages.VOICE["voice_id"], "verified_languages": [
            {"language": "en", "model_id": "eleven_v4"},
        ]}
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with patch.object(messages, "eleven_request", side_effect=[(voice, {}), TimeoutError("private diagnostic")]) as request:
                with self.assertRaises(sender.CastError):
                    messages.synthesize("The report is ready.", directory)
                with self.assertRaises(sender.CastError):
                    messages.synthesize("The report is ready.", directory)
                self.assertEqual(request.call_count, 2)
            self.assertEqual(len(list((directory / "speech").glob("*/pending.json"))), 1)

    def test_message_restores_sound_and_preserves_a_viewer_adjustment(self):
        device = SoundDevice()
        original = sender.apply_message_sound(device, 0.35)
        self.assertFalse(device.status.volume_muted)
        self.assertTrue(sender.restore_message_sound(device, original))
        self.assertEqual(device.status.volume_level, 0.08)
        self.assertTrue(device.status.volume_muted)

        original = sender.apply_message_sound(device, 0.35)
        observer = sender.MessageSoundObserver(original)
        device.status.volume_level = 0.6
        observer.new_cast_status(device.status)
        device.status.volume_level = 0.35
        observer.new_cast_status(device.status)
        self.assertFalse(sender.restore_message_sound(device, original))
        self.assertFalse(device.status.volume_muted)
        self.assertEqual(device.status.volume_level, 0.35)

    def test_partial_sound_change_can_be_restored_when_unmute_fails(self):
        device = SoundDevice()
        original = sender.capture_message_sound(device, 0.35)
        with patch.object(device, "set_volume_muted", side_effect=TimeoutError), self.assertRaises(TimeoutError):
            sender.apply_message_sound(device, 0.35, original)
        self.assertTrue(sender.restore_message_sound(device, original))
        self.assertEqual(device.status.volume_level, 0.08)
        self.assertTrue(device.status.volume_muted)

    def test_paused_and_external_media_are_busy(self):
        device = SimpleNamespace(status=SimpleNamespace(app_id=sender.DEFAULT_MEDIA_RECEIVER))
        self.assertTrue(sender.receiver_idle(device, None))
        self.assertFalse(sender.receiver_idle(device, {"playerState": "PAUSED"}))
        self.assertFalse(sender.receiver_idle(device, {"playerState": "PLAYING"}))
        device.status.app_id = "OTHER_APP"
        self.assertFalse(sender.receiver_idle(device, None))

    def test_audio_changes_the_visualization_and_silence_is_quiet(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "speech.wav"
            rate = 24000
            samples = np.sin(np.arange(rate) / rate * 2 * np.pi * 330) * 0.2
            with wave.open(str(path), "wb") as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(rate)
                output.writeframes((samples * 32767).astype("<i2").tobytes())
            features = analyze_audio(path)
            self.assertEqual(features.shape[1], 5)
            self.assertLess(float(features[1, 0]), 0.001)
            self.assertGreater(float(features[:, 0].max()), 0.9)
            peak = features[np.argmax(features[:, 0])]
            quiet = np.array(render_frame(1, features[1], "Rook"), dtype=np.int16)
            active = np.array(render_frame(1, peak, "Rook"), dtype=np.int16)
            self.assertEqual(active.shape[:2], (STYLE["height"], STYLE["width"]))
            self.assertGreater(float(np.mean(np.abs(quiet - active))), 1)

    def test_speech_reads_link_labels_without_raw_addresses(self):
        self.assertEqual(messages.speech_text("Read [the report](https://example.test/private). https://example.test/token"), "Read the report.")


if __name__ == "__main__":
    unittest.main()
