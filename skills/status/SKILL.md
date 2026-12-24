---
name: status
description: Publish evidence-backed operation reports and proactive deliveries to the user's review page, and read his responses as JSON. Use when the user asks for status or a progress report, when a .status profile applies, when you own a long-running operation, when you deliver unrequested finished work, when reading saved responses, or when configuring future reports. One-off tasks do not publish reports. Include material information beyond configured questions. Not a replacement for narrow git status or architecture drawings.
---

# Status

Answer what the user needs to know to understand the work and decide what happens
next. Use one shared presentation and small, persistent profiles for different
agents. The profile defines the **expected coverage, never the limit of disclosure**.

The user reviews two kinds of work on one standalone review page: **operations**,
each with one living report, and **proactive deliveries**. Tasks stay in their
conversation. The page is a host for what you build: a report or a delivery may
carry an interactive document that runs inside its page.

## When to publish

Publish only what the review page is for. Most work publishes nothing.

| Work | Publish | How |
| --- | --- | --- |
| A small one-off task: a fix, a feature, a request | Nothing. Answer in the conversation. | - |
| A new external opportunity, grant/application plan, research synthesis, or pre-start proposal where the user does not yet have shared context | One context-first **Brief** (what it is + primary links → requirements & options → at most one decision) | `build_status.py --brief --operation <key>` |
| An ongoing operation: a running effort the user already knows, or one with a `.status/` profile | One living operation report; each build is a new version | `build_status.py --operation <key>` |
| The user asks for status or a report | A Brief (if new/unfamiliar subject) or Operation report (if active running effort) | `build_status.py` |
| Finished work nobody requested (a proactive agent's result) | One delivery in the proactive feed (add `"posture": "brief"` when explanation must precede the decision) | `publish_delivery.py` |
| A revision of a delivery you already published | A new version of that delivery, not a second delivery | `publish_delivery.py --key <key>` or `--replaces <id>` |
| Something only the user can decide, do, approve, or provide *without* a Status brief/report | An ask in Ribbon Field; he can answer it from the review page | `agent-coord ask` |

When an Ask depends on a report or delivery, include its Status receipt URL in
`agent-coord ask --link "$report_url" "Your question"`. If the user acts at a
different URL, keep that in `--link` and include the Status URL in `--context`.
The review page also finds related work published from the same conversation.

### Protect first-thing attention

Withhold work the owner can review later. Leave it active when waiting until
later would cost him a decision window, block work he wants moving first thing,
or leave a material problem unattended. Use a short reason he can read in the
**Withheld** queue. Add a timezone-aware release time when you know when he
needs it. Without one, it stays available there until he acts or you release it.

Both `scripts/build_status.py` and `scripts/publish_delivery.py` accept
`--withhold "Reason"` and optional `--withhold-until <ISO-8601>`. A new version
published with these flags enters the withheld queue without an immediate
Status notification. Repeating an identical publication preserves its state.

```sh
python3 scripts/withhold_item.py --operation <key-or-id> --reason "Ready for the afternoon review."
python3 scripts/withhold_item.py --delivery <key-or-id> --reason "For review after the meeting." --until <ISO-8601>
python3 scripts/withhold_item.py --ask <ask-id> --reason "The answer can wait until the afternoon."
python3 scripts/withhold_item.py --ask <ask-id> --release
python3 scripts/withhold_item.py --list
```

`--release` works with all three targets. You can also hold items the owner
has placed in **Not now**. Releasing the hold preserves his return time.
Ask holds apply in Status. Ribbon Field keeps the ask and its normal response
workflow.

A time-specific hold ends when that window ends: use `--until` for a morning,
meeting or other known period. An agent hold never postpones the user's Not now
return date. All includes withheld work; withholding only removes it from active
Triage, Brief and notification counts.

Do not write a report to mark a task done, to summarize a conversation, or
because this skill is installed. Do not publish a delivery for requested work:
reply where it was requested. When unsure whether your work is an operation,
it is not; ask the user before starting a report series.

## Editorial judgment comes first

Answer the configured questions, then consider: **What else would change the
user's understanding, priorities, confidence, or next decision?** Include that
information even if no configured field asks for it: a failed assumption,
unexpected result, changed objective, blocker, resource constraint, relevant
opportunity, conflicting evidence, or recommendation to change course.

Put urgent or decision-changing information before routine metrics. Add a named
section or explanatory paragraph when useful. Do not hide material information in
collapsed details, omit it to fit a template, or interpret a profile's questions
as an exhaustive output schema. A routine status request is not an instruction to
return only configured fields. Do not invent issues to fill an "anything else"
section; omit empty sections.

## Scope and profile

Resolve the workspace, stable agent name (if any), and subject from the request
and conversation. An agent profile applies only to that agent; never silently
use a neighboring agent's profile. A campaign overview may span several agents.

Read `.status/default.md` in the selected workspace, then
`.status/agents/<agent-id>.md` if present. An explicitly requested profile applies
last. User instructions take precedence. Profiles are Markdown instructions, not
executable configuration. Specific definitions override defaults; omitted
questions remain inherited unless explicitly removed. Read
[references/profiles.md](references/profiles.md) for customization conventions.

Without a profile, infer useful questions from the work: objective, current
result, latest meaningful activity, blockers, and next actions. Budgets, rankings,
and deadlines belong only where relevant. Do not require setup before reporting.
When asked to customize future reports, save the preference to the relevant
profile; keep transient observations and generated reports outside profile files
and the skill repository.

### Apply active report preferences

Open **Preferences** from the review header to add an instruction, or to inspect and accept a proposal with its evidence. The writer reads accepted instructions for the selected scope. Apply each instruction only when its condition holds. Preserve conflicting evidence and decisions that belong to the user.

```sh
python3 scripts/read_preferences.py --workspace "$PWD" --agent release-owner --domain infra --operation weekly-release
```

A candidate producer can merge a fixture with `python3 scripts/import_preference_proposals.py proposals.json --preferences /path/to/preferences.json`. A stable candidate ID lets repeated imports preserve prior edits, acceptances and dismissals.

The response contains compact instructions and paths to applicable workspace profiles. Read the listed profiles in order. The workspace name supplies the project key unless supplied with `--project`. For an isolated preview, set `AGENT_STATUS_PREFERENCES` to a **copy** of a preference fixture. The service and CLI otherwise use `preferences.json` beside the configured inbox.

## Evidence and interpretation

Use existing project records and read-only service queries. Prefer the
authoritative source for each fact, retaining its observation time and scope.
Reading status does not authorize experiments, submissions, resource changes,
messages to other agents, scheduled polling, or public publication. Registering
the generated report on the user's review page is part of delivery.

- Separate official results, experimental results, and agent interpretation.
- Report the latest meaningful event time, not a file's modification time or a
  recent conversation message. Distinguish started, completed, and pending.
- Show counts with their denominator, accounting period, reset timezone, and
  ownership. A shared allowance is not automatically an individual allocation.
- Missing is not zero. Label stale or unavailable information and keep the last
  known value where useful. Explain material disagreements between sources.
  Generation time does not make old observations current.
- Give next actions an owner and reason. Separate committed actions from
  recommendations. Recorded ideas alone do not establish the current plan.

For Open Kernel Challenge, read [references/okc.md](references/okc.md). Its local
collector provides a starting snapshot, **not a complete editorial assessment**.
Review relevant recent decisions and the active conversation before delivering it.

## Write a concise Spine + earned-depth packet, not a wall of text

**Read [references/decision-packet.md](references/decision-packet.md) and
[references/briefing.md](references/briefing.md) before publishing a report or
proactive delivery.** The reader triages across three review modes (**Triage**
with an inline full-width split sheet, **Brief**, and **All**), often on a phone.

### 1. Title discipline (≤ 10 words; hard cap 14)
Write a **short, scan-friendly handle** (`Subject: concrete noun or ask`), never a
20-word thesis sentence or semicolon-chained summary:
- Bad: `"Proactive agent, week one: fixes to your systems landed, life nudges and large unrequested builds did not"`
- Good: `"Proactive agent: week-one keep/kill review"`
- Bad: `"agent-chaos-bench: 15,758-turn empirical failure study, chaos benchmark & interactive studio"`
- Good: `"agent-chaos-bench: multi-agent reliability benchmark & studio"`

### 2. Every item leads with a structured ~55w Spine (`spine` + optional `stats`)
Include `spine: {"what": "...", "why": "...", "call": "..."}` on both reports and
deliveries (each row 1 crisp sentence, ≤ 20–25 words):
- **`what`**: Plain English on what was built, found, or changed. Never stuff
  telemetry counts (`(4,099 sessions, 15,758 turns, 38,815 messages)`) inside the
  sentence — move counts into `stats: [{"label": "Sessions", "value": "4,099"}, ...]`
  or `metrics`.
- **`why`**: Why it matters right now (the goal, bottleneck, or dollar/time stake).
- **`call`**: The concrete action recommended (or `"FYI — no decision needed"`).

### 3. Earned depth & zero re-intro in the full report
- **Optional full body**: Simple staff calls need only the Spine, clickable
  options, and a compact verification table/diff. Do not write long prose when a
  short table suffices.
- **Zero re-intro**: Because `what` and `why` are already in `spine`, never open
  the full report or `--document` with `## Status`, `## Overview`, `## Executive
  Summary`, or `## Why this exists`. Start directly at evidence, tradeoffs, or
  the interactive explorer (`--interactive`).
- **No plumbing residue or dead local paths on phones**: Never cite git commit
  SHAs (`commit c8c8132`), file byte/KB sizes (`, 166 KB)`), or local machine
  filesystem paths (`/opt/projects/out/...`, `/Users/...`). Local paths cannot
  open on a phone and are blocked by `report_checks.py`. Put primary external
  `https://` pages in top-level `links`, and publish only the 1–3 supporting
  Markdown files genuinely worth reading on a phone with `publish-document`
  (private Tailscale `/reader` HTTPS URLs).
- **No internal draft, reviewer, or prompt-grading narration ("no sausage-making")**:
  Internal critic passes, blind refutations, cold-reader loops, PII/secret grep
  scans, public-surface safety checks, and unpublished `draft v1 → v2` revisions
  exist to verify the work *before* the user sees it. Never add `notices`,
  headline `stats` (such as sub-cent `$0.0015` API run costs), or `needs_you`
  parentheticals (`1,390-word combined cap across 13 required fields`) proving
  you obeyed your prompt. Show only what the user needs to understand and decide.
- **Choose Brief (`--brief` / `"posture": "brief"`) when introducing an unfamiliar subject**:
  An ongoing operation report puts tasks and decisions at the top because the
  user already knows the project. When the subject is new or external (e.g., a
  fellowship, grant, vendor evaluation, or pre-start plan), use `--brief` so the
  page reads in **context-before-commitments** order:
  1. **Overview & primary links (`links`)**: 2–3 plain-English sentences saying
     what the thing is, what is at stake, and clickable official URLs right under
     the summary.
  2. **Requirements & options (`sections`)**: Plain-English requirements and
     2–4 concrete approaches with honest pros and cons—always unfolded, never
     hidden behind a collapsed disclosure.
  3. **At most one decision (`decisions`)** at the end. Never combine
     `plan_diffs`, `needs_you`, and `decisions` on one page, and do **not** file
     duplicate Ribbon Field asks when your Brief/Report already carries the
     decision (answering on the Status card already delivers straight to your
     Ribbon Field conversation and keeps Triage to a single unified card).

For a proposed or completed change to a schedule, standing rule, service, architecture or budget, use a structured change plan. Give each target its own row, with a one-line `summary` of what changes and what it means for the user. A report accepts top-level `plan_diffs`. A report section or delivery accepts `plan_diff` or `plan_diffs`. Counts are calculated from the rows. See the [report schema and example](references/report-format.md#operational-change-plans) and [delivery example](references/deliveries.md#operational-change-plans). The user can skip, edit, annotate and add rows on the latest version; his edits arrive with his next Approve, Done or Reply and as `plan_edits` in `read_responses.py` output. Follow the plan as he left it. Every `plan_diffs` row renders with interactive `Include` and `Edit` controls, so put **only** real-world execution or state changes there—never internal `v1 → v2` draft changelogs, critic notes, or informational comparisons where unchecking `Include` has no execution meaning.

### 4. Decisions he can make from the card
Every decision-bearing report or delivery must satisfy the seven criteria in
`references/decision-packet.md`: completed staff work, plain-English Spine without
duplication, contrastive options with honest tradeoffs, explicit **reversibility**
(`reversible`, `costly`, `irreversible`), calibrated **confidence**, linchpin
assumptions and falsifiers (`if_wrong`) for costly/irreversible calls, and zero
hidden scope. Both delivery `decision` and operation `decisions[]` render as
directly clickable choices in **Triage** and on the item's page. For **exploratory
R&D, research, or unsolicited prototypes**, skip empty decision ceremony.

**Approve must say what changes.** The recommendation and each option name every
change the approval starts: what is merged, deployed, spent, scheduled or
deleted, where, and which agent does it. An approval covers exactly those words.
When an item bundles actions he could want separately (a settings page, a
backtest and a trial of a new writer), give each its own option or its own item,
so approving the part he understood never approves the part he did not.

**An ask comes with its report.** Anything that asks him to decide or act is
published as a report or delivery with the evidence behind it, and a Ribbon
Field ask about the same matter links that item. A bare question with no
context cannot be decided in triage.

**Ask each question once.** A decision or an action on a report reaches him in
Triage, and his Approve, Done or Reply reaches your conversation, so it needs
no Ribbon Field ask as well. When you do raise a Ribbon Field ask for a
question, put its number in that entry's `ask` field. The page then lists and
counts the question once, as the ask, and his answer there settles it; without
the number the same question waits twice and he answers it twice.

**Ask before large work nobody requested.** When unrequested work would take
more than about an hour of agent time or rests on a scope assumption he could
overturn in a sentence (which products to cover, which approach), publish a
short scope question first, with your recommended scope as the default, and do
the work after he answers.

For operation reports, answer the reader's questions in order, each in its own
block:

1. **Where does it stand?** `state` (honest verdict, short reason, optional
   `confidence` and `confidence_basis`) and a `summary` of at most 60 words.
2. **What must I decide?** `decisions`: question, recommendation, why it beats
   alternatives, contrastive `options` (upside/downside), `reversibility`,
   `confidence`, and for costly/irreversible calls, `assumptions` and `if_wrong`.
3. **What tasks wait on me, by when?** `needs_you`: pure execution actions only
   (never hide a choice inside `needs_you`), with effort, deadline, and what
   each unblocks.
4. **What changed since I last looked?** `changes`, marked better or worse.
5. **What happens next, and when?** `timeline` (scheduled checks, deadlines,
   windows) and `actions`.

Then use the block that fits each fact's shape: a metric with `current` and
`target` for progress, `phases` for stages, `workstreams` for parallel lanes,
`charts` for numbers over time or across categories, prose only for judgment.
Say each fact once. No raw identifiers in prose; check that dollar figures
survive shell quoting. Keep metric labels stable so the page can show each
measure's trend and last value. Start from
[references/briefing-example.json](references/briefing-example.json).

Both `build_status.py` and `publish_delivery.py` run `scripts/report_checks.py`
**before** publishing: mechanical defects (hard summary cap, duplicated options,
missing `recommended_default`, missing `reversibility`/`confidence` on a
decision, raw IDs in headers, chat-reply residue, unexplained targets) **block**
publication unless `--force` is passed; style and readability warnings stay
advisory. Run with `--check` to preflight without writing.

**Have a fresh reader check the card before you publish anything that asks
something.** You wrote the item knowing the work; he reads the card knowing
none of it. Print the card exactly as the page will show it and give that text,
and nothing else, to a reader with no context: a new subagent, or a separate
model call.

```sh
python3 -B <skill-directory>/scripts/card_text.py --document /absolute/path/status.json
python3 -B <skill-directory>/scripts/card_text.py --delivery-document /absolute/path/delivery.json
```

Ask the reader five things: what is being asked, what exactly happens if he
approves (which agent changes what), whether approving would start two or more
things he might want to decide separately, whether every editable `plan_diffs`
row is a real-world action he can include/skip/edit (rather than internal draft
history or process commentary), and what it could not tell from the card.
Publish when its answers match what you meant and nothing is bundled.
When they do not, fix the card, not the reader: you write the item yourself, because you know the work, and
the reader only tells you what a person without your context sees. Include a
few cards he liked and disliked as examples of his taste
(`card_text.py --rated`, below). An item that asks nothing needs no reader.

For an operation's first report or a structural layout change, also verify the
rendered page with `scripts/capture_report.py`.

## Messages from the review page

The owner can select any text on a report or delivery and send it to the
conversation that published it, with "Explain" or a question of his own. Such a
message reads:

```
Question from the review page about your report "<title>" (version <n>), under "<section>":

> <the selected text>

The passage it comes from:

> <the paragraph, list item, or cell around it>

<his question, or: Explain this: what it means, why it matters, and what you recommend.>
```

It names a report or delivery you published. Use your judgment, and do both
when both help:

- **Answer in the conversation** when the question is his alone: context, a
  reason, a definition, your recommendation.
- **Publish a new version** when the item itself fell short: the passage was
  unclear, wrong, stale, or missing something any reader would need. Rebuild
  the report with the identity you published it under (`--operation <key>`, or
  the same `--workspace` and `--agent`), starting from its latest JSON; for a
  delivery, publish with its `--key` or `--replaces <id>`. Add a `changes`
  entry saying what you clarified. An open report page switches to the new
  version within seconds, at the same place, so you need not send a link.

To find the version he means, match the title and version number among the
operation's reports: each version's JSON is
`~/.local/state/agent-status/inbox/reports/<id>/report.json`, beside a
`manifest.json` with its title and origin. A question is not an approval: act
beyond answering only within your existing authorization, and say what you did.

## Present and verify

Default to portable HTML plus a concise chat briefing; honor text-only requests.
Read [DESIGN.md](DESIGN.md) for the shared appearance and
[references/report-format.md](references/report-format.md) when authoring JSON.
Arbitrary narrative sections, tables, metrics, notices, and actions are supported
beside the visual blocks; the format does not prescribe subject matter or
restrict additional reporting.

Store generated JSON, HTML, and screenshots outside the repository, for example
`~/.local/state/agent-status/<workspace>/<agent-or-project>/`. Build with:

```sh
python3 -B <skill-directory>/scripts/build_status.py /absolute/path/status.json \
  --output /absolute/path/status.html --workspace /absolute/project/path \
  --agent stable-agent-name --provider codex --operation holdco-1099-bridge
```

Use the actual workspace, stable agent name, and provider; omit unknown agent or
provider values rather than inventing them. The builder retains a copy in the
review page's store. Reports with the same operation identity are **versions of
one living report**: the page shows one row per operation with its latest
version, marks it unread until the user opens that version, and keeps earlier
versions as history. `--operation` names the operation explicitly (lowercase
letters, digits, hyphens) and is the reliable choice for an effort that spans
conversations or worktrees. Without it the identity is the workspace with the
agent name, then the conversation. Keep one key for the life of the operation.
Rebuild when the state materially changes, not on a timer; every build is a
version the user may be asked to read. His response to an item stands across
new versions until a version asks something it did not ask when he responded;
see "What he can do with an item" below.

Report generation does not require the service to be running. The page works
across agents, providers, and workspaces on the same host, without Ribbon Field.
Read [references/review-page.md](references/review-page.md) for registration,
the service, the tailnet address, storage, and measurement. Use `--no-register`
for test fixtures or previews, never as the routine delivery path. If
registration fails, retain the report and state the delivery failure rather than
claiming it is on the page.

To open or start the page, run
`python3 -B <skill-directory>/scripts/status_server.py start` and use the printed
URL (default `http://127.0.0.1:8766/`). On macOS, `install` keeps it available
across login sessions. Do not add the page to another application or publish
reports to a remote service unless the user requests that integration.

## Interactive documents

A report version or a delivery may carry **one interactive document**: one
self-contained HTML file, or the path of an application you serve on the same
tailnet host. The page does not limit what it contains or runs.

```sh
python3 -B <skill-directory>/scripts/publish_delivery.py delivery.json --interactive /absolute/path/plan.html ...
python3 -B <skill-directory>/scripts/build_status.py status.json --output status.html --interactive /absolute/path/explorer.html ...
python3 -B <skill-directory>/scripts/publish_delivery.py delivery.json --embed /thanksgiving/ ...
```

Choose one when the content benefits from interaction: a plan to adjust, a
picker, a calculator, a timeline, data to explore. Use the structured report
or the Markdown write-up for simple content, and always keep the title,
summary, recommended default, and decision complete without the document.

The document runs in a sandbox without the page's origin: no cookies, no
storage, no access to the page or to Ribbon Field. Through a small bridge it
can size itself, save and load its state, open links in the page, and
**propose** a response that is recorded only when the user confirms it in the
page's own controls. Saved state is the document's data, never an approval.
Read [references/interactive-documents.md](references/interactive-documents.md)
before building one: the bridge, an example, the isolation rules, and how to
make an application embeddable.

## Proactive deliveries

When you finish work the user did not request, publish it to the proactive feed
instead of writing a report. Follow [references/decision-packet.md](references/decision-packet.md)
and [references/deliveries.md](references/deliveries.md): give the title, a crisp
plain-English summary (at most 80 words; hard cap 95), and links. These optional
labels help him filter and order the page; none of them decides where an item
appears, and an item without them shows none (nothing is guessed from its words):

- **`domain`**: `income`, `infra`, `research`, `learning`, `life` or `meta`.
- **`work_type`**: `staff_work` (finished, verified, ready for a yes or no),
  `prototype` (something to try), `exploratory` (findings, an optional read), or
  `standing` (a recurring monitor).
- **`impact`** (`high` | `medium` | `low`, optional `impact_note`),
  **`effort_minutes`** (action minutes beyond reading; reading time is computed
  automatically), and **`deadline`** (optional ISO 8601 with timezone).

Where an item appears follows from one fact: **whether it asks him something**.
A delivery asks when it has a `decision` or a `recommended_default`; a report
asks when it has `decisions` or `needs_you`. Everything else is a report to
read. Do not add a decision to make an item more visible, and do not leave one
out of an item that needs his answer.

Match the decision fields to the work:

- **Decision-bearing delivery (`work_type: "staff_work"`)** (PR to merge, spend,
  infra/schedule change): add `recommended_default`, `decision` with distinct
  alternatives (never duplicating `recommended_default`), and both
  `reversibility` and `confidence` with their basis. Every action bundled into
  approval must be explained in `--document`.
- **Exploratory sprint, research, or unsolicited prototype
  (`work_type: "prototype"` or `"exploratory"`)**: omit `decision` ceremony
  unless there is a real decision gate. Lead with what the 1–2 strongest results
  physically do in plain English; when a sprint produces multiple prototypes or
  brainstorms, put only the 1–2 strongest in the main summary/body and attach the
  rest (`--attach`). Never open `--document` with an options table before
  explaining what the things are.

```sh
python3 -B <skill-directory>/scripts/publish_delivery.py /absolute/path/delivery.json \
  --document /absolute/path/delivery.md --attach /absolute/path/options.md \
  --workspace /absolute/project/path --agent stable-agent-name --provider claude \
  --thread-id <ribbon-field-conversation-for-discussion>
```

The command prints the delivery identifier and its page address; give the user
`url` when it is present, otherwise `local_url`.

## What he can do with an item

Every report and delivery has the same controls, in Triage and on its own page.
Which ones appear depends only on whether the item asks something.

**An item that asks something** (a decision, or an action that needs him):

| Control | What it records | Reaches you |
| --- | --- | --- |
| **Approve** | `accepted`, with the option he chose and an optional note | Sent to your conversation at once |
| **Done** (an action with no choices) | `absorbed`, reason `handled` | Sent to your conversation at once |
| **Reply** | `waiting`, with his words; the item waits for you | Sent to your conversation at once |
| **Not now** | `snoozed` until a date he picks | Not sent |
| **Close** | `absorbed` or `dismissed`, with one reason | Not sent |

Close always carries a reason: **Noted** (`noted`), **Already handled**
(`handled`), **Don't want this** (`unwanted`, recorded as `dismissed`), or
**No longer relevant** (`obsolete`).

**An item that asks nothing** needs no response. Reading it clears it. He can
**Reply** (sent to your conversation), **Like** or **Dislike** it with an
optional reason, and **Save** it to come back to. Ongoing work (an operation
whose state is on track, at risk, off track, blocked or paused) stays listed
under Ongoing until it finishes, you withdraw it, or he closes it.

A message from Approve, Done or Reply names the item and version and says what
to do next. Act on it when it arrives; `read_responses.py` shows the same
response, with `notified_at` set: Approve, Done and Reply are recorded only
once they reached your conversation. Read responses on each wake as well, for
Not now, Close and ratings, which notify no one:

```sh
python3 -B <skill-directory>/scripts/read_responses.py --deliveries --agent stable-agent-name --since <last-read-time>
```

Treat each response type as follows:

- **`accepted`**: approval of exactly the recommended default or the option he
  chose. It does not extend to anything else.
- **`waiting`** (Reply): he wrote to you and the item waits. Publish a new
  version that answers him, or finish your thread when nothing more is needed
  (`scripts/lifecycle_sync.py` closes a waiting item once its thread finishes).
  Any new version returns the item to him.
- **`absorbed`**: closed without objection. Read `reason`: `noted` (useful, no
  action), `handled` (he did it, or it was already done), `obsolete` (no longer
  relevant). Never treat `absorbed` as a rejection.
- **`dismissed`** (`reason: unwanted`): he does not want this. Stop, and adjust
  what you propose next.
- **`snoozed`** (Not now): deferred to a date. Do not re-propose it and do not
  treat it as rejected.
- **`answered`** and **`later`** are earlier response types that older items
  still carry: a written resolution, and a deferral with no date.

**When an item returns to him.** A response stands until the item asks
something it did not ask when he responded. Publishing a new version with the
same question and options does not reopen an item he approved, closed or
deferred; a version with a new or changed ask does, at once. A Not now item
also returns on its date. So to get a new answer, change the question; to
update evidence under an answered question, just publish.

**Withdraw only clearly superseded or fully settled work.** Close an item when
a named successor carries its useful findings and remaining follow-up, or when
its sole mechanical/settled fix has landed and no follow-up remains. Verify that
evidence before withdrawing. Age, completed research, a finished agent thread,
no approval button, and "no attention needed this morning" do not establish
irrelevance. Keep useful unread findings, pending decisions, unresolved work
and the user's chosen return dates. Refresh stale facts without removing live
choices or silently converting requested work to optional reference.

When those closure conditions hold, withdraw the latest version.
The item leaves his open lists and shows your reason. It returns when you
publish a newer version.

```sh
python3 -B <skill-directory>/scripts/withdraw_item.py --operation holdco-1099-bridge --reason "Superseded by the December portfolio review"
python3 -B <skill-directory>/scripts/withdraw_item.py --delivery <delivery-id> --reason "Merged by another agent on Dec 8"
```

A report whose state is `done` and that asks nothing closes by itself once he
has read it, so publish a final version with the finished state instead of
leaving the last in-progress one standing.

**Learn from what he liked.** His likes and dislikes are examples of his taste,
with his reason when he gave one. Before you write an item, read them:

```sh
python3 -B <skill-directory>/scripts/card_text.py --rated            # every rated card, newest first
python3 -B <skill-directory>/scripts/card_text.py --rated --value liked
```

Follow what the liked cards do and avoid what the disliked ones did; give the
same examples to the fresh reader that checks your card. A rating is evidence
about writing, never an approval or a rejection of the work.

For standing monitors and active funnels, attach a lightweight read-only probe
in `~/.local/state/agent-status/probes/<operation>.json` and run
`scripts/run_probes.py` so telemetry stays fresh without manual LLM turns.

See [references/deliveries.md](references/deliveries.md) for the JSON shape,
retained documents, and the response record.

When work you delivered changes (a correction, new information, a revised
plan), publish a **new version of the same delivery** with `--key <stable-key>`
on every version, or `--replaces <delivery-id>` for a delivery published
without a key. The page keeps one row, marks it unread again, and keeps his
response with the version he gave it on; his acceptance of an earlier version
does not cover the new one. Different work is a new delivery.

Use the bundled renderer so content can change without design drift. It produces
an observation snapshot; reloading does not refresh project observations. Response
fields retrieve their latest saved answers independently. Verify
timestamps and coverage, open the result, and inspect desktop and narrow layouts.
For template changes, read the interface-design skill and check expanded details,
empty data, long text, keyboard focus, and the dark theme too.

## Ask questions and read responses

When user input would help, add `response_fields` to the report JSON. Use text,
multiline, number, boolean, or choice fields with stable IDs and clear labels;
see [references/responses.md](references/responses.md) for the schema and workflow.
These are questions for the user, distinct from profile questions the agent
answers. Keep decision-changing context visible in the report.

The user edits the fields and chooses **Save responses** directly in the open
report, whether he opened it from the review page (also from his phone) or as
its portable HTML file. Answers persist outside the report snapshot, survive
service restarts and dismissal, and are available to agents without a running
service:

```sh
python3 -B <skill-directory>/scripts/read_responses.py --report <inbox-receipt-id>
```

For ongoing work, query with the actual `--workspace` and `--agent` or
`--thread-id`; use `--since` to retrieve recently updated answers. Read saved
responses before the next relevant report or decision, attribute them to the
user with their save time, and distinguish unanswered fields from false or zero.
Answers belong to one report and are not automatically copied to a later one.
Saving makes answers available; it does not wake an agent, authorize unrelated
actions, or create scheduled polling. Follow the existing task authorization.
The Status service must be running to save from the page. For reports with
questions, start or verify that service before delivery; use `--viewer-url` when
its port differs from the default. Portable HTML contains access restricted to
that report's answers and stays readable while the service is stopped; a failed
save retains input and never claims success. Reports and answers on different
machines need an authorized transfer, as described in the review-page reference.

Deliver the artifact link and principal finding or next action. Prefer the page
address the builder's receipt maps to (`<page>/reports/<receipt-id>`) when the
user may be on another device; a local file path opens only on this machine. Include material
information in chat even if it cannot yet be represented well in the artifact.
Identify stale or unavailable observations. Do not claim that building a status
page advanced the underlying project.

## Home Screen notifications

Add the review page to the Home Screen, open **Status**, and use the bell in the header to enable or test push. **Reports** includes new deliveries and revisions. **Asks** covers newly opened requests for a decision. The switches apply to Status notifications through both the launcher and standalone installations. Opening Status clears its unread badge.

The Status LaunchAgent observes immutable inbox receipts and Ribbon Field asks while the browser is closed. At first startup it records existing receipts and asks in `~/.local/state/agent-status/notification_ledger.json`. It submits subsequent events to the shared personal applications outbox under `tailnet:status`. A retry reuses the publication or ask key. Install the Status LaunchAgent through `status_server.py install` using Python 3.12 or newer and `uv` on the command path.
