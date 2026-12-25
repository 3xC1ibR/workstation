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
node ~/.agents/skills/nextdns/scripts/nextdns.mjs summary --if-configured --from=-45m --limit 500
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
- `summary` reads the last 45 minutes by default and uses the NextDNS filtered
  log view, which groups closely repeated queries. Optional `--from`, `--to`,
  `--limit` and `--device` select the sample. It reads at most two pages within
  a shared seven-second request budget. `more_rows_available` signals that the
  API had more records. The report groups commonly related domains by service,
  counts background infrastructure separately, and includes up to 25 domains
  for each of the 24 highest-activity devices. Times use the Chicago clock.
- `active_minutes` counts distinct clock minutes with logged queries.
  `recent_consecutive_active_minutes` counts consecutive occupied minutes
  ending at the service's last query. Isolated lookups can be background app
  refresh. Sustained queries support an inference of device use alongside
  other activity evidence. DNS cannot establish viewing time, and an empty or
  incomplete sample cannot establish inactivity.
- For unattended collection, `summary --if-configured` returns
  `status: "unconfigured"` without recording a failure while the key file or
  selected profile is missing. Once configured, API and response failures
  return a failure exit code and enter the local failure log.
- An active Denylist entry applies to a domain and every subdomain, on every
  device using that profile. Block only the site the user requested or a domain
  covered by an explicit standing instruction. Setting up access does not
  authorize autonomous selection of sites to block.
- The client changes one Denylist entry and reads it back. It refuses to report
  a complete block when an active Allowlist entry overlaps. Resolve that
  conflict with the user instead of silently removing an Allowlist entry.
- `unblock` disables the selected Denylist entry; other filtering rules can
  still block the site. It does not add an Allowlist override.
- Verify enforcement through the selected profile's DNS endpoint and fresh
  query logs. With Block Page enabled, a blocked lookup can return a CNAME to
  `blockpage.nextdns.io` and a nonzero IP address. Do not require NXDOMAIN or
  `0.0.0.0` as the only evidence of blocking. A temporary test must restore its
  original Denylist state, including removing a test entry that was absent.
- Preserve the existing iPhone network exclusion for the user's Tailscale
  domain. This integration does not need phone DNS or tailnet DNS changes.
- Preserve logging and retention preferences. If logs are disabled, report
  that rather than enabling retention as an incidental step.

Configuration, bounded failure logs, and mutation receipts are in
`~/.local/state/nextdns/`. Do not add them to Git. A failed mutation can have
reached the server: inspect the entry before repeating it. The client repeats a
read once after a connection failure and never repeats a write. Failure records
name the `cause`, such as `TimeoutError` or `ECONNRESET`.

Official references: [authentication](https://docs.nextdns.io/api-reference/quickstart),
[query logs](https://docs.nextdns.io/api-reference/logs/list),
[domain lists](https://docs.nextdns.io/api-reference/profiles/domain-lists).
