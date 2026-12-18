---
name: govee-control
description: Discover, register, rename or diagnose Govee devices and LAN Control on Walle. Use the lights skill for everyday power, brightness, colors, effects, playback and action history.
---

# Govee light control

Run `govee-control` on Walle. If the shell lacks it on PATH, use
`~/.agents/skills/govee-control/scripts/govee-control`. Discovery and registration use the LAN.

For everyday commands, read `~/.agents/skills/lights/SKILL.md` when installed.
Use `lights status`, `lights effects list` and the Lights action client. The
legacy `govee-control set` entry point delegates to that service when the skill
is installed, preserving active effects during dimming and stopping playback
on a color change. If the service is unavailable, report it. Do not bypass it
by invoking the underlying Python transport.

```sh
govee-control discover
govee-control status
govee-control status @study
govee-control set desk --power on --kelvin 2700 --brightness 30 --dry-run
govee-control set desk shelf --rgb FF8000
govee-control set @study --power off
```

The names above are examples. Use the actual names in discovery. Run changes
only for targets and settings covered by the request or an applicable standing
instruction. During setup, use discovery and status. Do not flash lights to
identify them without a request for a visible test.

- `discover` reads the current device IDs, models and state, including devices
  without names. `status` defaults to all registered lights. `set` always needs
  an explicit name, list of names, `@room` or `all`. Groups include registered
  lights only. Check for unregistered devices before claiming apartment-wide coverage.
- `--dry-run` checks the selection without changing lights. Omit it to apply.
  Brightness is 1–100 percent. Use six hex digits without # or 2000–9000 K
  within the device's range. Include `--power on` to light an off bulb. Use
  `--power off` alone to turn it off.
- On H6076 floor lamps, `color: unknown` includes active effects. We observed
  identical white RGB values while three different effects were running.
  The [LAN status reply](https://app-h5.govee.com/user-manual/wlan-guide)
  has no active scene name or per-segment colors. Use a distinct brightness
  change or device ID for identification.
- For a brightness request, send only brightness to an already lit lamp.
  Setting RGB or white temperature can replace an effect that the controller
  cannot reconstruct from status. Avoid color changes as a diagnostic.
  A requested color command is sent once and marked unverified. Do not
  repeat it solely because color cannot be confirmed.
- The command checks every target before sending changes. A failure during
  application can leave a group partly changed. Check JSON and exit status,
  report any unconfirmed lights and read status before retrying. Verification relies on
  device reports.

## First use and troubleshooting

1. For each powered Wi-Fi light in Govee Home, open Device Settings and turn
   on LAN Control. Use a trusted LAN since other devices on it can also send
   local commands. Check [Govee's LAN guide and model list](https://app-h5.govee.com/user-manual/wlan-guide).
2. Run `govee-control discover` on the same LAN. Map each light by confirmed
   model and ID or by enabling LAN Control one at a time. Avoid guessing
   rooms from network addresses or device order.
3. Save each confirmed light's ID from discovery. For example,
   `govee-control register "$device_id" desk --room study` records a name
   and room locally. Repeat with the same ID to change its name or room.
   Omit `--room` to clear it. Verify with `govee-control status`.
4. For zero replies, check Wi-Fi, the per-device switch, macOS local network
   access, multicast and UDP ports 4001–4003. If the switch is missing,
   identify the exact model and check [Govee cloud support](https://developer.govee.com/docs/support-product-model)
   separately. This controller uses LAN only.

Private registrations and bounded failure logs are under
`~/.local/state/govee-control/` in `lights.json` and `failures.jsonl`.
Keep IDs and household assignments there. The launcher uses Walle's pyenv
Python 3.12.7 and the standard library.
