---
name: projector-cast
description: Play and verify movies in Netflix, HBO Max or YouTube on the Roku projector, or cast a file, URL or finite queue over AirPlay. Use to put something on for a mood, verify native playback, or check or stop a managed AirPlay cast. Use chromecast-cast for Den TV and other Chromecasts. Channel 404's CRT broadcast has its own controls.
---

# Projector Cast

For **Den TV** or another Chromecast, use the sibling `chromecast-cast` skill. Both modes here use the same saved Roku or an explicit `--receiver` and discover its address locally.

## Play an included title in a Roku app

Confirm subscription availability and the provider's title ID before launching. Use only official, included streams. Never confirm a rental or purchase. For example, Netflix title 60034574 is [The Day After Tomorrow](https://www.netflix.com/title/60034574).

```sh
projector_sender="$HOME/.agents/skills/projector-cast/scripts/projector_cast.py"
uv run --locked --script "$projector_sender" native-play netflix 60034574
uv run --locked --script "$projector_sender" native-verify netflix
```

- Use `netflix` with a numeric title ID, `max` with a movie UUID, or `youtube` with the 11-character video ID. Prefix a leading dash ID with `-- `. The signed-in app must be installed with Roku network control enabled. AirPlay pairing is unnecessary.
- `native-play` requires an idle player. It sends a single [Roku ECP](https://developer.roku.com/dev/docs/external-control-api) launch and checks playback for up to `--timeout 60` seconds. `native-verify` only reads state. Neither command presses keys, changes volume or stops playback.
- Success requires two consecutive samples with the requested foreground app and player, state `play`, and increasing position in milliseconds. ECP can omit the title and runtime or show a preview. Report the requested title separately from the observed app and clock. When runtime is available, add `--minutes N` to require a match within two minutes. This fails if duration is absent.
- If a profile chooser or title page blocks autoplay, report playback as unverified. Use `native-verify` after the prompt is resolved. Keep the player running after success. The latest failure is in `~/.local/state/projector-cast/last-native-failure.json`.

## Cast over AirPlay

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
