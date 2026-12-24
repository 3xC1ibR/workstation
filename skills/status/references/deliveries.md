# Proactive deliveries

A delivery is finished work the user did not request: research, a prepared
decision, a fix on a branch, a plan. It enters the proactive feed of the review
page, where the user chooses when to read it and how to respond. Requested work
is not a delivery; reply where it was requested.

## Publish

```sh
python3 -B <skill-directory>/scripts/publish_delivery.py /absolute/path/delivery.json \
  --document /absolute/path/delivery.md \
  --attach /absolute/path/options.md --attach /absolute/path/REPORT.md \
  --workspace /absolute/project/path --agent stable-agent-name --provider claude \
  --thread-id <ribbon-field-conversation-id>
```

```json
{
  "title": "Ribbon Field CI is green again (draft PR #3)",
  "summary": "Every CI run on main had failed since Oct 28. On the draft PR all three jobs pass; it fixes three bugs, one of which affects travel networks.",
  "work_type": "staff_work",
  "domain": "infra",
  "impact": "high",
  "impact_note": "Unblocks merges on main and fixes travel-network reconnects.",
  "effort_minutes": 5,
  "recommended_default": "Review and merge PR #3, then close Beads agent-coord-dqo3.",
  "decision": {"question": "Merge it, or tell me what to change?", "options": ["Hold: I want changes first"]},
  "reversibility": "reversible",
  "reversibility_note": "Standard git revert on main if anything regresses.",
  "confidence": "high",
  "confidence_basis": "All three CI jobs passed on PR #3 and the travel-network fix was reproduced locally.",
  "category": "Projects",
  "links": [
    {"label": "Pull request #3", "target": "https://github.com/owner/repository/pull/3"},
    {"label": "Work thread", "target": "agentcoord://thread/<conversation-id>"},
    {"label": "Full report", "target": "/absolute/path/REPORT.md"}
  ]
}
```

| Field | Required | Contents |
| --- | --- | --- |
| `title` | yes | Short scan-friendly handle (`Subject: concrete noun or ask`, target ≤10 words, hard limit 14 words; max 300 characters). Never write a multi-clause thesis sentence in `title`. |
| `spine` | no (recommended) | `{what, why, call?}` structured at-a-glance card (each row ≤25 words). `what`: what was built/found; `why`: why it matters; `call`: concrete recommendation or `"FYI — no decision needed"`. |
| `stats` | no | Up to 6 `{label, value}` chips (e.g. `[{"label": "Sessions", "value": "4,099"}]`) so counts stay out of sentences. |
| `plan_diff`, `plan_diffs` | no | One operational change plan or a list of plans, visible from the first version. |
| `changes` | no | Up to 10 strings or `{text, direction}` items shown in the `Since last version` diff block on `v2+` deliveries. |
| `summary` | yes | Crisp fallback summary (target ≤80 words; max 2000 characters). Put evidence and option tables in `--document`. |
| `work_type` | no | `staff_work` (finished, verified, ready for yes/no or merge/deploy), `prototype` (branch/playground/demo to try), `exploratory` (audit/research/findings, optional read), or `standing` (recurring health/ops monitor). Controls review-page grouping. |
| `domain` | no | Fixed set: `income`, `infra`, `research`, `learning`, `life`, or `meta`. Controls review-page domain filter pills. |
| `impact` | no | `high`, `medium`, or `low`. High-impact items rise in priority order and show a subtle header note. |
| `impact_note` | no | Short clause (max 300 characters) explaining why it matters; requires `impact`. |
| `effort_minutes` | no | Whole minutes (`0`–`1440`) of user action time beyond reading. Reading time is auto-computed from the delivery and `--document` to form `total_minutes`. |
| `effort` | no | Optional human string (e.g., `"10 min"`) parsed if `effort_minutes` is omitted. |
| `deadline` | no | ISO 8601 timestamp with timezone when the decision or window expires. |
| `recommended_default` | no | What happens if he chooses **Approve** on the recommended default. One concrete action you are ready to carry out or have prepared for him. Must match `--document` with zero hidden targets. |
| `decision` | no | `question`: the single decision. `options`: up to 6 **distinct** alternatives to `recommended_default` (never duplicate `recommended_default`). |
| `reversibility` | no | `reversible`, `costly`, or `irreversible`. Irreversible deliveries flag `Irreversible` on the review list and withhold one-click hover **Approve** so the reader opens the packet first. |
| `reversibility_note` | no | Short clause (max 300 characters) stating rollback path or cost; requires `reversibility`. |
| `confidence` | no | `high`, `moderate`, or `low`: quality of evidence and analysis, separate from outcome probability. |
| `confidence_basis` | no | Short clause (max 300 characters) naming what was verified vs. inferred; requires `confidence`. |
| `category` | no | Legacy short label such as People, Money, Health, Learning, Travel, Projects, Tools (prefer `domain`). |
| `links` | no | Up to 20 `{label, target}`. Targets are `http(s)` addresses, `agentcoord://` links, or absolute file paths. |
| `thread` | no | `agentcoord://thread/<id>`: the conversation that receives Approve, Done and Reply, and that **Conversation** opens. Defaults to `--thread-id`, which defaults to the publishing conversation. |
| `created_at` | no | When the work was finished, ISO 8601 with a timezone. Defaults to the publication time. |

Unknown fields are errors. `--document` is the full write-up in Markdown; it is
retained and shown on the delivery's page, so it is readable from a phone.
`--attach` retains up to 12 text files of at most 2 MB each (Markdown, text,
JSON, CSV, logs, code, patches). A relative link in the document to an
attachment's file name, such as `[options](options.md)`, opens the retained
copy, and so does a link target whose file name matches an attachment. Other
file paths are shown as text with a Copy path control, because they exist only
on the Mac. Images and binary files are not retained; link to them.

The command prints
`{"delivery": "<id>", "series": "<id>", "version_number": 1, "url": "...", "local_url": "..."}`.
`url` is present, and comes first, when the service has a recorded tailnet
address: give the user that link, because it opens on every device. `local_url`
opens only on the Mac and is the fallback. Publishing
the same delivery again returns the same identifier. Each published version is
immutable.

Write for a reader scanning in under a minute: lead with **what it is and why
it matters in plain English** before naming internal codenames or presenting
options. Match the shape to the work:

- **Decision-bearing delivery (`work_type: "staff_work"`)** (a PR to merge,
  spend to approve, infra/schedule to change): state `recommended_default` as
  one concrete action within your authority, ask at most one `decision` with
  distinct alternatives, and include both `reversibility` and `confidence` with
  their basis.
- **Exploratory prototype, R&D sprint, or research showcase
  (`work_type: "prototype"` or `"exploratory"`)**: omit `decision` ceremony (and
  omit `recommended_default` unless there is one obvious next step). Lead
  `--document` with what the 1–2 strongest results physically do and show the
  demo or evidence first; move secondary prototypes and brainstorm matrices to
  `--attach` or a bottom appendix. Never open `--document` with an options table
  before explaining what the things are.

`publish_delivery.py` runs `scripts/report_checks.py` **before** publishing.
Mechanical defects (hard summary cap >95 words, `decision` without
`recommended_default`, duplicate options, missing `reversibility`/`confidence`
when asking for a decision, raw IDs in headers, chat-reply residue, unexplained
targets) exit non-zero without publishing unless `--force` is passed. Use
`--check` to run checks without publishing.

`--interactive /absolute/path/file.html` or `--embed /path/` adds one
interactive document, shown inside the delivery's page under the response
controls: a plan to adjust, a picker, a calculator, a timeline, data to
explore. Use the Markdown write-up for simple content. See
[interactive-documents.md](interactive-documents.md).

## Operational change plans

When proposing or reporting a schedule, rule, budget or service configuration change, use `plan_diff` for one plan or `plan_diffs` for several. The card summarizes the action counts. The delivery page shows each target, its states and its effect above the response. Use the decision fields when the user needs to approve the work.

```json
{
  "title": "Nightly budget limit",
  "summary": "The proposed limit covers one additional backup retry.",
  "plan_diff": {
    "changes": [{
      "action": "modify", "target": "Nightly spending limit",
      "summary": "Raise the nightly limit to $10 so a failed backup can retry once.",
      "current": "$8", "proposed": "$10",
      "effect": "A failed backup can retry once within the nightly budget."
    }]
  }
}
```

The [shared plan schema](report-format.md#operational-change-plans) defines all five actions and their required states. The user can skip, edit, annotate and add rows on the page; read them as `plan_edits` ([format](report-format.md#the-users-edits-to-a-plan)).

## Versions

A delivery can live: a plan that is revised, a draft that is corrected, a
result that is updated. Publish the revision as a **new version of the same
delivery**, so the page keeps one row and his responses stay with it.

```sh
python3 -B <skill-directory>/scripts/publish_delivery.py delivery.json --key thanksgiving-plan ...
python3 -B <skill-directory>/scripts/publish_delivery.py delivery.json --replaces <delivery-id> ...
```

- `--key <stable-key>` (1 to 80 lowercase letters, digits, and single hyphens,
  the rule for operation keys) makes every delivery published with that key a
  version of one delivery, from any workspace or conversation. Choose it when
  you publish the first version of work you expect to revise.
- `--replaces <delivery-id>` publishes a new version of an existing delivery
  that has no key. Name any of its versions.
- Without either flag a delivery is the only version of itself, as before.
  The two flags exclude each other.

Versions of one delivery share a **series** identifier: a hash of the key, or
the first version's identifier for `--replaces`.

| Address | Shows |
| --- | --- |
| `<page>/deliveries/<series>` | The latest version, always. For a `--replaces` series this is the address the first version was given, so a link sent earlier now opens the delivery as it stands. |
| `<page>/deliveries/<latest-version-id>` | The latest version. |
| `<page>/deliveries/<series>?version=<version-id>` | That version, with the earlier-version notice when it is not the latest. The version menu uses this address. |
| `<page>/deliveries/<earlier-version-id>` | That version, when the identifier is not also a series identifier. |

`read_responses.py --delivery` follows the same rule: a series identifier
selects the delivery and reports its latest version. Publishing content
identical to the latest version returns that version and adds nothing.

What he sees: one row for the delivery with its latest version. The delivery
page shows the latest version, a version menu, and an "earlier version" notice
on older ones. When a new version arrives after he responded, the page states
which version his response was given on ("You responded to version 1; this is
version 2") with **Reopen** still available. The delivery returns to Triage
only when the new version asks something the answered version did not, or
when he had replied and was waiting for it. A response is always given on the
latest version and is validated against that version's default and options.

Publish a new version when the same piece of work changed: a correction, new
information, or the plan revised after his response. Publish a new delivery
when it is different work or a different decision. Do not publish a version to
repeat a proposal he dismissed. His earlier acceptance covers the version he
accepted, not the next one: read `response.version` and act only on what he
accepted.

## His responses

| Response | How | Recorded as |
| --- | --- | --- |
| Read | Opening the delivery | `read_at` (first opening) and the version read |
| Approve | **Approve** accepts `recommended_default` or the option he chose, with an optional note. Sent to `thread`. | `response.type` `accepted`, `response.choice` `recommended_default` or the option text |
| Reply | **Reply** sends his words to `thread`; the delivery waits for the agent | `response.type` `waiting`, his words in `response.note` |
| Not now | **Not now** defers the delivery to a date he picks. Not sent. | `response.type` `snoozed`, `response.snooze_until` |
| Close | **Close** with a reason: Noted, Already handled, Don't want this, No longer relevant. Not sent. | `response.type` `absorbed` with `response.reason` `noted`, `handled` or `obsolete`; or `dismissed` with `reason` `unwanted` |
| Like, Dislike | A rating of the write-up, with an optional reason. Never a response. | `rating` `{value, note, at, version}` |
| Save | Keeps the delivery in the Saved view | `saved_at` |
| Conversation | Opens `thread` in Ribbon Field | `discussed_at` |
| Reopen | **Reopen** or Undo | `response` returns to null |

A delivery that asks nothing (no `decision` and no `recommended_default`)
offers Reply, Like, Dislike and Save, and reading it clears it. `response.ask`
is a fingerprint of what the delivery asked when he responded: the response
stands on later versions while they ask the same thing, and the delivery
returns to him when a version asks something else. `response.notified_at` is
set once the page delivered an Approve or Reply to `thread`. Older deliveries
may carry `answered` (a written resolution) or `later` (a deferral with no
date).

Responses belong to the delivery, across its versions. `response` and every
`history` event record the `version` they were given on, with the time.

```sh
python3 -B <skill-directory>/scripts/read_responses.py --delivery <id>
python3 -B <skill-directory>/scripts/read_responses.py --deliveries \
  --agent stable-agent-name --since 2026-11-22T15:00:00Z
```

`--delivery` accepts a version identifier or a series identifier.
`--workspace`, `--provider`, and `--thread-id` further restrict the origin.
`--since` selects deliveries with any response, or any state saved by an
interactive document, after that time; it does not consume or acknowledge
anything. No service is needed. A delivery with several versions is one
record, describing its latest version. Output:

```json
{
  "deliveries": [{
    "id": "<id>", "title": "...", "origin": {"workspace": "...", "agent": "...", "provider": "...", "thread_id": "...", "host": "..."},
    "received_at": "2026-11-22T15:21:00+00:00", "status": "accepted",
    "read_at": "2026-11-22T16:02:10+00:00",
    "response": {"type": "accepted", "choice": "recommended_default", "note": "After Tuesday", "at": "2026-11-22T16:03:41+00:00", "version": "<version-id>"},
    "discussed_at": null,
    "history": [{"action": "read", "at": "...", "version": "<version-id>"},
                {"action": "accept", "choice": "recommended_default", "note": "After Tuesday", "at": "...", "version": "<version-id>"}],
    "recommended_default": "...", "decision": {"question": "...", "options": ["..."]},
    "key": "thanksgiving-plan", "series": "<series-id>", "version": "<latest-version-id>", "version_count": 2,
    "interactive": {"kind": "document", "address": null},
    "document_state": {"state": {"guests": 12}, "saved_at": "2026-11-22T16:03:20+00:00", "revision": 3, "version": "<version-id>"}
  }],
  "unreadable": 0
}
```

`status` is `new`, `read`, `accepted`, or `dismissed`. Each record also has
`place` (see [review-page.md](review-page.md)), `asks`, `rating`, `saved_at`
and `withdrawn`. `id` and `version` are
the latest version; `key` is null without `--key`; `response.version` differs
from `version` when he responded before the latest version arrived.
`recommended_default` and `decision` are the latest version's.
`interactive` and `document_state` are null without an interactive document.
`document_state` is what that document saved, such as selections or a draft;
it is never a response or an approval. Read responses on the
next wake before proposing more work. An acceptance approves exactly the chosen
default or option, with the note as a condition. Approve, Done and Reply are
sent to `thread` as a message when the page can reach Ribbon Field; Not now and
Close are not, so read them here. Act on a response within your existing
authorization. A dismissal is his decision: do not publish the same proposal
again.

## Verify pending work

```sh
python3 -B <skill-directory>/scripts/verify_pending_deliveries.py --all-agents --check-stoic --format json
python3 -B <skill-directory>/scripts/verify_pending_deliveries.py --agent stable-agent-name --format markdown
```

`read_responses.py --deliveries --since` selects recent response activity. Use
the verifier for the pending inventory, including deliveries that have never
been opened. It uses the latest version in each series and the same pending
places as the review page (`needs_response` and `unread_report`). An explicit
`--workspace` restricts the inventory to that exact origin path.

The verifier reads GitHub pull requests and local Git refs and reports the
observed source and exact revisions. An open pull request can have a
patch-equivalent change on local `main`. Shared file paths indicate a change
to review. The verifier also checks explicit deadlines and dated windows
in calendar card titles or in a Markdown `Window:` field. A past range in
another title calls for review because it may describe the evidence period.
Date-only windows end at local midnight in `--timezone` (default `America/Chicago`). The default age threshold
is 14 days without a standing response. Age calls for a review.

Optional Stoic checks use the installed Stoic Lite client to read explicit
project links or `Stoic project: <exact name>` fields. The HoldCo title prefix
also resolves to its Stoic project. If an operational decision has its own
source, supply `--project-state-file` with an array of records containing
`project` (exact name), `status`, `effective_at` (timezone-aware), and
`source` (evidence citation). An optional `id` matches an explicit project link.
Supply a later dated declaration to record a change to the operational
decision. Both the Stoic status and the operational evidence are retained in
the output when available.

Use `--delivery <exact-version-id>` to replay an immutable record, even
when it is closed or has newer versions. Repeat the flag for more than
one record. `--as-of` fixes the deadline and age clock. Git, GitHub, and
Stoic probes report observations at execution time. The verifier performs
no Status or project writes. Failed probes appear in the output and in
`~/.local/state/agent-status/pending-truth-failures.jsonl`. An unreadable
record or a failed probe produces exit status 2 with the available inventory
and evidence. A reported action is advice for the caller.
