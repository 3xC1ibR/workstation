---
name: projector-cast
description: Send a video to the user's Roku-connected projector over AirPlay. Use for requests to cast a chosen file or playable video URL, put something on for a mood, or check or stop a cast started by this skill. Channel 404's CRT broadcast and Chromecast projectors have their own controls.
---

# Projector Cast

Use the installed runner from the Mac on the receiver's network.

```sh
projector_sender="$HOME/.agents/skills/projector-cast/scripts/projector_cast.py"
uv run --locked --script "$projector_sender" discover
uv run --locked --script "$projector_sender" play /absolute/path/to/video.mp4
uv run --locked --script "$projector_sender" status
uv run --locked --script "$projector_sender" stop
```

- Use the saved default for an unqualified request to play on the projector. For an explicit destination, discover receivers and match an exact receiver name or identifier using `--receiver`. Use a room label only when its mapping is known. `remember RECEIVER` sets the local default without starting playback.
- If the user gives a video, use that source. If they give only a mood, choose a suitable readily playable video and start it. A direct MP4 URL or a local video is preferable to a web page. For widescreen requests, favor genuine 16:9 source video and preserve its display aspect ratio. Use the original when available. CRT broadcast copies are deliberately stretched for the tube's converter. When the source is unclear, check the display aspect ratio with ffprobe. Pass a signed URL via `play --stdin` to keep it out of process arguments.
- If the sender reports that pairing is required, start `pair` with a PTY and ask for the four digits after it reports that the prompt is active. Enter the code at that interactive prompt. Reuse the stored pairing on subsequent casts. If the receiver explicitly rejects existing pairing, run `pair` again with a fresh code.
- Start `play` with a tool that can leave the process active after yielding. It maintains the AirPlay connection through playback. Use the receiver's `playing` event to verify playback. If the available evidence is a queue or play acknowledgement, report that narrower result. `status` and `stop` concern the session created by this skill. If one is already active, replace it only as the user requests.
- The verified transport is AirPlay 2 video to a Roku Streaming Stick. Power control is outside this workflow.

Receiver selection, pairing credentials, and playback data stay under `~/.local/state/projector-cast/`. The runner pins [the AirPlay 2 video implementation](https://github.com/postlund/pyatv/pull/2941) used in the projector test.
