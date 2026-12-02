---
name: Status review page
colors:
  primary: "#1d1d1f"        # --action: the one solid button of a panel (graphite; ink-white in dark)
  accent: "#2c56c4"         # --accent: unread marker, links, keyboard focus
  bg: "#f6f5f1"             # --canvas: ivory
  surface: "#ffffff"        # --surface: the page itself, menus and controls
  surface-quiet: "#ecebe6"  # --surface-quiet: row hover, the chosen view, the search field in use, code
  fg: "#1d1d1f"             # --ink: graphite
  fg-muted: "#4a4a50"       # --ink-secondary: secondary prose
  fg-faint: "#5a5a60"       # --ink-tertiary: row metadata and ages, at least 5.7:1 on every light surface
  border: "#e0dfda"         # --rule: hairlines
  border-strong: "#b4b3ad"  # --rule-strong: control outlines
  danger: "#c0341d"         # --critical: blocking asks, failures
  warning: "#9a5300"        # --attention: notices, stale or overdue, earlier version
  success: "#17693f"        # --positive: accepted
typography:
  title:   { fontFamily: system-ui, fontSize: 32px, fontWeight: 650, lineHeight: 1.25 }
  heading: { fontFamily: system-ui, fontSize: 20px, fontWeight: 650, lineHeight: 1.25 }
  reading: { fontFamily: system-ui, fontSize: 16px, lineHeight: 1.6 }
  table:   { fontFamily: system-ui, fontSize: 15px, lineHeight: 1.5 }
  meta:    { fontFamily: system-ui, fontSize: 13px, lineHeight: 1.5 }
layout:
  page: 1120px        # --page-width
  main: 592px         # --main-width; standalone prose measure remains 672px
  rail: 480px         # --rail-width
  gutter: 48px        # --gutter
rounded:
  sm: 4px
  control: 6px
  container: 12px
spacing:
  1: 4px
  2: 8px
  3: 12px
  4: 16px
  5: 24px
  6: 32px
  7: 48px
  8: 72px
components:
  list-row:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.fg}"
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "#ffffff"
---

# Status review page design contract

Before any UI change, read this contract and follow the interface-design skill.
Style values live in `assets/tokens.css`.

## Direction and posture

A private reference desk for the owner's agent work, in ivory and graphite:
a warm ivory ground, neutral graphite ink, bold sans-serif titles, fine rules,
and a compact section index. Transient posture: find what needs a
decision, understand it, act, and leave. No new domain concepts are introduced.

The layout came from the reference-atlas candidate, whose seed is `165cdb7e754718beab8f990789ba1d41c7cf2a9d4b5f74dd844c58865250fec2ef012825f9aaf3f7376c0bffabf1209785e8acffad263f36e396230ec42255e1`.
Its 16 / 44 / 74 repetitions suggest a firm spatial rhythm. That rhythm and
the ruled index carry into the ivory-and-graphite language.

## Palette and typography

Ivory canvas, white surfaces, neutral warm-grey inset surfaces. Dark mode uses a
neutral near-black canvas (#141416) and slightly lifted graphite surfaces; no
neutral carries a hue. Primary controls are graphite, inverted in dark mode.
The one accent is a restrained blue for unread, links and focus. State words
retain semantic red, amber and green; green appears nowhere else. Text contrast meets WCAG AA on all surfaces.
No gradient or glow. Shadows are reserved for floating menus and the mobile
action strip. Typography is the system sans-serif throughout (titles and section headings at
650 weight via --display and --display-weight), monospace for code. Numbers
request lining and tabular figures. Timestamp subheads are
15 px semibold sans; section counts are 15 px regular sans on the baseline
with an 8 px gap. Secondary ink is #5a5a60 or darker in light mode and
#a8a8ae or lighter in dark mode (at least 6:1 on every surface). Phone review chrome uses a
56 px top row, 44 px tabs, 20 px gutters and a 24 px heading.
Report titles are 32 px, phone titles 24 px; review title 30 px.
Review and opening section headings are 20 px (24 px phone); report sections are 24 px; prose 16 px; metadata 13 px. Spacing remains the
4 px scale. Main 592 px, rail 480 px (432 px inside its padding), gutter 48 px, total 1120 px. The two-column
layout begins at 1184 px so neither column is compressed below its measure.

## Layout and hierarchy

- Review: a ruled header, a compact filter bar, and a phone section index, then
  **Needs you**, **Staff work ready for decision**, and **Prototypes & exploratory**
  in the main column, with **Standing** on an inset rail. The index is directly
  reachable on a phone. `Open / Later / Done / All` is the owner's review state;
  snoozed items wait inside a collapsed `Snoozed` disclosure at the bottom of
  `Open` and return automatically when their wake time passes or a new version
  arrives. Search stays expanded after focus so the next click cannot shift its
  target; Escape clears and closes it.
- Compact filter bar: sits quietly below the ruled header with flat, token-styled
  filter pills for `domain` (`Income`, `Infra`, `Research`, `Learning`, `Life`,
  `Meta`), `work_type` (`Staff work`, `Prototype`, `Exploratory`, `Standing`),
  and time available (`All`, `≤ 5m`, `≤ 15m`), plus a `Clear` control when any
  filter is active. Horizontally scrollable on phones without wrapping into a
  wall of chips.
- Section separation and priority ordering:
  - **Needs you**: Ribbon Field asks, blocking first.
  - **Staff work ready for decision**: unifies `staff_work` deliveries and
    decision-bearing `staff_work` reports, ordered by priority (deadline urgency,
    impact, decision/needs-you urgency, unread, recency).
  - **Prototypes & exploratory**: unifies `prototype` and `exploratory` deliveries
    and reports, ordered by priority and recency, with a closed `Older` disclosure
    for quiet items older than a week.
  - **Standing** (desktop inset rail, fourth section on phone): recurring
    health/ops monitors (`standing`), grouped by severity (`Blocked`, `Off track`,
    `At risk`), with `On track`, `Paused`, and `Done` collapsed in a native
    disclosure (`On track and done`) that opens on search.
- Unified triage actions across both reports and deliveries:
  - **Act / Respond**: `Do it` (reversible `staff_work` deliveries with a
    recommended default), answer decisions/forms/asks, or `Discuss` in the owning
    thread.
  - **Absorb** (`Done / Absorbed`): useful work requiring no further action;
    clears the queue into `Done` without recording a negative signal.
  - **Later**: interesting prototype or deep read; moves to the `Later` reading
    list out of the immediate queue.
  - **Snooze**: hides into the collapsed `Snoozed` disclosure inside `Open`
    (`Tomorrow`, `This weekend`, or a chosen date) until wake time.
  - **Dismiss**: not useful / rejected; explicit negative signal for proactive
    agents, moved to `Done`.
  - **Reopen**: returns any triaged item to `Open`.
- Rows: desktop titles are 16/22 px at 500 weight, one line with ellipsis;
  full titles remain in tooltips, accessible names and item pages. Unread is a
  7 px accent-blue dot in a 16 px gutter; every list title stays at 500 weight.
  One 14/20 px secondary line follows, keeping typographic restraint (no row
  badge soup): outcome or risk/deadline/high-impact flag when salient, `Domain`,
  estimated reading + action time (`~Xm`), then recommendation or summary (and
  disambiguating subject when duplicate titles share a view). Ages share the
  title line in a 56 px column. Row quick actions appear on hover or keyboard
  focus on desktop; touch users triage inside the item page.
  Phone titles (16/21 px) and metadata (14/18 px) each use at most two lines,
  with 4 px vertical padding (64–87 px pitch). Standing rows keep one title and
  one meta line. **Ask titles are always complete, never clamped or shortened.**
  Below 480 px their age moves to the metadata and the title uses the whole row
  width.
- Phone index: sticky 44 px section links on the page ground with a bottom
  hairline and neutral counts: `Needs you`, `Decisions`, `Explore`, `Standing`.
  The full section names remain accessible `h2` headings, visually hidden on
  phones. Review uses 24 px. The current section alone is marked in the index.
  ISO dates stay together. Expanded search adds one row below the title and
  view controls. Focus rings the complete ask composer.
- Expanded asks: title, question and context, then answer choices and controls.
  Choices are 40 px minimum rows (44 px on phone) with hairline dividers and
  radios aligned to the first text line. Only the text field is boxed; its
  ruled footer offers Reply without resolving. Send remains the one primary action,
  96 × 40 px minimum, filled graphite (40% fill when disabled). Snooze and Dismiss
  form a separate trailing group with 44 px targets. Selection never sends.
- Reports: state and exact As of time (plus quiet `Domain · Work type · ~Xm`
  metadata when present), then unified triage actions in the page navigation on
  the latest version, then the owner's tasks and decisions, followed by the full
  assessment and evidence. Task blocks have an inset surface and a graphite edge.
  A single task or decision has neither a count nor a numeral; two or more have
  both. Measures use 13 px labels, 24 px numeric values and 20 px/500 qualitative
  values longer than 18 characters. Trends span the panel text width, 32 px tall,
  12 px below the value, with one shared date range. Target attainment is inline
  secondary text below the trend; no separate progress bar. Verified observations
  end the solid line; unknown intervals are hatched, with no inferred values.
  Confidence and complete provenance follow summary and changes in a visible
  quiet footer. Complete details and sources follow in Measure details, two
  columns (one on phone).
- Deliveries: full summary left and decision right on desktop, with quiet
  `Domain · Work type · ~Xm` metadata under the title. On phones the complete
  summary precedes the choices, with a Decision anchor beside the timestamp. The
  response panel offers `Do it` (when choices exist) plus quiet unified triage
  actions (`Absorb`, `Later`, `Snooze`, `Dismiss`, `Discuss`). Response actions
  stay within reach in a fixed bottom strip while awaiting a response; the
  document has space below for the strip. Choices align to the first text line.

## Components and signature

1. Bold sans-serif titles in graphite on ivory, with one blue accent.
2. Single hairlines, a compact quiet filter bar, and a phone section index.
3. One paper inset around the active decision, with ruled ask choices and outlined delivery choices.
4. Clear visual separation between Staff work ready for decision, Prototypes & exploratory, and the inset Standing register.
5. One primary button per panel; quiet utility triage actions and a distinct
   conversation link. Choices use native radio semantics; only delivery choices have outlined rows.

Controls use 44 px touch targets on phones, visible focus, and reduced motion.
Tables, charts, versions, asks, response editors, selection messages, undo,
search, filters and all object actions remain available. Agent-built content remains
inside a sandboxed iframe, without allow-same-origin, with a visible outline.
Only local assets are used. No network font dependency.

## Trust and text

Agent text, titles, full addresses, provenance, summary and material findings
are preserved verbatim. No text is shortened without a complete accessible
reading route. Background metadata may be disclosed, but material prose is
never collapsed.

## Conceptual model

### Objects

| Object | Key attributes | Actions | Appears in |
|---|---|---|---|
| Operation | title, latest summary, state, work_type, domain, impact, impact_note, deadline, read_minutes, effort_minutes, total_minutes, triage, decision count, needs-you count, origin, version count, unread, open asks | open, absorb, later, snooze, dismiss until next version, reopen | Review list, report page |
| Report version | state (with optional confidence), work_type, domain, impact, deadline, effort_minutes, decisions, needs-you, changes, notices, metrics, actions, sections, response fields | read, answer response fields, open another version | Report page |
| Delivery | title, summary, work_type, domain, impact, impact_note, deadline, read_minutes, effort_minutes, total_minutes, recommended default, decision, reversibility, confidence, links, document, attachments, category, agent, key or series, latest version, version count, unread, triage/response | read, do it (default or an option), absorb, later, snooze, dismiss with a reason, discuss in Ribbon Field, reopen | Review list, delivery page |
| Delivery version | one immutable publication of a delivery; number, received time | read, open another version; responses are given on the latest | Delivery page |
| Interactive document | kind (retained document or address of an application), the item version it belongs to | use inside the item's page; follow its links in the same tab | Report page, delivery page |
| Document state | the value the document saved, save time, revision, saving version | saved and loaded by the document through the page; read by agents | Not shown; `read_responses.py` |
| Embedded application | address on the tailnet host, the item it was opened from | read inside the page's frame, go back, open on its own | Embedded view |
| Ask (owned by Ribbon Field) | kind, title, full question, choices, blocking, what it unblocks, thread | answer in place (choose and send, or write), resolve by kind with a note, snooze, dismiss, discuss in the thread | Review list, report page of its operation |

### Lexicon

| Term | Means | Never call it |
|---|---|---|
| Operation | A long-running effort with one living report | campaign, project report |
| Version | One retained report of an operation, or one publication of a delivery | snapshot, copy |
| Interactive document | Content an agent built that runs inside an item's page, in a sandbox | widget, app, plugin |
| Propose | An interactive document suggesting a response that the owner confirms or ignores | submit, respond, record |
| Delivery | Finished unrequested work handed to the owner | suggestion, notification |
| Ask | Something an agent needs from the owner, kept in Ribbon Field | decision, question, task |
| Absorb | Mark useful work as done/read without recording a negative signal | dismiss, archive |
| Later | Move an interesting prototype or deep read to the Later reading list | bookmark, star |
| Snooze | Hide from Open until a chosen wake time (or next version) | mute, delay |
| Dismiss | Reject / remove from Open as not useful (negative signal to agents) | archive, delete |
| Do it | Accept the recommended default or a listed option | approve, submit |
| Selection message | Selected text sent to the agent behind an item, with Explain or the owner's own words | comment, ask, feedback |

## States

Empty, loading, failure, source-unavailable, earlier-version, snoozed, later,
absorbed, dismissed and accepted states remain explicit. Counts announce to
assistive technology. Errors preserve unsaved text. Reversible actions offer
Undo or Reopen. Reduced motion removes transitions; no information depends on
animation.

## Decision record

- 2026-11-30: **Work types, domains, priority ordering, and unified triage.**
  The owner found the 50+ item review page hard to parse: it lacked domain,
  impact, time-to-read-and-act, priority ordering, separation between completed
  staff work and prototypes/exploratory/standing work, and intermediate triage
  states between acting and dismissing. Added optional structured metadata
  (`work_type`: `staff_work | prototype | exploratory | standing`; `domain`:
  `income | infra | research | learning | life | meta`; `impact`:
  `high | medium | low` + `impact_note`; `deadline`; `effort_minutes` +
  auto-computed `read_minutes` and `total_minutes`) across both reports and
  deliveries with deterministic fallback inference for legacy records. Added
  unified triage states (`accepted`, `absorbed`, `later`, `snoozed` with
  `snooze_until`, `dismissed`) across both reports and deliveries, with
  `Open / Later / Done / All` views, a collapsed `Snoozed` disclosure inside
  `Open`, compact filter pills for domain, work type, and time available
  (`≤ 5m`, `≤ 15m`), and priority-ordered sections separating **Staff work ready
  for decision**, **Prototypes & exploratory**, and **Standing** on the inset
  rail. Keeps the ivory-and-graphite visual language and token discipline.

- 2026-11-30: **Ivory and graphite.** After seeing the deployed atlas, the owner
  asked to try the sans-serif ivory-and-graphite runner-up, then found its first
  palette too green. The refined layout is kept; Georgia gives way to the system
  sans (headings at 650 weight through a new --display-weight token); neutrals
  are hue-free graphite and warm ivory in both themes; the accent is a restrained
  blue; green is reserved for positive state words; the decorative bars before
  the section links are removed. Supersedes the serif and blue-green rules of the
  reference-atlas entries below.

- 2026-11-25: **Refinement round 3.** Restore complete ask titles at every
  width; regularize list rows and widen Operations; collapse phone heading
  repetition into a sticky counted index; separate non-resolving replies in
  the field footer; align trends with explicit uncertainty; reserve weight and
  semantic colour for hierarchy and state. Remove redundant boxes, counts,
  progress bars and recommendation paragraphs while preserving all actions.

- 2026-11-25: **Reference atlas refinement, round 2.** Restore compact row
  rhythm and first-line ages; label severity groups and disclose quieter work.
  Consolidate ask actions and phone delivery controls, strengthen unread and
  secondary ink, remove double rules and repeated measure dates. Keep Georgia
  with lining-figure requests; timestamp numbers use sans. Report evidence
  stays visible, and uncertain observations never extend a trend.

- 2026-11-25: **Reference-rethink candidate.** Deliberate language-free redesign
  authorized by the owner. Replaces the flat system-font list with an atlas
  reference desk: serif hierarchy, paper surfaces, a section index, prioritized
  operations and context-before-controls asks. Tasks precede report narrative;
  phone deliveries retain the full summary before choices, with a Decision
  shortcut and persistent actions.
  All capabilities and trust boundaries are preserved. Prior rules requiring
  response-before-context, no containers, no serif or never-disabled buttons
  are superseded by this decision.

- 2026-11-23: **Reports and deliveries become decision packets.** The owner
  wants to work at the report level rather than the thread level: each report
  or delivery should surface what was done, his options, a recommendation and
  why, tradeoffs, key assumptions, confidence, and reversibility, shaped to the
  work rather than forced into one rigid template. Grounded in Completed Staff
  Work (Lerch 1942), ODNI ICD 203 (separating confidence from probability,
  explicit linchpin assumptions and alternatives), Amazon Type 1 / Type 2
  reversibility, Nygard ADRs (positive, negative, and neutral consequences),
  and 2024–2026 HCI findings on verification-cost errors and contrastive
  explanations. Added three backward-compatible elements: (1) an optional
  `decisions` block in the report opening (rendered with hairlines, ink, and
  space—zero boxes—carrying question, recommendation, why, contrastive options,
  reversibility, confidence, assumptions, and what changes if wrong), surfaced
  as a count flag on the Operations row; (2) optional `confidence` and
  `confidence_basis` on `state` and optional `reversibility`,
  `reversibility_note`, `confidence`, and `confidence_basis` on proactive
  deliveries, set quietly under the header with colour reserved for
  `Irreversible` (critical) and `Costly to reverse` / `Low confidence`
  (attention); (3) upgraded advisory checks in `report_checks.py` for both
  operation reports and proactive deliveries (contradictory or duplicated
  defaults, unverified actions absent from the write-up, decision verbs hidden
  inside `needs_you`, shell-eaten dollar amounts, and prefixed raw IDs) paired
  with an outcome-based decision-packet contract in
  `references/decision-packet.md` (deterministic checks only, with no separate
  model-judge pass per owner decision 2026-11-23). Existing reports and
  deliveries continue rendering unchanged.

- 2026-11-23: **Select to ask the agent, and reports that follow new
  versions.** The owner asked to highlight anything on a page and send it to
  the agent that wrote it, with a default request or his own words, and for
  the agent to choose between answering in the conversation and revising the
  report, which should then update in real time. A settled selection inside a
  report or delivery shows a menu under it: **Explain** (the one solid
  button) sends at once; **Question…** opens a field whose button reads
  Explain until he writes. The message goes through the same path as an ask's
  reply (the local service to Ribbon Field's loopback queue; on the tailnet
  the paired browser), to the conversation of the operation's latest version,
  or the delivery's thread; the page names only the item, and the service
  resolves the conversation. It quotes the text, its passage, the section and
  the version, and nothing else: how to respond is a standing instruction in
  SKILL.md (owner, same day), not boilerplate in every message. Explain sends on one tap
  because a request for an explanation commits him to nothing, unlike an
  ask's resolution. An open report checks for a new version every 5 seconds
  and switches to it at the same scroll position, saying so; while he is
  writing, it offers the new version instead. Usage records explain or
  question, never the words. Not covered: text inside an interactive document
  (its sandbox cannot be read) and the review list.

- 2026-11-23: **Reports become briefings.** The owner found reports "a giant
  wall of text": the format accepted only prose, tables, and metric tiles, so
  no instruction could produce a timeline or a chart. The report now has
  visual blocks in a fixed order that answers the reader's four questions
  (where it stands, what changed, what I must do by when, what happens next):
  a state word under the title and on the review row, "For you to do" with
  the deadline first, "Since the last version", phases, a timeline, workstreams,
  line and bar charts, and measures with a target bar, a trend across versions,
  and their previous value. Everything is drawn server-side as HTML and SVG
  with percentage coordinates, so neither page's content policy changes and
  the portable file needs no script. A blind critic scored a real report of
  the old format 3/10 and the example in the new one 7/10; its fixes were
  applied (timeline axis only for a fixed window with only deadlines and
  milestones marked, day headings in the list, change marks that say good or
  bad rather than up or down, bars without empty tracks, even clock ticks,
  labelled peak and latest values, one column of measures on phones).
  Declined: 24-hour times (the page writes "2:00 PM" everywhere), removing
  sparklines (they need three versions to appear, and they are the only
  cross-version trend), and removing per-measure provenance. The builder
  prints advisory checks (summary length, prose walls, raw identifiers, dates
  without a timeline) because guidance alone did not change what agents wrote.

- 2026-11-23: An ask takes a reply as well as a resolution. The owner said the
  offered answers are often not what he wants to say. The free-text line is
  always present; **Reply** sends his words to the asking conversation as a
  user message naming the ask, through Ribbon Field's own message queue (the
  local forwarding or the paired browser, as for resolutions), and leaves the
  ask open marked "Replied". The mark comes from the content-free event log,
  so no reply text is stored here. The quiet link is "Reply in conversation".
- 2026-11-22: **The page is rebuilt as a calm task list.** Direction: ink on a
  white page, no containers, a margin mark for state, one quiet line under each
  title, colour only for state. Why: of four directions it was the only one
  whose restraint matched Things and Linear Inbox, and it keeps every ask on
  one screen, which triage needs. Method: four directions were derived from
  random seeds and outside inspirations (a railway timetable, an editorial
  front page, a calm task list, a bookkeeper's ledger); one blind critic ranked
  them against Things and Linear Inbox and put the task list first among the
  four; then every iteration was judged by a fresh critic that saw screenshots
  only, with one fixed prompt, and was followed by a removal pass.
  Scores, each from a different critic, out of 10: iteration 1, 6.4; iteration
  2, 6.4; iteration 3, 6.8; iteration 4, 6.4; iteration 5, 6.4. The target of
  9 was not reached. The loop was stopped after iteration 5, at the owner's
  cost limit, because the scores were not converging; iterations 6 to 8 were
  not run.
  What was built across the iterations: the response directly under an open
  ask's title (owner's request); one list per section, newest first, with a
  closed "Older" group for items quiet for seven days (owner's request);
  printed links that lead with the tailnet address (owner's request); one row
  grammar with the age in a fixed right column and a margin chevron for asks;
  titles fitted at a whole word; one answer form (choices, line field, one
  solid button) on asks and deliveries; four then five type sizes and one
  control height; notices without a coloured bar; and, after the owner set the
  page to 1120 px, a main column with a rail on all three pages.
  After iteration 5's critic one change was made and not scored: the marks
  that gave each kind a shape (a square for a delivery, a circle for a report)
  were returned to the unread disc of iterations 2 to 4, because a hollow
  square beside a title read as a checkbox that cannot be ticked.
  Declined, with the reason: putting the question before the response in an
  open ask (the owner asked for the response first); removing the ask chevron
  (a collapsed ask must show that it opens, on touch too); relabelling "Do it"
  with a generated verb, showing addresses as domains, hiding provenance, and
  stripping the subject line (each rewrites or hides what the agent wrote);
  removing the outline of an embedded document (it is the trust boundary
  between the page's controls and agent-built content); renaming the sections
  (the owner's own vocabulary); a text grey lighter than 4.5:1.
  After the builder's blind comparison with the live page (the candidate was
  preferred, slightly; the live page was judged the better phone design), four
  faults were fixed without another critic: ask titles are shown whole in the
  list, a choice's tag sits under its text, the answer and note fields have a
  full outline, and the line under a title wraps at phone width. Table cells
  no longer hyphenate; columns have minimum widths instead. A second
  comparison found two more, both against owner requests, and they were fixed
  the same way: wide content on report and delivery pages spans the 1120 px
  page instead of the main column, and at phone width the age moved under the
  title so that titles use the full row.
  Open: critics disagree on the rail (the fourth asked for measures as rows,
  the fifth called the rows a wall of grey) and on the answer form (ruled
  line and dividers against a filled field); the report below its opening has
  full-width section rules over 640 px text; the embedded-address view is
  titled with a raw path; agent text repeats itself and prints raw addresses,
  which publishing guidance, not styling, would fix; and the page has no
  drawn signature of its own, which every critic from the third on noted.
- 2026-11-22: The page becomes a host for what agents build. The owner asked
  that reports be interactive when appropriate, that the page not limit what
  agents code or generate, and that links not open new pages. (1) Agent
  content runs in a sandboxed frame with an opaque origin (`allow-scripts
  allow-forms allow-modals allow-popups allow-downloads`, never
  `allow-same-origin`), and a retained document is served only with a
  `Content-Security-Policy` `sandbox` directive, because the tailnet origin is
  shared with Ribbon Field and a script with that origin could act as the
  owner there. Nothing else about the content is restricted. (2) An
  application on the host is framed directly at its own address and not
  proxied: a proxy would make the Status service a relay to local ports and
  still could not rewrite the absolute paths an application uses. Embeddable
  applications must therefore tolerate an opaque origin. (3) A document
  reaches the page only through a message bridge whose every message the page
  validates; it may propose a response but never record one, which takes the
  owner's Confirm in the page's own response panel. What a document saves is
  its own state, not an approval. (4) Deliveries have versions, published
  under a stable key or as a replacement; responses stay attached to the
  series and name the version they were given on, and a newer version makes
  the row unread again. (5) Everything on this host opens in the same tab with
  a way back; only another website opens a new tab.
- 2026-11-22: Replace the monochrome engineering-sheet contract with this
  review-page contract. The owner found the sheet "too minimalist and
  limiting" and asked for an opinionated design with clear visual priority,
  status colour used sparingly, real action controls, and phone readability.
  Colour now carries state; type is system sans-serif; dark theme follows the
  system. Linear Inbox and Things are the reference applications, as defaults
  the owner has not confirmed.
- 2026-11-22: First scoring round (design-hill-climb, two blind critics, Things
  and Linear Inbox as references) found faint metadata, up to seven metadata
  items per row, a column of twelve "Dismiss" labels, three page widths, and
  the attention colour carrying three meanings. Changes: metadata ink raised to
  4.5:1, three metadata items at most with the age right-aligned, row actions
  shown on hover or focus only, one 800 px column, "asks open" in ink instead
  of the attention colour, the assessment ahead of notices, finished actions
  quieted, and one date format.
- 2026-11-22: Asks are read in full and answered in place. A row leads with one
  line and opens to the whole question; text is never cut without a way to read
  it. Resolutions go from the page's script to Ribbon Field's browser interface
  on the shared tailnet origin, authenticated by the browser's Ribbon Field
  pairing, so Ribbon Field stays the only store. This supersedes "link to
  Ribbon Field" for asks; unpaired browsers and the local address still link.
- 2026-11-22: Second scoring round. Changes: at phone width the age moves into
  the metadata line so titles span the row; operation summaries clamp to one
  line and ask reasons to three; report provenance is source and time only,
  with the year and timezone stated once in the header and "Stale" as a single
  word; links and attachments form one list after a delivery's write-up.
  A third round was not run: the second gain (+0.15) was at the critics' noise
  level. Open for the owner: a "Mark all read" control for operations at phone
  width, and whether metric provenance belongs in the tile or under Sources.
  Declined: clamping a metric's detail text, grouping next actions by owner
  (owners are free text), and hiding a delivery document's opening paragraph,
  because each would hide or reinterpret content the agent wrote.
- 2026-11-22: Reports become versions of living operations. Identity is an
  explicit operation key, else workspace with agent name, else workspace with
  conversation, else workspace with title, so the 34 earlier snapshots group
  without rewriting them. Unread means a version newer than the last one
  opened. Dismissal applies to the latest version and lapses when a new version
  arrives, which preserves the earlier per-report dismissal records.
- 2026-11-22: Add proactive deliveries as a second item type with recorded
  responses (read, accepted, dismissed, discussed), each with its time. A
  delivery retains its Markdown document and text attachments so it is readable
  from a phone, where the Mac's file paths do not exist.
- 2026-11-22: Asks are read from Ribbon Field's command-line listing on demand
  and never stored. Ribbon Field offers no authenticated path for another page
  to resolve an ask, so each ask links to its thread. When the listing is
  unavailable the page states the reason.
- 2026-11-22: Remove the response editor from list rows; responses are edited
  in the report itself. Remove eyebrow labels, section reference numerals, the
  ruled title block, and the custom filter menus of the earlier collection.
- 2026-11-22: The service accepts one configured public address (a Tailscale
  serve path) besides loopback. Pages use a path prefix chosen from the request
  host, and writes accept that origin with the page token.
- 2026-11-22: Record content-free usage events (page opens, item opens,
  responses) to compare this page with Ribbon Field's overview.
- 2026-11-22: Put editing and saving inside the open report. Portable files use
  access restricted to their own report to reach the local answer store.
- 2026-11-21: Add report-specific response fields and durable user answers.
  Make save state explicit and detect competing edits before replacing answers.
- 2026-10-30: Keep the shared collection independent of Ribbon Field and owned
  by the status skill. Retained reports and reversible dismissal remain
  available regardless of the generating agent or workspace.
- 2026-10-29: Markdown profiles customize expected coverage; agents must add
  material findings beyond configured fields. Generated artifacts are offline
  snapshots with source observation times. (The system-drawings visual language
  adopted on this date was superseded on 2026-11-22.)
