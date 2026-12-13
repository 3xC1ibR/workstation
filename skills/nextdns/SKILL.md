---
name: nextdns
description: Read NextDNS DNS query logs and manage individual blocked domains through the official API. Use when the user asks to inspect their NextDNS activity or block or unblock a site.
---

# NextDNS

Use the bundled Node.js client. It has no external dependencies. Credentials and
selected-profile configuration live outside this public repository.

```sh
node ~/.agents/skills/nextdns/scripts/nextdns.mjs profiles
node ~/.agents/skills/nextdns/scripts/nextdns.mjs configure --profile PROFILE_ID
node ~/.agents/skills/nextdns/scripts/nextdns.mjs logs --from=-1h --limit 100
node ~/.agents/skills/nextdns/scripts/nextdns.mjs logs --search example.com --status blocked
node ~/.agents/skills/nextdns/scripts/nextdns.mjs denylist
node ~/.agents/skills/nextdns/scripts/nextdns.mjs block example.com
node ~/.agents/skills/nextdns/scripts/nextdns.mjs unblock example.com
```

## Access

The default API key file is `/opt/projects/secrets/nextdns_api_key`, owned by the
current user with mode `0600`. Override its path with `--key-file PATH`.
Find the existing key in the API section of
[the account page](https://my.nextdns.io/account) after the user-authorized login.
Never put the key in a command argument, source file, chat, or report. Account
credentials can cover multiple profiles; selecting a profile in this client is
an operational limit, not a server-enforced credential scope.

List profiles, identify the one used by the intended device, then configure it.
When more than one profile is plausible, ask which device/profile to target.
`--profile ID` overrides the saved selection for one command.

## Operation

- Read logs only for the task at hand. DNS requests include background activity;
  they do not establish that the user visited a page or spent time on a site.
- Log results include the API pagination cursor. Use `--cursor VALUE` with the
  same filters for the next page. `--device ID` selects one identified device;
  omit it to read the selected profile's activity.
- An active Denylist entry applies to a domain and every subdomain, on every
  device using that profile. Block only the site the user requested or a domain
  covered by an explicit standing instruction. Setting up access does not
  authorize autonomous selection of sites to block.
- The client changes one Denylist entry and reads it back. It refuses to report
  a complete block when an active Allowlist entry overlaps. Resolve that
  conflict with the user instead of silently removing an Allowlist entry.
- `unblock` disables the selected Denylist entry; other filtering rules can
  still block the site. It does not add an Allowlist override.
- Preserve the existing iPhone network exclusion for the user's Tailscale
  domain. This integration does not need phone DNS or tailnet DNS changes.
- Preserve logging and retention preferences. If logs are disabled, report
  that rather than enabling retention as an incidental step.

Configuration, bounded failure logs, and mutation receipts are in
`~/.local/state/nextdns/`. Do not add them to Git. A failed mutation can have
reached the server: inspect the entry before repeating it. The client performs
no automatic retries.

Official references: [authentication](https://docs.nextdns.io/api-reference/quickstart),
[query logs](https://docs.nextdns.io/api-reference/logs/list),
[domain lists](https://docs.nextdns.io/api-reference/profiles/domain-lists).
