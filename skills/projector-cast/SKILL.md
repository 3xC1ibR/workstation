---
name: projector-cast
description: Send a video or a finite queue to the user's Roku-connected projector over AirPlay. Use to cast a chosen file or playable URL, put something on for a mood, or check or stop a cast started by this skill. Use chromecast-cast for Den TV and other Chromecasts; Channel 404's CRT broadcast has its own controls.
---

# Projector Cast

For **Den TV** or another Chromecast, use the sibling `chromecast-cast` skill. This runner selects Roku AirPlay receivers only.

Use the installed runner from the Mac on the receiver's network.

```sh
projector_sender="$HOME/.agents/skills/projector-cast/scripts/projector_cast.py"
uv run --locked --script "$projector_sender" discover
uv run --locked --script "$projector_sender" play /absolute/path/to/video.mp4
uv run --locked --script "$projector_sender" status
uv run --locked --script "$projector_sender" stop
```

- Use the saved default for an unqualified request to play on the projector. For an explicit destination, discover receivers and match an exact receiver name or identifier using `--receiver`. Use a room label only when its mapping is known. `remember RECEIVER` sets the local default without starting playback.
- If the user gives one video, use that source. For an open-ended “put something on” request, choose a finite queue with enough viewing time for the occasion. A mix of shorts and features can work. Use the requested duration or stopping point when given.
- Prefer a direct MP4, supported HLS stream, or local video. Read each source and measure its duration before starting a queue. For remote links, allow enough time for the last item to finish before any link expires. Verify `playing` on the receiver before claiming the source reached it. For widescreen requests, prefer original 16:9 sources and preserve their proportions. Use ffprobe when the display aspect ratio is unclear. CRT copies are pre-stretched for their converter. Pass a signed URL via `play --stdin` or a private queue manifest.
- The runner reuses the Roku's saved AirPlay pairing by receiver identifier across processes. A repeated `pair` with saved credentials returns without prompting. If playback reports `pairing_required`, start `pair` with a PTY and ask for the four digits after it reports the prompt is active. That one action saves the long-term sender identity and keys for future casts. Use `pair --repair` only after an explicit Roku authentication rejection and with the user ready for a fresh code. A timeout or media error alone calls for diagnosis.
- Use `status` for the active item's title, queue progress, and receiver-reported state. It shows the last receipt when idle. A `play_requested` receipt confirms that the receiver accepted the command. A `playing` receipt confirms playback. `stop` applies to this skill's active cast. On a request to leave playback to the user, cancel your managed sender job without sending receiver controls. Start again only on a new explicit request.
- The verified transport is AirPlay 2 video to a Roku Streaming Stick. Power control is outside this workflow.

## Run a queue

Write an ordered JSON array of `{ "title": "Title", "source": "absolute path or direct URL", "seconds": 95.2 }` objects under `~/.local/state/projector-cast/`. Use measured runtimes. Start it as one managed job after pairing, with enough time for the whole queue and startup. The job advances after AirPlay confirms each natural end and exits after the queue ends. A failed or interrupted item ends the session.

```sh
agent-coord job start --timeout "$projector_job_seconds" -- \
  uv run --locked --script "$projector_sender" queue "$projector_manifest"
```

Set `projector_job_seconds` to the total duration plus a startup allowance and `projector_manifest` to the private manifest path. Check the starting job's logs and receipt before reporting that the first item is playing. Report the total runtime and whether later items have played or are queued. The queue progresses inside the sender process.

Receiver selection, pairing credentials, and playback data stay under `~/.local/state/projector-cast/`. The runner pins [the AirPlay 2 video implementation](https://github.com/postlund/pyatv/pull/2941) used in the projector test.
