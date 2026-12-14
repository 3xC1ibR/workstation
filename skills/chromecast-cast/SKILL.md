---
name: chromecast-cast
description: Cast video or audio to the user's Chromecast, including Den TV, or speak an agent message in Malia's voice with an audio-driven cyan ribbon visualization. Discover receivers and inspect or stop casts and messages. Use projector-cast for the Roku over AirPlay; Channel 404's CRT has its own controls.
---

# Chromecast Cast

Run the installed sender on Walle, on the receiver's home network:

```sh
chromecast_sender="$HOME/.agents/skills/chromecast-cast/scripts/chromecast_cast.py"
uv run --locked --script "$chromecast_sender" discover
uv run --locked --script "$chromecast_sender" status
uv run --locked --script "$chromecast_sender" stop
```

- The saved default is **Den TV**, the Chromecast separate from **404 NOT FOUND**. `remember 'Den TV'` saves its discovered UUID without starting playback. An explicit destination uses its exact name or UUID with `--receiver`. Discovery refreshes its address; never select the first receiver or substitute the CRT when Den TV is unavailable. Use the Roku's `projector-cast` skill for AirPlay.
- Prefer a direct H.264/AAC MP4 or compatible audio/HLS URL. A web page, YouTube watch link, or DRM player is not a direct media source. Resolve or prepare a playable source first. Preserve ordinary display proportions; CRT broadcast renders may be stretched for its composite converter.
- The sender stays alive until the item ends, is stopped, is replaced, or reaches `--timeout` (seconds, default six hours). Den TV ended the tested URL cast when its sender disconnected; keep the sender on the awake Mac for both files and URLs. Run playback as a managed job, with enough time for the entire measured runtime plus startup:

  ```sh
  agent-coord job start --timeout 900 -- \
    uv run --locked --script "$chromecast_sender" play \
    /absolute/path/to/video.mp4 --timeout 840
  ```

  This is a finite sender job, not a permanent web service. The job's first `verified_playing: true` receipt confirms playback; the process exits at the end. Check the job log and `status` before reporting success. For live radio or video, use `--live` and a finite timeout covering the requested listening period.
- The `play` source can be a local file or a direct URL. A local file is served at a temporary, unguessable LAN address with byte-range support. For a signed URL, write it to a mode-0600 text file under the runtime directory and pass `--source-file /absolute/private/source.txt` to the managed job, so the URL stays out of command history and job arguments. `play --stdin` is also available for a foreground sender. `--title` and `--content-type` specify metadata or a MIME type when the URL has no media extension.
- `status` queries the receiver and reports playback, position, sound, and whether this sender owns the current media session. `stop` stops only the session this sender recorded; it leaves another app's or person's replacement cast alone. Volume and mute stay at the receiver's existing settings.
- Report success only after `verified_playing: true`. A command being accepted or a `BUFFERING` state does not establish playback. An interrupted cast ends the local sender without taking the screen back. The runner does not change TV power or HDMI inputs.

Receiver selection, playback receipts, and bounded failure logs are private runtime data in `~/.local/state/chromecast-cast/`. Inspect `failures.jsonl` for durable diagnostics; URLs and local source paths are excluded. The runner has its own pinned dependencies and does not depend on CRT Channel's environment or credentials.

## Spoken agent messages

```sh
uv run --locked --script "$chromecast_sender" message \
  "The report is ready. Open our conversation when you have a moment." \
  --from Rook --request-id report-ready-2026-12-13
uv run --locked --script "$chromecast_sender" messages
```

- `message` launches its own finite managed job and returns the message ID and job ID. Do not wrap it in another sender job. Use `--stdin` for private or multiline text. `--request-id` identifies one delivery: retry the identical request with the same ID and arguments to inspect it without speaking or charging twice. Use a new ID for a deliberately new delivery.
- The default voice is **Malia – Natural American**, `klHXweKCxxmBYweAPtk4`, Eleven v4, stability 0.5, similarity 0.75 and audition seed 20261211. She won all three comparisons in the earlier CRT notification pack. Her Den selection does not change the CRT. Availability is checked before an uncached paid request; the runner never silently substitutes a voice.
- A message waits up to ten minutes for an idle receiver (`--wait-seconds` changes that). It does not interrupt a video, another app or another spoken message. If a viewer replaces the message, it ends without reclaiming the screen.
- The video shows the sender above cyan ribbon waves on black. Movement follows measured speech energy and frequency bands. Speak only the supplied message: never prepend “Message from” or the sender's name. Sender attribution stays in the picture and delivery record. The voice reads link labels and omits raw web addresses. Keep messages concise; the command accepts up to 5,000 characters. Longer readings belong in prepared media playback.
- Message sound temporarily uses level 0.35, unmuted (`--volume` overrides it), then returns to the earlier volume and mute. If the viewer adjusts sound during the message, keep that choice. The TV's physical volume is outside this command.
- Inspect `messages MESSAGE_ID`, the job log and `status`. `playing` plus `verified_playing: true` establishes delivery started; `queued`, `waiting` and `preparing` do not. `stop` can end the active managed message. A waiting job can be cancelled by its exact job ID.
- Speech uses the existing ElevenLabs credential file on Walle, read only at generation time. Private message text, audio, video and paid-request receipts stay in the runtime directory. An uncertain paid request keeps `speech/<digest>/pending.json` and blocks another charge for that same recording until reviewed. Terminal message media is pruned after 30 days or beyond the 100 most recent messages; unresolved generation receipts are preserved.
