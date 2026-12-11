# Subscription utilization reporting

The generator reads native provider logs and Ribbon Field without changing them.
It emits Markdown, a Status input, a complete group summary, and pseudonymous
event records. Prompts, responses, account identifiers, and absolute workspace
paths are omitted from the event records.

## Run the report

Python 3.10 or later and the host time-zone database are required. Install
`zstd` on the workstation to read compressed Codex archives. Run on the
machine that retains the provider histories. From an active Ribbon Field
conversation, use the following command to collect live readings and retain
them outside Git.

```sh
uv run --no-project python -B /opt/projects/workstation/scripts/report_subscription_utilization.py \
  --refresh-quota \
  --quota-ledger "$HOME/.local/state/subscription-utilization/quota.jsonl" \
  --output /opt/projects/out/subscription-token-utilization-YYYY-MM-DD
```

Without `--refresh-quota`, the generator reads retained native observations,
Ribbon Field request receipts, and the optional saved ledger. Set `--as-of`
to an offset-aware timestamp to reproduce the period boundaries. Live readings
cannot be recovered after the source expires unless they were saved. Use
`--all-files` to disable the modification-time optimization for imported or
restored histories. The output directory is local and private. Quote the
command arguments if using paths with spaces.

The artifact directory contains:

- `report.md` with weekly, monthly, current provider window, and activity tables.
- `summary.json` with complete aggregates for every period and source coverage.
- `token_records.jsonl.gz` with metered requests and diagnostic system records.
- `activity_records.jsonl.gz` with deduplicated Ribbon Field turn evidence.
- `quota_observations.jsonl.gz` with telemetry source and observation time, including
  rejected limits where no percentage was present.
- `status.json` with the Status presentation. Status keeps versions under the
  stable operation `subscription-utilization`.

The file modification gate uses a two-day safety margin before the earliest
selected period. Period membership uses provider event time. Each output is
written atomically. Run with a fresh output directory if generating multiple
snapshots concurrently.

Ramble's local ledger adds ephemeral Codex calls where the application
explicitly requests a non-retained conversation. These rows carry call-level
counters and funding remains unverified.

## Billing-cycle inputs

Pass `--billing-config /absolute/path/to/billing.json` to report actual cycles
when provider invoices or billing consoles confirm them. Save the input in
private state, outside the public repository. Each provider entry accepts the
active cycle's offset-aware start and end, base recurring fee in USD, and
optional provenance. The example dates and fee are illustrative.

```json
{
  "codex": {
    "start": "2026-11-20T12:00:00-06:00",
    "end": "2026-12-20T12:00:00-06:00",
    "cost": 200,
    "evidence": "Provider invoice billing-period field"
  }
}
```

Additional keys are `claude`, `antigravity`, `muse`, and `kimi`. Update the window when the
provider renews. An absent entry leaves the provider's billing interval unknown.
Change the stated bundle denominator with `--monthly-cost`. The trailing
30-day comparison uses that denominator. To verify separate monthly API credit
grants, obtain balances and grant activity from the applicable billing console.
The current generator measures interactive quota and token value from local
records. Standard API prices have their date and official links in
`scripts/subscription_api_rates.json`. Review rates before adopting the series
as a spending control.

## Proposed reporting schedule

Use one existing Ribbon Field standing agent for this operation. Set a single
weekly recurrence for Monday at **08:15 America/Chicago** and one monthly
recurrence for the first calendar day at **08:15 America/Chicago**. Both run the
same command and produce both report horizons. On a date when both recurrences
apply, the first successful run owns the dated artifact directory and the
second run exits when that directory already has a successful publication
receipt. Use the same Status operation key for every delivery. If the existing
standing agent already has a weekly or monthly operations wake at these times,
add this invocation there and reuse that wake.

On each run:

1. Read any newly confirmed invoice dates and run the generator with its
   existing rate card and persistent quota ledger.
2. Verify the weekly and monthly tables. Compare present and prior published
   observations before deciding whether there is a material change.
3. Preflight the generated Status input and publish once under the stable
   operation key. Save the returned publication receipt alongside the artifact.

```sh
uv run --no-project --python 3.12 python -B /opt/projects/workstation/skills/status/scripts/build_status.py \
  /opt/projects/out/subscription-token-utilization-YYYY-MM-DD/status.json \
  --workspace /opt/projects --provider codex --operation subscription-utilization \
  --output /opt/projects/out/subscription-token-utilization-YYYY-MM-DD/status.html
```

Weekly and monthly reads alone cannot resolve headroom at reset. To establish
a longitudinal series, reuse an existing authorized machine sampler or Ribbon
Field task to invoke the following command hourly and once at about five
minutes before an observed upcoming reset. It polls established read paths
and starts no provider model turn of its own. The Ribbon Field portion assumes
a registered caller and a running app. Its receipts are short-lived. An
unregistered LaunchAgent cannot impersonate that caller. The Antigravity CLI
portion can use its own signed-in CLI credentials. A missed or rejected
observation remains an evidence gap. No recurrence is installed by this change.
The existing one-time Codex watcher reached its trigger in November and has
already stopped. Its log remains supporting historical evidence.

```sh
uv run --no-project python -B /opt/projects/workstation/scripts/report_subscription_utilization.py \
  --refresh-quota --quota-only \
  --quota-ledger "$HOME/.local/state/subscription-utilization/quota.jsonl"
```

## Verify the generator

```sh
cd /opt/projects/workstation
uv run --no-project python -B -m unittest discover -s tests -p test_report_subscription_utilization.py
```

A Codex cumulative counter and its request deltas cover different spans when a
rollout starts before the period, ends after the Ribbon Field sample, or inherits
history. The report records exact reconciliations and keeps request counting
independent of lifetime snapshots. A Claude streaming frame shares a message ID
with other serializations of that provider response. Antigravity's normal and
full transcript exports share trajectory steps. Treat historical quota peaks as
observed lower bounds and any limit rejection as a provider event with its own
timestamp.

## Kimi and Muse coverage

Kimi Code wire 1.5 journals contribute timestamped request counters from
`~/.kimi-code/sessions`, including native children and session-scoped
compaction. Legacy Kimi CLI journals contribute recorded per-step usage from
`~/.kimi/sessions`. Use `--kimi-code` and `--kimi` to select other roots.
Ribbon Field maps native session IDs to project and turn evidence. Its
lifetime Kimi snapshots are excluded from period token counts. The scanner
excludes copied history before a native fork boundary and keeps absent
counters unknown. Legacy records without a model stay unpriced.

K2.7 Code HighSpeed uses Moonshot's published API rate. K2.8 Preview has a
K2.7 Code standard API replacement estimate, identified by `api_rate_basis`
in the event records. The estimate applies the published comparison rate to
the retained counters across all observed context lengths. It is an estimate
of replacement value, and K2.7 Code has a smaller context window.

Muse covers the timestamped completion deltas retained by Ribbon Field.
Cumulative snapshots and child observations do not contribute token counts.
Requests with unpublished or ambiguous model rates remain unpriced. Verified
billing-cycle keys include `codex`, `claude`, `antigravity`, `muse`, and `kimi`.
