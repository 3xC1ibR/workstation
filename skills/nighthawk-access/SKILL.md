---
name: nighthawk-access
description: Identify the household iPad or FONE on the NETGEAR Nighthawk, check its home-network access, and start or restore a timed device pause from Walle.
---

# Nighthawk device access

Use the same command from any agent shell on Walle.

```sh
ctl="$HOME/.agents/skills/nighthawk-access/scripts/nighthawk-access"
"$ctl" summary --if-configured
"$ctl" status ipad
"$ctl" identify fone
"$ctl" pause ipad --minutes 10
"$ctl" restore ipad
```

Run the command for the requested operation. `summary --if-configured` reads the router's attached-device list once and prints both registered devices' home Wi-Fi connection and rule status in Chicago time without MAC or IP addresses (or `status: "unconfigured"` before registration). For a disconnected device, `summary` reports the rule `Blocked` during a skill-owned pause, `Allowed` when Access Control is off, and otherwise `Unknown`. `status` reads the router's complete access list for one device, including offline devices. `identify` also checks whether the registered Tailscale peer answers at the device's current home Wi-Fi address. A successful match saves the household identity locally. An offline saved entry can identify the last known home-network address even when a live match is unavailable.

Use `pause` for a named device and finite duration covered by the user's request or standing policy. A standing policy can delegate the timing decision to the agent. Installation alone grants no standing policy. A pause covers the device's home router connection. The iPhone can use cellular. For blocking an individual domain, use the NextDNS skill when the device uses that profile.

The CLI accepts `ipad` and `fone`. A pause requires the registered device to be connected and allowed, with Access Control already enabled. On first use of an unverified device, the CLI checks its direct Tailscale identity on home Wi-Fi. If its saved address changes, establish the new identity before updating the private registration.

A successful pause returns the verified rule and a restoration deadline. A launchd worker restores that device at expiry and retries if the router is unavailable. Recovery resumes after Walle wakes or the user logs in. Use `restore` to end a skill-owned pause early. After an error, check `status` and use `restore` for a pending pause. The command preserves the router's master switch and the other devices' rules.

For evidence of device reachability, compare Tailscale replies before, during and after a requested test. Router rule read-back and successful internet requests *from the device* answer different questions.

Private registrations, pending restorations and the bounded operations log live under `~/.local/state/nighthawk-access/`. The client reuses Walle's pinned NETGEAR transport and shared router session lock in `/opt/projects/.agent-os/agents/shared/`. The command `install-recovery` registers or verifies the local restore job without changing a router setting.
