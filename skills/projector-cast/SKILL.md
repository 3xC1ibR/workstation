---
name: projector-cast
description: Check live streaming availability and shared cast history on the Roku projector. Play movies, series or episodes on Netflix or HBO Max, play YouTube videos, or cast a file, URL or finite queue over AirPlay. Use to put something on for a mood, verify native playback, or check or stop a managed AirPlay cast. Use chromecast-cast for Den TV and other Chromecasts. Channel 404's CRT broadcast has its own controls.
---

# Projector Cast

For **Den TV** or another Chromecast, use the sibling `chromecast-cast` skill. Both modes here use the same saved Roku or an explicit `--receiver` and discover its address locally.

## Background visuals

For background visuals, choose **silent ambient footage** such as landscapes, ocean scenes or orbital views. Never select a title from the user's want-to-watch list for this purpose. Use an AirPlay video or finite queue with no audio track. Verify each source before casting and remove audio from a local copy if needed. Leave receiver volume and mute settings alone.

## Choose and launch a title

For an open-ended request, **read history first**. Prefer a fresh title and avoid repeating recent casts across services unless asked for a repeat. These are starts, not completed watches or taste feedback. Never write them to the film recommender. A named request takes priority.

```sh
projector_sender="$HOME/.agents/skills/projector-cast/scripts/projector_cast.py"
uv run --locked --script "$projector_sender" history --limit 30
uv run --locked --script "$projector_sender" lookup 'Sinners' --year 2025
uv run --locked --script "$projector_sender" lookup 'The Sopranos' --season 1 --episode 1
uv run --locked --script "$projector_sender" lookup tv/1398 --next
```

Lookup reads the live US catalog, lists subscription services, reports the last matching cast, and identifies direct Netflix and HBO Max targets. Use `--series` for show-level availability. Specify an exact title with year or a TMDB ID such as `movie/1233413`. For playback use `play-title` instead of `lookup`, optionally with `--app netflix` or `--app max`. This performs a fresh lookup, checks the player, launches once and verifies playback. No on-device search. For an explicitly requested next episode, `--next` follows the last recorded episode start for this show, not the provider profile. Verify the intended episode if the user may be elsewhere in the series. Without history, obtain an explicit episode. An episode-specific link is required and episode identity is checked against TMDB. For missing or censored names, verification requires matching season, count, air year and surrounding episode names.

The machine reads Movie of the Night and TMDB credentials from files in /opt/projects/secrets. When a listing is missing or ambiguous, use official provider pages to establish the included edition and identifier before using native-play. Never guess IDs. A listing does not confirm account access. If verification fails, inspect without relaunching.

The shared ledger in `~/.local/state/projector-cast/casts.sqlite3` retains the last 2,000 launch and takeover records from this skill and Night Screening. It records requested titles, provider IDs, timing and outcomes. `playing` means the app and advancing clock were observed. `unverified` means the launch may have reached the receiver but playback was not confirmed, including a timeout while sending the request or awaiting its response. Use `native-verify` to check playback before considering another launch. A verification read or ordinary busy refusal adds no cast. Each Home attempt records `takeover: true`, `previous_state` and `idle_confirmed` on the same row as the outcome. A takeover that ends before launch or receives a launch rejection records `not_launched`. An already idle player needs no Home and gets a normal cast record. Include `--title` on manual native-play and AirPlay play commands. AirPlay queues record each item on first playback. Do not put URLs in titles.

## Play an included title in a Roku app

Confirm subscription availability and the provider's title ID before launching. Use only official, included streams. Never confirm a rental or purchase. For example, Netflix title 60034574 is [The Day After Tomorrow](https://www.netflix.com/title/60034574).

```sh
projector_sender="$HOME/.agents/skills/projector-cast/scripts/projector_cast.py"
uv run --locked --script "$projector_sender" native-play netflix 60034574 --title "The Day After Tomorrow (2004)"
uv run --locked --script "$projector_sender" native-verify netflix
```

- Use `netflix` with a numeric title ID, `max` with a content UUID, or `youtube` with the 11-character video ID. Prefix a leading dash ID with `-- `. The signed-in app must be installed with Roku network control enabled. AirPlay pairing is unnecessary.
- For Netflix or Max, `native-play` defaults to `--media-type movie`. Use `--media-type series` with a verified provider series ID when the app may choose the episode. For a specific episode use `--media-type episode` with its individual ID. The catalog command `lookup --series` checks availability only. An advancing clock cannot identify which episode the app chose.
- By default, `native-play` and `play-title` require an idle player. Netflix previews also report playback. A busy refusal alone never authorizes interrupting the player.
- **Use `--takeover` only when the user's request clearly calls for replacing current playback.** Append it to either launch command, for example `play-title 'Sinners' --year 2025 --takeover` or `native-play netflix 60034574 --title "The Day After Tomorrow (2004)" --takeover`. On a busy player this sends Home once, then polls for `close` or `stop` for up to 10 seconds (less for a shorter timeout). If idle cannot be confirmed, leave the player alone and report the failure.
- Both launch commands send a single [Roku ECP](https://developer.roku.com/dev/docs/external-control-api) launch after confirming idle and check playback for up to `--timeout 60` seconds. `native-verify` only reads state.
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
