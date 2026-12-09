---
name: kasa-control
description: Discover and control Ronnie's TP-Link Kasa or Tapo smart plugs over the local network, read power and energy consumption, or diagnose plug connectivity and authentication. Use for Kasa KP125M plugs, including the KP125MP2 two-pack.
---

# Kasa control

Use the installed, dependency-locked `python-kasa` command through this launcher:

```sh
~/.agents/skills/kasa-control/scripts/kasa_control run --help
```

The KP125MP2 contains two KP125M plugs. The user's package is US hardware 1.6.
These plugs support direct Wi-Fi control; a Matter controller is optional for
this route. Control requires the Mac and plugs to have local network access.

## First setup

1. Have the user provision each plug in Kasa Smart on their home 2.4 GHz Wi-Fi.
   Give each plug a distinct name describing its connected appliance.
2. Have the user run this command in their own Terminal to store the TP-Link
   account credentials. Never ask for the password in chat or tool arguments:

   ```sh
   ~/.agents/skills/kasa-control/scripts/kasa_control configure
   ```

3. Discover the plugs. If discovery reports TPAP encryption, have the user enable
   **Me > Settings > Third-Party Compatibility** in Kasa Smart, then rediscover.
   Newer KP125M firmware can advertise TPAP, unsupported by python-kasa 0.13.0.
4. Query the intended plug's state and energy readings.
   A discovery that finds no devices is not evidence that provisioning succeeded.

Credentials and the Python environment live in `~/.local/state/kasa-control/`,
outside the repository. The credentials file is owner-only. `run` injects them
into the child process environment, never the command line. Existing paired
`KASA_USERNAME` and `KASA_PASSWORD` environment variables are also supported.
Do not print the credential file, child environment, or authentication debug logs.
Known device names, last observed addresses, and verification results are stored
in `~/.local/state/kasa-control/devices.json` when available. Read that inventory
before rediscovering; treat recorded state and energy values as historical.

## Commands

```sh
# Confirm local installation and whether credentials are available.
~/.agents/skills/kasa-control/scripts/kasa_control doctor

# Discover devices; select the LAN's broadcast address if needed.
~/.agents/skills/kasa-control/scripts/kasa_control run --discovery-timeout 5 discover list
~/.agents/skills/kasa-control/scripts/kasa_control run --target 192.168.1.255 --discovery-timeout 5 discover list

# Query one known device by the address returned by discovery.
~/.agents/skills/kasa-control/scripts/kasa_control run --host <address> feature state
~/.agents/skills/kasa-control/scripts/kasa_control run --host <address> energy

# Explicit, repeatable power commands.
~/.agents/skills/kasa-control/scripts/kasa_control run --host <address> on
~/.agents/skills/kasa-control/scripts/kasa_control run --host <address> off
```

The upstream command also supports `--alias '<exact device name>'` and `--json`.
DHCP addresses can change; rediscover by name when an address stops responding.
Check `run energy --help` for historical readings; `--erase` deletes history.
For routine power checks, use `feature state`. The upstream `state` command
prints every feature, including Matter pairing credentials on these plugs;
do not include its unfiltered output in logs or conversation.

Before switching a plug, establish which appliance it controls and that the
requested power change covers that appliance. Follow an existing explicit
authorization without asking again. Read back `feature state` after `on` or `off`;
report failure if the requested state cannot be verified. Prefer explicit
`on`/`off` over `toggle` so retries preserve the intended result. Do not use
credential changes, resets, Wi-Fi changes, reboots, or history erasure as
routine connectivity fixes.

## Connectivity

- No devices: confirm provisioning, the LAN interface, broadcast address, and
  that guest-network isolation is not separating the Mac and plugs. Broadcast
  discovery does not cross a normal Tailscale connection.
- Authentication failure: verify credentials locally with `configure`; use the
  same TP-Link account used to provision the plug.
- `UNSUPPORTED ENCRYPTION TPAP`: connectivity is working, but the advertised
  protocol is unsupported. Have the user enable **Me > Settings > Third-Party
  Compatibility** in Kasa Smart, then rediscover. Upstream reports this can help
  on some firmware; do not promise it will work until `state` succeeds. Discovery
  can exit successfully while listing unsupported devices. If compatibility
  mode still leaves TPAP or fails authentication, investigate the exact firmware
  and a supported Matter controller route before replacing the library or
  changing the device's firmware.
- Matter pairing is separate. The FAQ card's QR code opens documentation; a
  device's Matter code is on its casing or in the app. Do not mistake one for
  the other. This skill does not need the Matter pairing code.

Sources: [TP-Link KP125MP2](https://www.tp-link.com/us/home-networking/smart-plug/kp125mp2/v1/),
[python-kasa CLI](https://python-kasa.readthedocs.io/en/latest/cli.html),
[supported devices and local authentication](https://www.home-assistant.io/integrations/tplink/),
[TP-Link compatibility setting](https://www.tp-link.com/us/support/faq/4416/),
[firmware-specific TPAP limitations](https://github.com/python-kasa/python-kasa/blob/master/SUPPORTED.md).

## Passive power recording

Use `record` when the user requests collecting measurements over time. It adds a
macOS LaunchAgent defined by `scripts/power_recorder.py`; collection continues
after this conversation and restarts after a crash or login until its deadline.
The recorder never sends relay commands. It samples aggregate power, voltage,
current, cumulative energy and numeric vendor meter fields, with UTC timestamps
and query durations. Connection errors are separate rows with missing values,
not zeroes. It pins the first verified device MAC, and reconnects by that identity.

```sh
~/.agents/skills/kasa-control/scripts/kasa_control record start --alias NAME --host ADDRESS --hours 48 --interval 2 --note 'User-reported starting device placement; charging state unknown.'
~/.agents/skills/kasa-control/scripts/kasa_control record status --alias NAME
~/.agents/skills/kasa-control/scripts/kasa_control record note --alias NAME --text 'User reports removing the watch at this time.'
~/.agents/skills/kasa-control/scripts/kasa_control record stop --alias NAME
```

Files live under `~/.local/state/kasa-control/recordings/`: one private SQLite
database per recorder name and a private job configuration. New sessions append
to the database. Starting an already-running session preserves its deadline.
The `samples`, `sessions` and `annotations` tables are available for later
analysis. Keep user observations in `annotations`; placement does not prove
active charging, and one observation does not label the whole recording.

An owned `caffeinate` process prevents idle sleep during recording. Lid closure,
network loss and shutdown can still create gaps; preserve them in analysis.
The LaunchAgent stops successfully at the requested deadline rather than
restarting forever. `stop` unloads it and removes its plist while retaining data.
Confirm that successful sample counts increase before saying collection works.
If TPAP blocks the plug, the recorder can retain timed errors and automatically
begin real measurements once Kasa compatibility is enabled; report that gap.
