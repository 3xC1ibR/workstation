# Subscription capacity guard

At login and every ten minutes while the Mac is awake, the workstation queries Ribbon Field
for Codex, Claude, Antigravity and Muse subscription windows. Only a qualifying deadline with ready work and local headroom can generate
a standing-agent message. No recurring model turn runs this check.

## Admission

| Capacity | Time remaining at most | Minimum remaining |
| --- | ---: | ---: |
| Weekly or monthly | 12 hours | 10% |
| Weekly or monthly, final check | 2 hours | 5% |
| Five-hour or Muse current | 45 minutes | 30% |
| Banked reset | 72 hours, 12 hours, 2 hours | 1 unused reset |

Only the nearest applicable stage runs. A missed stage does not generate a catch-up message.
These thresholds are operating defaults in `scripts/guard_subscription_capacity.py`. Each provider
is sampled independently. The guard accepts ready, dated readings observed within ten minutes.
It treats unreadable shared caps as unavailable, keeps the two Antigravity pools separate and
requires more than 15% of longer allowances to remain before considering short windows.
Non-expiring credits and model contribution
breakdowns do not qualify. Banked resets come from
`~/.local/state/token-utilization/banked_resets.json` independently of live quota availability.

The existing heavy-build admission check protects local memory, swap, wired memory and concurrent
workloads. Missing required counters block dispatch. Marshall receives ready unattended work and
pending agent-owned Stoic engineering assignments across Walle. Items queued behind active
work wait until those assignments clear. The guard skips identified holds, blockers, future
reminders and in-flight duplicates. Singleton needs a pending agent-owned assignment to qualify
for HoldCo work. Singleton can take over when Marshall has no ready work.
Both can receive a non-banked stage when each has work, usable capacity is at least 35%, memory is at least
35% free, and allocated swap has at least 2 GiB free with at most 75% used.

The guard resolves current roles on demand with the read-only standing-agent helper. An open
app conversation remains eligible after its provider process ends. Busy, paused, snoozed and
blocked conversations wait for a later check, as do pending user inputs and close requests.
The guard checks host headroom and the active stage again before each submission.
Each recipient gets one combined message
per check and at most one per eligible stage. The recipient must recheck authorization, live limits,
work readiness and host capacity, preserve interactive headroom and finish silently. The guard
itself never spends money, applies resets, edits the inventory or changes the work queues.
A message receipt verifies submission. Actual work completion and reset use require separate
verification against provider usage and inventory.

## Operation

Run the first three commands from the workstation repository with a registered Agent Coord shell.
The fourth command reinstalls and loads the LaunchAgent. The last one inspects its schedule and exit code.

```sh
interpreter=/Users/walle/.pyenv/versions/3.12.7/bin/python3
"$interpreter" -B scripts/guard_subscription_capacity.py --dry-run
"$interpreter" -B scripts/guard_subscription_capacity.py --status
"$interpreter" -B -m unittest discover -s tests -p test_guard_subscription_capacity.py
"$interpreter" -B scripts/install_launch_agent.py com.rquinonez.subscription-capacity
launchctl print "gui/$(id -u)/com.rquinonez.subscription-capacity"
```

The default dry run queries live limits without sending messages or writing guard state.
Status reads the last automatic result. Installation loads the agent and runs one check.
The LaunchAgent registers a dedicated CLI sender, without starting a model conversation.
To stop checks, run `launchctl bootout "gui/$(id -u)/com.rquinonez.subscription-capacity"`.
Remove the installed plist from `~/Library/LaunchAgents` to prevent reload at login.

All operational records live in `~/.local/state/subscription-capacity/`.

- `latest.json` contains the latest decision, provider coverage, available windows, errors and any
  dispatches. Check the timestamp and individual provider status even when the process exits zero.
  An incomplete check means a required source failed and the guard could not establish a normal
  no-work or no-deadline result. Failures in one provider do not prevent use of the others.
- `state.json` holds the last observation per window for 30 days, pending submissions and confirmed
  receipts through 30 days after expiry. Compare the final observed unused percentage with the
  usable percentage (`remaining`), observation age, decision and message IDs. For banked resets
  `remaining` is a count. The last sample can precede the reset, especially when the Mac sleeps.
- `failures.json` retains the last 200 distinct operation and status pairs with timestamps and
  recurrence counts. CLI output, credentials and task text are excluded.

A nonblocking lock serializes automatic checks. State is replaced atomically before and after each
send. After an interruption the guard checks Ribbon Field's durable request receipt before it
can send again. A changed deadline starts a distinct cycle. Claude timestamps within one minute
of the original estimate share an identity to absorb rounding differences. A banked record is
identified by provider, expiry and record ID (or label if there is no ID). A zero quantity
disables a banked record without changing the identity of remaining units. Preserve state across
upgrades. A corrupt state file stops dispatch to prevent replay.
