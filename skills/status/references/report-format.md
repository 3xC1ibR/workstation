# Report document

`scripts/build_status.py` reads UTF-8 JSON and emits self-contained HTML with the
Python standard library. This is a presentation format, not a questionnaire.
Each build is one version of its operation's living report; see
[review-page.md](review-page.md) for operation identity and `--operation`.

Required: `title` (≤10-word handle, hard limit 14 words), `subject`, `generated_at` (ISO 8601 with timezone), `summary`.
Optional `spine` (`{what, why, call?}`) and `stats` (`[{label, value}]`) provide the structured ~55w Spine card at the top of Triage, Brief, and the report page.
Optional `timezone` defaults to `UTC` and accepts an IANA name.

### Classification and timing (optional, recommended)

| Field | Contents |
| --- | --- |
| `posture` | `operation` (default: controls/tasks above narrative for running efforts) or `brief` (`build_status.py --brief`: overview and `links` first, unfolded written context & options next, single decision at the end). |
| `work_type` | `staff_work` (finished, verified, ready for yes/no or merge/deploy), `prototype` (branch/playground/demo to try), `exploratory` (audit/research/findings, optional read), or `standing` (recurring health/ops monitor; default for living operation pulses). |
| `domain` | Fixed set: `income` (HoldCo/consulting), `infra` (Ribbon Field/Stoic/workstation), `research` (math/empirical labs), `learning` (Mandarin/study), `life` (Chicago/personal), `meta` (proactive/workflow). |
| `impact` | `high`, `medium`, or `low`. |
| `impact_note` | Short clause (max 300 characters) explaining why it matters; requires `impact`. |
| `effort_minutes` | Whole minutes (`0`–`1440`) of user action time beyond reading. Reading time is auto-computed from the report text; if omitted, effort is summed from `needs_you`/`decisions` effort fields. |
| `deadline` | ISO 8601 timestamp with timezone; if omitted, inferred from the earliest `due` in `needs_you`/`decisions`. |

Collections:

| Field | Contents |
| --- | --- |
| `links` | Primary `{label, location}` records rendered as a clickable link bar directly beneath the opening summary (external `https://` URLs or `/reader` document links; local filesystem paths are rejected by `report_checks.py`). |
| `notices` | Visible, priority-ordered `{title, text}` records for material real-world exceptions (never internal agent self-audit receipts). |
| `metrics` | `{label, value, detail?, source?, observed_at?, freshness_minutes?, current?, target?, better?, series?}`. `value` is display text or null (Unknown). `current` and `target` are numbers: with both, a bar toward the target is drawn. `better` is `higher` or `lower` and colours the change since the last version. `series` is `[[timestamp, number], ...]` for a small trend line; without it, `current` values from earlier versions with the same `label` draw the trend. |
| `actions` | `{action, owner, reason?, status?, source?}`. Distinguish planned, recommended, blocked, etc. in `status`. |
| `sections` | `{title, text?, columns?, rows?, plan_diff?, plan_diffs?, source?, observed_at?, freshness_minutes?, collapsed?}`. Arbitrary narrative and optional tables; rows are lists of text cells matching columns. Markdown `[label](https://...)` links in `text` and `rows` render as clickable links. |
| `sources` | `{label, location, observed_at?}`. Use `https://` URLs (including `publish-document` `/reader` links) so every source opens on a phone; local filesystem paths are blocked by `report_checks.py`. |
| `response_fields` | Agent-defined user questions: `{id, label, type, help?, required?, options?}`. See [responses.md](responses.md) for field types, saving, and agent retrieval. |


## Visual blocks

Optional, and rendered in this order: the header's state (with optional
confidence); after the summary, `plan_diffs`, then `needs_you`, `decisions`, and `changes`,
then `notices`; after the opening, `phases`, `timeline`, `workstreams`,
`charts`, then response fields, actions, sections, sources. Read
[decision-packet.md](decision-packet.md) and [briefing.md](briefing.md) for
when to use each. Timestamps are ISO 8601 with a timezone and are shown in
`timezone`.

| Field | Contents |
| --- | --- |
| `state` | `{level, label?, confidence?, confidence_basis?}`. `level`: `on_track`, `at_risk`, `off_track`, `blocked`, `paused`, `done`. Shown as a coloured word under the title and on the review list's row. `label`: the reason, under 12 words. `confidence`: `high`, `moderate`, or `low` (evidence quality, separate from outcome probability), with optional `confidence_basis`. |
| `decisions` | `{question, recommendation, why, reversibility?, reversibility_note?, confidence?, confidence_basis?, due?, effort?, unblocks?, ask?, link?, options?, assumptions?, if_wrong?}`: choices waiting on the reader. `reversibility`: `reversible`, `costly`, or `irreversible`. `confidence`: `high`, `moderate`, or `low`. `options`: 2 to 6 `{label, recommended?, summary?, upside?, downside?}` (at most one `recommended: true`). `assumptions`: 1 to 8 strings. The review list counts these on the row. |
| `needs_you` | `{action, effort?, due?, unblocks?, link?, ask?}`: pure execution tasks only the reader can do (put choices in `decisions`). `due` is a timestamp (past due shows "Overdue since"); `ask` is the number of the Ribbon Field ask that carries this entry (also on `decisions`): he answers it in that ask, and the review page counts the question once, as the ask; `link` is a web address, an `agentcoord://` link, or a path. The review list counts these on the row. |
| `changes` | `{text, direction?}`. `direction`: `better`, `worse`, `new` (default), `resolved`, `unchanged`. Headed "Since the last version" with the previous version's time. |
| `phases` | `{name, state, start?, end?, detail?}`. `state`: `done`, `active`, `upcoming`, `blocked`, `skipped`. A row of steps; a column past five steps and on phones. |
| `timeline` | `{at, title, end?, detail?, kind?, owner?}`. `kind`: `event` (default), `scheduled`, `deadline`, `milestone`. `end` makes a span. Drawn as an axis with the present marked, then a list with a "Now" rule; more than eight past events fold all but the last four. |
| `timeline_window` | `{start, end, label?}`: the axis range, such as a 24-hour campaign. Without it the axis spans the events and the present. |
| `workstreams` | `{name, state, now, owner?, next?, blocker?, link?}`. `state` uses the `state` levels. |
| `charts` | `{title, kind, series, unit?, y_label?, target?, target_label?, note?, source?, observed_at?, freshness_minutes?}`. `kind`: `line` (x values all timestamps or all numbers) or `bar` (x values are category labels). `series`: 1 to 4 `{name, points: [[x, y], ...]}`; `y` is a number or null (a gap, never zero). `target` draws a dashed rule. `unit` `$`, `€`, `£` prefix the value; others follow it. Every chart carries its data in a "Data" disclosure; points show their value on hover. |

Charts are ink only: series are told apart by dashes and a legend, because
colour on this page means state. The renderer needs no script, so blocks work
in the portable file and on the page alike.

Content is escaped plain text; use `\n` for paragraph breaks. Unknown fields
produce an error, not silent loss. Put additional subject matter in a section,
notice, or summary. This structural format is **never a reason to omit information**.

When the content is better explored than read (a timeline, a comparison to
filter, a calculator), add one interactive document to the version with
`build_status.py --interactive /absolute/path/file.html` or `--embed /path/`.
The page shows it inside the report, after the assessment, metrics, and
response fields. The structured report stays the record: keep the assessment,
notices, and actions in the JSON. See
[interactive-documents.md](interactive-documents.md).

Retain sources and observation times where available. `freshness_minutes` marks
old data "Stale" relative to generation time, or
"Observation time unknown" without a timestamp. Fresh snapshots may contain old events: use the snapshot's
time for freshness and the event time in the value or detail. The file does not
refresh its observations; response fields retrieve and save answers separately.
The report header states when observations were assembled.

Illustrative example, not operational data:

```json
{
  "title": "Release status",
  "subject": "release-owner / service-a",
  "generated_at": "2026-10-29T05:00:00Z",
  "summary": "Staging checks passed. Production release awaits review.",
  "notices": [{
    "title": "Additional finding",
    "text": "The larger tenant needs a longer migration window. Review it before release."
  }],
  "metrics": [{
    "label": "Staging checks", "value": "18 / 18 passed",
    "source": "CI receipt 123", "observed_at": "2026-10-29T04:55:00Z",
    "freshness_minutes": 30
  }],
  "actions": [{
    "action": "Review the migration window", "owner": "release-owner",
    "status": "recommended", "reason": "Large-tenant timing changes the plan."
  }],
  "sections": [{
    "title": "Validation evidence", "collapsed": true,
    "columns": ["Environment", "Result"], "rows": [["Staging", "Passed"]]
  }]
}
```

## Operational change plans

Use top-level `plan_diffs` for operational, configuration, or execution-plan changes the user should see and be able to toggle (`Include`) or `Edit` before responding. Inside a section, use a single `plan_diff` object or a `plan_diffs` list. A plan can be the entire content of a section. Use `changes` at the report root for developments since the previous published version. Never put unpublished internal draft diffs (`draft v1 to v2`, what a reviewer changed before publication) or non-executable informational tables inside `plan_diffs`: if unchecking `Include` on a row does not skip a real-world change or workstream, it does not belong in `plan_diffs`.

```json
{
  "plan_diffs": [{
    "title": "Overnight coverage",
    "changes": [{
      "action": "replace",
      "target": "Nightly review trigger",
      "summary": "Start the nightly review when the backup finishes, not on a 15-minute timer.",
      "scope": "Operations agent",
      "current": "Wake every 15 minutes",
      "proposed": "Wake when the backup finishes",
      "effect": "The review starts as soon as backup results are available."
    }]
  }]
}
```

Each plan has optional `title` and `summary` text and a nonempty `changes` list. Every row requires an `action` and a short `target`. Give every row that changes something a `summary`: one plain line of 20 words or fewer saying what changes and what it means for the user, written so he can keep or skip the row from that line alone ("Serve previews from CloudFront instead of S3 to cut transfer charges"). Name in it any condition, cost or loss that would change his decision ("needs administrator access"), because the rest is a tap away. The page leads each row with it and keeps the full states one tap away; the checks flag a changing row without one. Optional `scope`, `owner` and one-sentence `effect` give context. Use readable names in every field and place raw identifiers in the evidence. The page counts the rows by action.

| Action | Required state |
| --- | --- |
| `add` | `proposed` |
| `modify`, `replace` | `current` and `proposed` |
| `remove` | `current` |
| `unchanged` | Both optional |

Use `modify` when a target keeps its identity and a setting changes. Use `replace` when one rule, service or mechanism takes the place of another.

### The user's edits to a plan

On the served page the user can skip a row, change its target or proposed
state, write a note on it, and add a change of his own. Only the latest version
is editable. Edits are saved as he makes them, never change the version, and are
not an approval. They reach you two ways:

- His next Approve, Done or Reply message lists them under "Plan changes he made on the page".
- `read_responses.py` returns `plan_edits` on the report or delivery (null when he edited nothing):

```json
"plan_edits": {
  "version": "<version-id>", "revision": 2, "saved_at": "2026-12-10T22:10:00+00:00",
  "plans": [{"location": "plan_diffs[0]", "title": "Overnight schedule", "edited": true, "changes": [
    {"index": 1, "author": "agent", "action": "modify", "target": "Review start", "current": "02:00",
     "proposed": "03:00", "original": {"proposed": "02:30"}, "included": true, "note": "Backups ran late twice."},
    {"index": 3, "author": "agent", "action": "remove", "target": "Hourly disk scan", "current": "Every hour", "included": false},
    {"index": null, "author": "user", "action": "add", "id": "k3x9", "target": "Wake log summary",
     "proposed": "One line in the morning report", "included": true}
  ]}],
  "summary": ["Changed Review start: 02:30 → 03:00", "Skipped: Hourly disk scan", "Added: Wake log summary → One line in the morning report"]
}
```

Carry out the plan as he left it: skip rows with `included: false`, use his
`target` and `proposed` where `original` shows he changed them, and treat his
added changes and notes as instructions. Publish a new version when the plan
itself changes; his edits stay with the version he made them on.
