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
  success: "#354d99"        # --positive: accepted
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
  desk: 1280px        # --desk-width: the review page (queue 256 + 32 + sheet 992)
  queue: 256px        # --desk-queue
  sheet-measure: 592px  # --sheet-measure: prose and response on the sheet
  sheet-margin: 280px   # --sheet-margin: the call, reasoning, measures, related reports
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

The review page is a transient working desk: find, understand, act, leave.
Since 2026-12-08 it follows one image: **a draughtsman's desk, one white sheet
at a time.** The ivory canvas is the desk. The item in hand is the only white
sheet on it, framed by a hairline. Position in the queue is read from a small
graduated meter beside the stepper, a reading and never a control. The ivory,
graphite and system sans visual language is unchanged.

Three places have distinct jobs: **Triage** acts on one item, **Brief**
scans the open work, and **All** finds every retained item. Existing
`mode=triage|brief|all` links map to those places. Triage has two queues behind one native selector: **Needs a response**
(asks, and reports and deliveries that ask something he has not answered) and
**Reports to read** (unread items that ask nothing). The count beside the
Triage tab is the first queue alone: it is what waits on him. Reports to read
is a feed that reading clears, and ongoing operations are a separate register;
neither is ever counted as waiting.

One fact places every item: **whether it asks something**. A delivery asks
when it has a decision or a recommended default; a report asks when it has
decisions or something that needs him. A decision or action that names a
Ribbon Field ask is that ask: it waits and is answered there, so one question
is listed and counted once. The service computes the place
(`needs_response`, `unread_report`, `ongoing`, `with_agent`, `not_now`,
`closed`) and every view reads it. No view infers a kind of work from an
item's words.

The phone is the first design. One hand reaches everything that commits: a
fixed strip at the bottom of Triage holds the commitments as buttons (the one
solid button, and Reply outlined beside it) above one quiet row (Not now and
Close for an item that asks, Like, Dislike and Save for one that does not, or
Not now for an ask). Dismiss stays in the ask sheet. The
sheet reads in the order of the decision: what it is, the key figures, the
question, the comparable choices, the note, then the reasoning. The desktop
sets the same sheet beside the queue and moves the call, its reasoning, the
figures and related reports into a margin column, so prose and response share
one 592 px measure.

Each fact is stated once. The queue's size sits beside the Triage tab on
every screen; the position readout (“4 of 29”) states the place within it.
An ask has one metadata line; its conversation, what it unblocks and its
related reports are labelled blocks of the opened ask only.

Ask titles always remain whole. An Ask links to related reports and deliveries.
Their pages show the related asks and their status, and open asks link directly
to the response controls.

**What reaches the agent is always stated.** Approve, Done and Reply are sent
to the agent's conversation at once; Not now, Close, Like, Dislike and Save
notify no one. One caption under the note field says so in the names of the
buttons on that card, and after a response the outcome line says "Sent to the
agent" only when this page delivered it. Close always carries one of four
reasons (Noted, Already handled, Don't want this, No longer relevant), because
the reason is what a writer learns from.

**A response stands until the ask changes.** A new version returns an answered,
closed or deferred item to Triage only when it asks something the answered
version did not; an item he replied to returns on any new version; a Not now
item also returns on its date.

## Palette and typography

Ivory canvas, white surfaces, neutral warm-grey inset surfaces. Dark mode uses a
neutral near-black canvas (#141416) and slightly lifted graphite surfaces; no
neutral carries a hue. Primary controls are graphite, inverted in dark mode.
The one accent is a restrained blue for unread, links and focus. State words
retain semantic red, amber and blue. Text contrast meets WCAG AA on all surfaces.
No gradient, glow, pill, or tinted panel on the review page. Nothing casts a
shadow: the sheet, menus and panels are framed by hairlines. Typography is the system sans-serif throughout (titles and section headings at
650 weight via --display and --display-weight), monospace for code. Numbers
request lining and tabular figures. Timestamp subheads are
15 px semibold sans; section counts are 15 px regular sans on the baseline
with an 8 px gap. Secondary ink is #5a5a60 or darker in light mode and
#a8a8ae or lighter in dark mode (at least 6:1 on every surface). Phone review chrome uses compact text navigation, 44 px targets, 20 px
gutters.
Report titles are 32 px, phone titles 24 px. On the review page the sheet title is 26/32 px
(23/29 px phone) for staff work and 22/28 px (20/26 px phone) for an ask, whose title is a sentence;
the decision question is 17/24 px semibold; section headings are 16 px. Report
sections remain 24 px; prose 16 px; review secondary prose 15 px; metadata 13 px. Spacing uses the 4 px scale with a 2 px text gap for dense register rows. Report and delivery layouts retain main 592 px, rail 480 px, gutter 48 px
and their 1184 px breakpoint. The review queue appears beside the sheet from 960 px; the sheet's
margin column and the two-column Brief and All begin at 1184 px.

## Layout and hierarchy

- **Desk:** 1280 px container (`--desk-width`). The header is one row: the
  name, the three places as underlined text tabs, search, notifications,
  preferences. On phones the row has no room for a third 44 px icon, so
  Preferences is a text link in the foot beside Feedback. The
  queue's size sits beside Triage on every screen, at the label's size on its
  baseline, so the tab never changes width between places.
- **Queue toolbar:** one row. The native Queue selector (Decisions & asks,
  All open) on the left; on the right a bounded stepper: previous, the
  position readout, next. Beneath the readout is the position meter: ten 2 px
  ticks, inked up to the item in hand; only the last item fills it. Desktop
  steppers are 32 px framed buttons with the lowercase key (`k`, `j`) as a
  bordered key beside the chevron. Phone steppers are 44 px targets around a
  visible 36 px frame with a 20 px chevron; the toolbar is sticky.
- **Queue (desktop):** 256 px, sticky, scrolls within the viewport. Whole
  titles at 15/22 px medium in full ink with one 13/18 px line of state, kind
  or domain, and effort; 12 px row padding and hairline dividers. The item in
  hand takes the quiet surface and a 3 px ink left edge, with no radius, no
  shadow and the same weight as its neighbours; a neighbour stays visible on
  either side of it. `j/k` and arrows step; `i` toggles the full report;
  Escape closes it.
- **Sheet:** white, radius 12 (16 on the phone's top corners), a 1 px hairline
  frame and no shadow, 40 px inset. Top: one metadata line and the Full report
  control, then the whole title. Below, from 1184 px, a 592 px main column and
  a 280 px margin. Main: summary, question, reversibility and confidence,
  choices, note, commitment. Margin, in groups divided by hairlines: Call then
  Why; the measures; changes since the last version; related asks. Narrower
  than 1184 px the sheet is one column and the key figures sit directly above
  the question. On a phone the sheet is full-bleed with a rounded top; the
  Conversation link closes its foot.
- **Choices:** native radios in one bordered list (radius 12) the width of
  the note box beneath it, rows of at least 44 px divided by hairlines. The
  chosen row is filled edge to edge with the quiet surface and carries a 3 px
  ink left edge, the same mark as the queue's item in hand. From 641 px an
  option shows its name at 15 px medium and the whole rationale beneath at
  14/20 px secondary; Recommended is a right-aligned word. On phones the rows
  list names only, with Recommended under the name, and each row has its own
  Details control (44 px target) that opens the whole rationale in place.
- **Operational plan diffs** show schedule, rule, budget and service changes in
  reports and deliveries, so the user can read each change, keep or skip it, and
  amend it in place before responding. A plan is a framed checklist: one white
  surface under a hairline, a quiet header, hairline-divided rows and a footer.
  - *Words, not symbols.* A kind of change is a plain noun in 13 px secondary
    ink at medium weight (Addition, Update, Replacement, Removal, No change), so
    it reads as a fact, never as a command, and never shares a word with a
    control. Counts use the same nouns and the same singular and plural forms in
    the editor header, in a plan drawn without the editor, and in cards and the
    triage sheet ("Change plan · 3 additions · 1 update"). A plan that proposes
    one kind names it once, in its header ("7 removals"), and its rows do not
    repeat it; in a mixed plan every row names its kind. An owner shared by
    every row of a plan of two or more rows is stated once at the header's right
    ("By Marshall", "By this agent").
  - *Header.* The outcome in ink at 600. An untouched plan reads as its
    proposal: "7 removals" for one kind, otherwise "6 proposed changes". Once
    the user skips, edits, notes or adds, it counts what will be carried out,
    rows the user added included ("5 changes included", "6 removals included"),
    then in secondary ink what the user changed: "2 skipped · 1 edited · 1 added
    · 1 note · 1 unchanged". It states no total drawn from the agent's prose,
    because a wrong figure beside an approval is worse than none. It is one run
    of text that wraps word by word with each separator kept on the word before
    it. On desktop the shared owner stands at the right. Below 641 px the owner trails the same left-aligned run
    on every plan ("4 additions · By Marshall"), never as a right-aligned
    wrapped fragment, so who proposed a plan never depends on screen width.
  - *Row.* A row reads the way a suggestion is read in a word processor or a
    payee change is confirmed at a bank: what it is, one sentence to decide on,
    what exactly changes, then the rest one tap away. Two columns. The decision
    column (28 px desktop, 30 px phone) holds one native graphite checkbox (16
    px, 18 px phone) centred on the title's first line with a 32 px (44 px
    phone) target, named "Include <target>". Checked means the change goes
    ahead; the box carries no word, so it never reads as its own opposite.
    Everything else starts on one edge, in this order:
    1. the target (16 px, 15 px phone, 600), the only heavy line in a row, with
       Edit as the only ink word at its right (14 px medium; a row the user
       added has Remove beside it);
    2. *the decision line*: the agent's one-line summary (`summary`, 20 words
       or fewer, saying what changes and what it means) in ink at 15/22 px
       regular, so the sentence he approves is the first thing under the name;
    3. *the marked revision*, only where the current and proposed values are
       close enough to mark (below), at 14/20 px secondary;
    4. the user's note, "Your note:" run into it;
    5. *the facts line*, 13 px running text that wraps word by word with each
       separator kept on the word before it: the kind (in a mixed plan), scope
       and an owner that is not shared in tertiary, the state words (amber
       Edited, Skipped, Added by you), then Details with the shared chevron.
       Details has this one place in every row. In a plan of one kind with no
       state words the line holds Details alone, on the name's left edge; it
       never trails a summary or a note.
    About three rows fit an iPhone screen at once where the round-1 rows fit
    one and a half; a seven-row removal plan is about one screen.
  - *Details* (`aria-expanded`, 44 px target on phones) opens in place every
    full value not already read whole, as one definition list in one order: the
    summary where the row does not show it, Now, Proposed, then the effect. On
    an edited row these are Now, Agent's version (the original proposal, whole
    and unmarked) and Agent's summary. Values are 14/20 px with Proposed in
    ink and the rest secondary. On desktop the labels hang in a 64 px column on
    one value edge; on phones each label runs into its value, so no label costs a line.
    Additions draw no Now unless the agent gave a current context; removals and
    unchanged rows draw no Proposed. Two states never stand side by side.
  - *Marking a revision.* Values are compared word by word (numbers and times
    such as 07:15 or 3.865 are one word) and marked as a word processor marks a
    suggestion: each changed stretch reads as its deleted words, struck through
    in secondary ink (`del`), then its inserted words, in ink at medium
    weight on the quiet surface (`ins`; the white surface inside a quiet row or
    form). An underline read as a link. The revision line is 14 px. A change that contains
    no word is never marked; the new punctuation simply reads as text. A
    number's sign, currency and percent belong to it and a comparison sign
    counts as a word, because "> 5" and "< 5" are different instructions. The author's spacing is kept exactly: the only space added separates
    a struck run from the inserted run that replaces it. A kept word stays
    unmarked, except a word of up to three letters (and, the, of) between two
    parts of a rewritten phrase, which joins it. Marking never relies on
    hue, and a screen reader hears "[removed: …]" and "[added: …]" from
    clipped generated text. Most agent rows rewrite a sentence, and a diff of
    two unrelated sentences is noise, so an agent's current and proposed values
    are marked only when they share at least 50% of their words (Dice), keep at
    least three, and differ in at most three stretches; values of six words or
    fewer always compare, as a struck value then its new value ("$100" to
    "$20"). Otherwise nothing is marked: the summary carries the meaning and
    Details holds both values whole. The user's edit is marked against the
    agent's proposal more readily (35% shared, or at most two stretches, with
    at least three shared words and at most four stretches), because he knows
    what was there.
  - *Plans written before summaries* lead with the agent's own words and claim
    nothing it did not write: the marked revision where the values are close,
    otherwise the proposed state as the decision line (the current state for an
    unchanged row; for a removal, "Removes:" run into the current state, because
    what a removed thing does today otherwise reads as what will happen), then "Effect:" run into the agent's
    effect at 14 px secondary, then the facts line; Details holds what remains.
  - *Touched rows.* Every row the user changed carries a 3 px ink edge: an
    edited row, a row with only a note, a row the user added, and every open
    form. The edge stays inside the row, from its top divider to its bottom
    divider.
  - *Edited row.* The user's words lead, because they are what will be carried
    out: "Your edit:" run into their full wording as one uninterrupted sentence
    in ink, exactly as written, with only the words they changed marked and no
    struck words in it. Then "Agent wrote:" quotes the agent's words those
    took the place of, at 14 px secondary, so the whole difference is on the row
    and the quotation is never mistaken for what runs today.
    Where the two versions are too different to mark, neither appears; an edit
    that only removes words has nothing to mark, so the removed words show
    struck in place. Then Your note, then the facts line with amber Edited.
    Details holds Now, the agent's version, its summary and the "Agent's
    estimate": the effect of the agent's own proposal, never presented as the
    verified effect of the user's edit.
  - *Skipped row.* Two lines on the quiet surface: the empty checkbox and the
    title (plain text in secondary ink, not struck, 500), then the facts line
    ending "Skipped · Details". The summary, the values and any edit of the
    user's wait in Details, which never changes inclusion; on phones it has its
    own 44 px target, clear of the checkbox's. A note the user wrote stays
    visible.
  - *Unchanged rows* are reference: quiet surface, 15 px secondary title, the
    summary or current state at 14 px secondary, "No change · Details", Edit
    alone. Rows the user added stand before them with the ink edge and no
    checkbox: the title, the user's proposal as the decision line, the note,
    and "Added by you".
  - *Footer.* + Add a change, and the save line naming the buttons that send the
    edits as the item's response panel names them ("Saved · Sent with your next
    Approve or Reply"); "Saving…" while saving; in critical ink "Not saved · Try
    again", keeping the edits; "Removed “…” · Undo" after a removal. On phones
    the save line has its own line.
  - *Forms* replace the row inline on the quiet surface with the ink edge: a
    heading (Edit change, Propose a change, Add a change, Edit your change) with
    the kind at the right, Now and the agent's version as reference rows
    above the fields (so the agent's proposal stays in view while the user
    rewrites it), then Target, Proposed and Note for the agent as wrapping
    fields; a target takes no line breaks and Enter submits it. As the user
    types, the agent's version marks his changes in place under the label
    "Agent's version, with your changes", the way a suggested change is
    previewed, wherever the two are close enough to mark. Editing a row focuses
    Proposed. One solid Done or Add beside a text Cancel, with "Use agent's
    version" as quiet text on the same line. Add stays a disabled outline until
    Target and Proposed both have words; nothing is saved before it is pressed.
  - The triage sheet shows a single count line across all plans.
- **Figures:** above the question on a one-column sheet they are a compact
  block between two hairlines, two per row, value first (20 px semibold over a
  13 px label) when every value is nine characters or fewer. In the desktop
  margin short figures are definition rows, label left and 15 px semibold
  tabular value right. Longer findings keep the label above a 15 px medium
  value in both places.
- **Note composer:** one bordered field, radius 12. An ask's field is at least
  72 px tall and ends in a ruled footer strip: the caption “Sent with your
  answer, or” and the outlined Reply without resolving control (32 px visible
  on desktop, 36 px on phones, with a 44 px touch area). The control is dimmed
  until words are written. A report or delivery has the plain field with no
  footer, and beneath it one 13 px caption in tertiary ink naming which
  buttons reach the agent now.
- **Response panel:** one component (`createResponsePanel`,
  `createResponseOutcome` and `mountItemResponse` in `controls.js`) draws the
  response to a report or delivery in the Triage sheet, on the report's page
  and on the delivery's page. Order: the question, reversibility and
  confidence, the choices, what needs him under its own label ("Needs you",
  or "Also needs you" after choices), the note field, the caption, the
  buttons. Commitments stand together as buttons; the rest sits beneath as
  quiet text. Reply is never dimmed: with nothing written it moves to the
  note field. On a report's page the panel stands with the decision when the
  report asks, and after the whole report when it asks nothing, so a report
  or its interactive document is read before it is rated.
  - An item that asks: **Approve** is the one solid button when there are
    choices (only the recommendation starts chosen, and Approve is disabled
    until something is chosen); **Done** is the solid button when the item
    names an action and no choices; **Reply** is outlined beside it, dimmed
    until words are written, and is the solid button where a written answer
    is the only answer. Beneath: **Not now** (a menu of dates) and **Close**
    (a menu of the four reasons). Each menu ends with one line saying what
    it does and that nothing is sent.
  - An item that asks nothing: **Next** is the solid button in Triage, where
    another item follows, and reading is what clears the item; **Reply** is
    outlined. Beneath: **Like**, **Dislike** and **Save** as pressed-state
    toggles, and Close while the operation is ongoing.
  - After a response the panel is replaced by the outcome: a state word
    (Approved, With the agent, Not now until a date, Saved, Closed with its
    reason, Withdrawn by the agent), the approved choice and his note in
    full, **Reopen**, and **Send to agent** for an approval or reply
    recorded unsent. Since 2026-12-10 Approve, Done and Reply reach the
    agent before they are recorded: when sending fails nothing is recorded
    and the panel stays open with his choice and note and an alert; when
    Ribbon Field is known not to answer they are disabled up front. An
    approval or reply recorded since then without its receipt broke that
    rule: its row in the list reads “Approved · not sent” in the attention
    colour and carries **Send to agent** beside Reopen, and its outcome says
    “Not sent to the agent”. Earlier unsent responses keep their plain
    state word, because nothing was sent then by design.
  - An ask keeps Ribbon Field's resolutions, the first solid; on an ask
    without an answer resolution, once words are written Reply without
    resolving becomes the solid button and the resolutions become outlined.
    The quiet row holds Not now. The review sheet places Dismiss below the
    response with its effect stated beside it. A listing without resolutions
    comes from a Ribbon Field that predates ask kinds and is a decision:
    Send and Dismiss, as Ribbon Field offers it.
  - Desktop: 40 px buttons, the quiet row beneath a hairline, and an accent
    Conversation ↗ at the sheet's foot. Phone Triage: one fixed strip whose
    first row is the commitments as equal 44 px halves and whose second row
    is the quiet controls as equal targets; a menu opens across the strip's
    width, and the document keeps clearance beneath for the measured strip.
    Item pages have no fixed strip: the panel stands in the page beside the
    decision it answers.
- **Asks:** one full title and one metadata line (state, kind, effort, age).
  Opened: the ask's text and context first at the 592 px measure, the first of
  them in full ink at the reading size, then the response. Its margin holds
  three labelled groups divided by hairlines: Unblocks, Related (links named
  by report title), and From (the conversation's name and Open conversation
  ↗). Related links appear in the opened ask only. On a one-column sheet (a
  phone, a window under 1184 px, or the inspector open) the Related group
  leaves the margin and stands after the question and before the response as
  “Read report: <title>” links, so a report that must be read to answer is
  never below the form. In All an ask opens in
  place as a white sheet within the list. Resolution-only asks commit with
  direct buttons; answer options use radios followed by Send; choice alone
  never sends.
- **Full report:** an outlined control on the sheet's metadata line, “Full
  report ↗” with the `i` key shown on desktop. It opens the report beside the
  response on desktop (400 px response column, the queue hidden) and replaces
  the sheet on phones, with
  Close report and a standalone-page link. A Triage ask that names a report
  or delivery carries the same control (“Full report ↗” or “Full delivery
  ↗”) at the end of its metadata line and opens that item in the same
  inspector; an ask that names nothing has no control, and `i` opens nothing. Report and delivery internals keep
  their own layout and trust boundaries. A report reads current work first:
  the assessment, For you to do, Decisions and what changed, then the
  operation's asks. Open asks stand as rows under Related asks with their
  count; closed asks (resolved, withdrawn) fold behind one Closed asks
  control with its count, each state word in a column before its title.
- **Brief:** the date, then a register of four counted cells (Needs you,
  Decisions, Reports, Ongoing) that jump to their sections, and one solid
  Triage N items → button. From 641 px the register and the button share one
  row: the register fills the row up to the button, so the row's two ends
  align with the columns beneath. Each cell carries a small down arrow. Ongoing's
  cell names its off-track and at-risk counts on desktop; on phones the same
  words sit on one line under the register. Sections: the first five asks (and every blocking one)
  with one metadata line; the first six decisions with the agent's call in two
  lines; three reports to read; Ongoing shows exceptions only, with a link
  to all ongoing work. Every truncated list ends in a link to the whole list. Every
  row in every section is one format: from 641 px the title, then a
  right-aligned age and a trailing arrow, with the details and preview beneath
  the title; on phones the age is inline in the details. Two columns from
  1184 px: the left holds Needs you then Ongoing (what waits on the owner and
  what is off course), the right Decisions then Reports (the work to read).
  One column below that in the order Needs you, Decisions, Reports, Ongoing.
- **All:** views Open / With agents / Saved / Closed / Everything as quiet
  text tabs with a filled current view on desktop. Area and Time are themed
  native selects in the view row. Withheld items remain findable in these
  views, marked Withheld in the existing metadata line. Open lists Needs you, Decisions, Reports to
  read, Ongoing and a closed Not now disclosure. On phones the toolbar mirrors
  Triage's: one native Show menu of the five views on the left and a Filters
  icon button on the right that discloses the two selects in the flow (open
  while a filter is active; Clear appears only then). The phone section index
  is sticky with neutral counts and a 2 px ink underline on the current
  section. Every row shares one template: the title flush left, metadata
  beneath, one trailing glyph. An ask's glyph is a chevron and the row opens
  in place; staff work's is an arrow and the row is one navigation target with
  a preview line and a compact “Open ask” link when an ask depends on it. A
  metadata line never begins with its separator dot. Ongoing sits
  on the quiet inset surface with severity groups and a closed On track
  group. Quick actions appear on hover or focus from 641 px; touch users
  open the item.
- **Foot:** keyboard hints (J K step, I full report, Esc close) while
  triaging on a pointer device, and the Feedback link. The shared floating
  Feedback control is not shown on the review page; the link opens the same
  form. Report and delivery pages keep the floating control.
- **Counts:** the Triage count is asks plus Decisions: items whose place is
  `needs_response`. Reports to read and Ongoing are separate populations and
  are stated beside it ("34 items need a response · 15 reports to read · 3
  ongoing off course"). A query or filter narrows the same population in
  every place. All lists every retained item in Everything.
- **Completion:** a cleared queue draws a check, says “Nothing needs you.”,
  states how many were cleared this visit and offers the remaining reads or
  Brief. A search or filter that matches nothing says so without the check.
  With agents holds items he replied to until a newer version arrives. Item
  actions offer Undo and restore the selected item. Ribbon Field owns ask
  resolutions. Dismissed asks offer Undo and a Reopen action in Closed.
- **Motion:** 120 ms for presses and hovers, 200 ms for a step, 240 ms to
  settle, 420 ms for the cleared check. A sheet's contents arrive from the
  side they were called from (14 px, fading in); a settled sheet lifts 10 px
  and fades while the next is already usable; a meter tick darkens as the
  position advances; the place underline grows from its centre.
  Reduced motion removes all of it and no information depends on it.
- Reports: state and exact As of time (plus quiet `Domain · ~Xm` metadata
  when present), then the owner's tasks and decisions with the response panel
  beside the first decision (or after the tasks when there is no decision),
  followed by the full assessment and evidence. The assessment's Call is
  omitted when the report asks something, because the recommended choice
  states it. With an interactive document the page shows the summary, the
  response and the document, and folds the remaining evidence and sections
  under one **Written report** control. Task blocks have an inset surface and a graphite edge.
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
  `Domain · ~Xm` metadata under the title. On phones the complete summary
  precedes the choices, with a Decision anchor beside the timestamp. The
  decision column holds the shared response panel; the recommendation is its
  first choice and is not repeated as a paragraph. The panel stands in the
  page and no strip is fixed to the viewport. With an interactive document
  the Markdown write-up folds under **Written report**. Choices align to the
  first text line.

## Refinement rules

- Effort is `~N min`; elapsed age is `1h ago` or a date in every review view.
- Open asks sort by blocking, then overdue/deadline, then newest. Closed asks
  follow Ribbon Field's most recently changed order. Blocking is the first
  metadata token and the only red on an open ask.
- Every review list shares state · kind/domain · ~N min metadata in 13/18 px
  tertiary ink. In All an ask's line ends with its source context; Brief and the
  queue omit it; the opened ask names it under From.
- Labels in the sheet margin (Unblocks, Related, From, Why, Call, Since last
  version) are 13 px semibold secondary ink; their text is never the faintest ink.
- Decision and Ongoing rows show one 14/20 px secondary preview line; Brief
  decisions permit two. Reports to read preview their own summary, never the
  call. Backtick spans use inline code styling; unmatched
  backticks are removed in previews. Full packets retain the complete text.
- Desktop ages sit in a right-aligned column with tabular figures; phone ages
  are inline in the metadata. Each viewport shows age once.
- Routine kind words use tertiary ink. Attention names due, overdue, stale and
  at-risk states; critical names Blocking and failures; accent marks unread,
  links and focus. Counts stay neutral.
- Every menu and disclosure uses the same 12 px stroked chevron at 1.5 px.
- Triage action notices report the outcome and remaining count in one line and
  keep Undo for reversible item actions. Buttons press at 0.98 scale over 80 ms.
- Fields on phones use 16 px text so focusing one never zooms the page. Scroll
  padding keeps a focused control clear of the sticky toolbar and fixed strip.

## Components and signature

1. **The position meter.** Ten small ticks under the position readout, inked
   up to the item in hand. It keeps the graduated rule of the first design at
   the size of a reading: no handle, no band of its own.
2. **One sheet.** The only white surface on the ivory desk is the item in hand
   (and an ask opened in place), framed by a hairline. No nested boxes inside
   it beyond the option list and the note field.
3. **Main and margin.** Prose and response share one 592 px measure; the call,
   its reasoning, the measures and related reports sit in a margin of labelled
   groups divided by hairlines.
4. **One solid button per panel**, Reply outlined beside it, and deferrals as
   quiet text beneath. The phone Triage strip holds commitments and deferrals.
   One caption says which buttons reach the agent.
5. Underlined place tabs, a native queue selector, native radios and themed
   native filters. Blue remains for links, focus and unread; semantic colours
   name state only.

All style values live in tokens.css. The review page loads `tokens.css`,
`style.css` and `review_workspace.css`; report, delivery and embedded report
sheets load `review.css` and retain their existing grammar. `asks.js` and
`controls.js` are shared, so ask markup is styled in both sheets.
Controls have visible focus and phone targets of at least 44 px. Agent-built
content stays sandboxed without allow-same-origin. Assets are local except the
shared personal applications Feedback script and its isolated styles, loaded
from the private application hub on port 8447.

## Trust and text

Agent text, titles, full addresses, provenance, summary and material findings
are preserved verbatim. No text is shortened without a complete accessible
reading route. Brief excerpts have a complete reading route through the title; the
active packet preserves every passage. Background metadata may be disclosed.

## Conceptual model

### Objects

| Object | Key attributes | Actions | Appears in |
|---|---|---|---|
| Operation | title, latest summary, state, domain, impact, impact_note, deadline, read_minutes, effort_minutes, total_minutes, place, asks, response, rating, saved, withdrawn, decision count, needs-you count, origin, version count, unread, open asks | open, approve a decision's option, done, reply, not now, close with a reason, like, dislike, save, reopen; withdrawn by its agent | Review list, report page |
| Report version | state (with optional confidence), work_type, domain, impact, deadline, effort_minutes, decisions, needs-you, changes, notices, metrics, actions, sections, response fields | read, answer response fields, open another version | Report page |
| Delivery | title, summary, domain, impact, impact_note, deadline, read_minutes, effort_minutes, total_minutes, recommended default, decision, reversibility, confidence, links, document, attachments, category, agent, key or series, latest version, version count, unread, place, asks, response, rating, saved, withdrawn | read, approve (default or an option), reply, not now, close with a reason, like, dislike, save, open the conversation in Ribbon Field, reopen; withdrawn by its agent | Review list, delivery page |
| Delivery version | one immutable publication of a delivery; number, received time | read, open another version; responses are given on the latest | Delivery page |
| Interactive document | kind (retained document or address of an application), the item version it belongs to | use inside the item's page; follow its links in the same tab | Report page, delivery page |
| Document state | the value the document saved, save time, revision, saving version | saved and loaded by the document through the page; read by agents | Not shown; `read_responses.py` |
| Embedded application | address on the tailnet host, the item it was opened from | read inside the page's frame, go back, open on its own | Embedded view |
| Ask (owned by Ribbon Field) | kind, title, full question, choices, blocking, what it unblocks, thread | answer in place (choose and send, or write), resolve by kind with one tap and an optional note, not now, dismiss, reopen after dismissal, open the conversation | Review list, report page of its operation |

### Lexicon

| Term | Means | Never call it |
|---|---|---|
| Operation | A long-running effort with one living report | campaign, project report |
| Version | One retained report of an operation, or one publication of a delivery | snapshot, copy |
| Interactive document | Content an agent built that runs inside an item's page, in a sandbox | widget, app, plugin |
| Propose | An interactive document suggesting a response that the owner confirms or ignores | submit, respond, record |
| Delivery | Finished unrequested work handed to the owner | suggestion, notification |
| Ask | Something an agent needs from the owner, kept in Ribbon Field | decision, question, task |
| Asks something | A delivery with a decision or recommended default; a report with decisions or something that needs him | staff work, actionable, ready |
| Approve | Accept the recommended default or a listed option; sent to the agent | do it, submit, accept |
| Done | Say that the action an item named is finished; sent to the agent | mark done, complete |
| Reply | Send his words to the agent's conversation; the item waits with the agent | send, send & hold, custom response, discuss |
| Not now | Defer an item to a date; it returns then, or sooner when the ask changes | later, snooze, mute |
| Close | End an item with one reason: Noted, Already handled, Don't want this, No longer relevant | mark done, dismiss, archive |
| Dismiss | Decline an ask in Ribbon Field, which tells the agent. Asks only | close, archive |
| Reopen | Return a dismissed ask to Triage, with a note in its conversation | answer, restore a reply |
| Like, Dislike | A rating of how an item was written, kept as an example for writers. Never a response | approve, reject, vote |
| Save | Keep an item in the Saved view to come back to | later, bookmark, star |
| Withdraw | An agent removing the latest version of its own item, with a reason | delete, retract |
| Withheld | An agent holding a report version, delivery version, or open ask for later | Not now, withdrawn |
| Release | Return a withheld item to its usual place in review | reopen |
| Reports to read | Unread items that ask nothing | prototypes, exploratory, explore |
| Ongoing | Operations still running, grouped by state | standing, monitors |
| With agents | Items he replied to, until the agent publishes again | waiting, held |
| Conversation | The agent's Ribbon Field thread behind an item | discuss, thread |
| Selection message | Selected text sent to the agent behind an item, with Explain or the owner's own words | comment, ask, feedback |

## States

Empty, loading, failure, source-unavailable, earlier-version, Approved, With
the agent, Not now, Saved, Closed (with its reason) and Withdrawn states remain
explicit, as does a response that was recorded but did not reach the agent. Counts announce to
assistive technology. Errors preserve unsaved text. Reversible actions offer
Undo or Reopen. Reduced motion removes transitions; no information depends on
animation.

Ask and item metadata reflects the work awaiting review and the user's
response. Replies and approvals remain available when the linked Ribbon Field
conversation is closed.

Withheld items use the existing Triage sheet and response controls. The queue
menu offers **Withheld** with a count when items are available. The sheet shows
the agent's reason and an outlined **Release now** action. A hold ends on release, at
its stated time, or when the owner answers or closes the item. If the owner
already chose Not now, the sheet shows that date separately and an earlier
agent hold ends no later than that return time. Release clears
the hold and keeps the user's date. Unopened queues and review counts concern
work already available for attention.

## Report preferences

Preferences opens from the review header. Active instructions are editable in place. Proposed instructions show the applicable scope and condition, with supporting evidence and counterevidence in one disclosure. Accepting a proposal preserves its evidence. Wide screens place the active list beside proposals. Phones read active instructions first.

## Decision record

- 2026-12-24: **Each change reads in one pass: summary first, revisions marked
  word by word (round 2, reference-rethink).** The user still found change
  plans hard to parse after round 1: every row was a stack of Now, Proposed and
  Effect paragraphs, compared by eye, and a phone screen held one and a half
  rows. Blind critics asked for the decision first, about three rows per phone
  screen, labels that cost no line and the title as the only heavy line. A row
  is now its name, the agent's one-line summary, a word-level revision only
  where the values are close enough to mark, the note, and one facts line
  ending in Details, which holds the full values. An edited row leads with the
  user's own sentence, only the changed words marked, then quotes the words
  they replace; critics found struck
  and inserted words mixed in one paragraph hard to read as a statement of what
  will happen. A header total of removal sizes was tried and removed, because it
  came from numbers in the agent's prose. Showing a word diff of every pair was rejected:
  most agent rows rewrite the sentence, and marking two unrelated sentences is
  noise. It supersedes the always-visible value list and the closed "Agent's
  version" disclosure of round 1; the framed checklist, the checkbox column,
  the header and the footer remain.

- 2026-12-23: **An edited row states its consequence; the phone header keeps to
  one line (reference-rethink, round 5).** All three blind critics named the
  edited row as the only included change with no consequence in view: its effect
  sat behind "Agent's version". The row now shows Now, Your edit, the agent's
  effect labelled "Agent's estimate" (so it is never read as the verified effect
  of the edit), Your note, and the closed disclosure holding only the agent's
  original proposal; every row keeps that order. On phones the owner no longer
  wraps to a right-aligned second line: it trails the count as running text on
  every plan (a final review found it left out on one plan and shown on the
  next, so it is no longer omitted where the description names it).

- 2026-12-23: **A change plan's header states its outcome; skipped rows have
  Details (reference-rethink, round 4).** Blind critics found "4 of 6 changes
  included" did not add up to the rows on screen once the user had added one,
  and a skipped row whose title was also its disclosure. Three changes only: the
  header counts what will be carried out, added rows included ("5 changes
  included · 2 skipped · 1 edited · 1 added"), as one run of text that stays on
  one line where it fits; a skipped row's title is plain text and its
  description line ends "Skipped · Details"; and every row the user changed, a
  note-only row included, carries the ink edge inside the row. Everything else
  in the entry below stands.

- 2026-12-23: **Change plans read as a checklist in words (reference-rethink).**
  The user found plan diffs incredibly hard to parse. Blind critics named the
  causes: symbol-led action words in bold that looked like buttons, an Include
  box relabelled Skipped (an empty box beside "Skipped" reads "not skipped"),
  Remove meaning both an agent's deletion and dropping the user's own row,
  three value edges in one row from side-by-side states, an edited row whose
  effect described the version the user had replaced, phone titles squeezed by
  two controls, and the same owner on every row. The plan is now a checklist:
  a wordless checkbox in a left column, one value edge, plain kind nouns
  (named once in the header when a plan has one kind), Now and
  Proposed stacked rather than side by side, the agent's version and its
  effect together behind one disclosure, skipped rows whose title opens their
  values, a shared owner stated once, and counts in words everywhere. It
  supersedes the side-by-side states and the Include/Skipped label of
  2026-12-10; the framed surface and its quiet header remain.

- 2026-12-13: **Closure requires irrelevance or a landed fix; withholding preserves access.**
  A completed unread report can still contain useful findings and follow-up.
  Agents withdraw only clearly superseded material or fully landed mechanical
  work with no follow-up. All includes withheld work; Triage and Brief keep
  their active-attention queues. An agent hold cannot postpone an existing
  owner-selected return date.

- 2026-12-13: **An approval is recorded only by the service that sends it, and a page never runs earlier code.**
  On 2026-12-13 six approvals closed with their agents never told. The service
  worker answered from its cache first, so a device that had last opened the
  page on 2026-12-08 ran that day's scripts, whose Approve posted the response
  alone; the service recorded it because the rule of 2026-12-10 was enforced
  only by the page. The service now refuses an Approve or Reply on an item
  with a conversation unless the request carries the message to send or names
  the Ribbon Field request a paired browser queued, and answers that the page
  is out of date and must be reloaded; nothing is recorded and the card stays
  open. The worker fetches the page shell from the service and reads its
  cache only when the service cannot be reached, and replacing a cache-first
  worker reloads the pages it served. A page left open across a deployment
  reloads when nothing is in progress. A cache-first shell with a version
  number to bump was rejected: it depends on every deployment remembering
  the bump, and the first visit still runs the previous code. Listing every
  historical unsent approval as “not sent” was rejected: before 2026-12-09
  nothing was sent by design, and 31 quiet rows would bury the ones that
  need him.

- 2026-12-12: **Dismissed Ribbon Field asks can return to Triage.** Not now
  keeps its place in the phone action strip and opens the time choices.
  Dismiss moves below the response, behind a rule, with a caption that says
  it closes the ask and tells the agent. Dismiss stays on the sheet at phone
  width so it has its own touch target away from Not now. The existing notice
  offers Undo after dismissal. The phone's Show menu names the current view.
  In All → Closed, the expanded dismissed ask offers Reopen. Undo and Reopen
  wait for Ribbon Field to confirm the change before moving the ask. Ribbon
  Field keeps ownership of the resolution and records the reopen in the
  conversation.

- 2026-12-12: **A Triage ask opens its linked report where every sheet does.**
  When a report or delivery named a Ribbon Field ask (`decisions[].ask` or an
  `ask.link` into Status), Triage asked the question once, on the ask card,
  but that card had no Full report control, the inspector was forced shut,
  and `lead()` suppressed the link because the Related group already carried
  it; on a phone that group stood under every field and the fixed strip, so
  the ask looked unlinked. The ask card now carries the same inspect control
  at the end of its metadata line (`createAskRow`'s `metaControl`), the split
  pane opens `/operations/<id>?sheet=1` or `/deliveries/<series>?sheet=1`
  (the operation redirect keeps its query), `i` and Esc work as on every
  other sheet, and opening the report records the same `item_open`. On a
  one-column sheet the Related group moves before the response and names the
  item (“Read report: <title>”); a wide sheet keeps it in the margin. Nothing
  is stated twice in one view.

- 2026-12-11: **Brief posture (`posture: "brief"`), expandable interactive frames, and shared-thread ask isolation.**
  Operation status reports put tasks, change plans and decisions above narrative for already-running efforts the owner knows; applying that layout to an unfamiliar subject (a fellowship application) produced controls without context, three competing ask surfaces on one page, three Triage cards, 24 unrelated closed asks inherited from a standing agent's thread, dead local `/opt/projects/...` paths on phones, and a 3D canvas collapsed to 120 px with no way to open or expand it. Reports and deliveries now accept `posture: "brief"` (`build_status.py --brief`), which renders overview and clickable `links` first, full unfolded written context and options next, any supplementary interactive view, and a single decision block at the end without folding prose behind **Written report**. Every embedded interactive document renders a quiet toolbar (`Expand` / `Collapse` to `--embedded-application-height` and `Open full screen ↗` in a sandboxed tab), and full-viewport fixed/canvas drawings no longer shrink the frame to 120 px. `link_asks()` and `for_operation()` exclude conversations shared across multiple distinct items unless the ask explicitly links the item or matches `decisions[].ask`, and open asks already named on a decision mount beside that decision instead of repeating under **Related asks**.

- 2026-12-10: **A response reaches the agent before it is recorded.** On
  2026-12-10 an approval was recorded and its card closed, then the message
  failed and the agent never heard. Approve, Done and Reply are now sent first
  and written with `notified_at` in one step; a failure records nothing and
  keeps the card open, and Ribbon Field's reachability or an unpaired browser
  disables them up front across deliveries, reports and asks alike. Blanket
  tailnet-wide forwarding was rejected because the page token and Origin checks
  stop browsers rather than headless servers and VMs on the tailnet; instead,
  the Status service forwards for this Mac plus the four user-approved
  same-tailnet, same-owner (`DNSName` suffix and `UserID` matching `Self`,
  non-sharee) personal client devices listed in
  `~/.local/state/agent-status/peer_policy.json` (asks #161 and #162) so
  isolated iOS/Android/macOS containers work without per-browser pairing while
  headless tailnet hosts gain zero forwarding authority.
- 2026-12-10: **Change plans stay one framed surface.** The editable plan is
  one hairline-bordered surface with a quiet count header and a footer, because
  three blind critics scored that design 7.9 against 6.0 for the flat list it
  replaced, and a later version that flattened it into hairline rows on the page
  scored 6.9 against 7.8 for the framed one: phone pages grew about 60% taller,
  skipped rows lost their compact line, and placeholder cells ("Current None")
  added rows of nothing. The framed surface is kept with narrow corrections: a
  save line that always names the sending buttons, no Include on unchanged
  rows, one framing for Include and Skipped, a Details control on compact
  skipped rows, 44 px phone targets on the title line with a full-width
  metadata line and a 60 px phone label column, symbol-led action words in
  place of filled tags, and a disabled-outline Add that waits for a target and
  a proposed state. The bordered surface and its quiet header are the plan
  editor's exception to the rule against tinted panels on this page.

- 2026-12-10: **Change plan review ledger (reference-rethink).** Frame interactive
  change plans as a white ledger with a plain-language count bar, a stable
  two-column row header pinning explicit Include/Keep/Skipped and Edit controls
  at top-right, left-aligned action stamps distinct from provenance and
  semantic Edited state, hanging-label alignment for notes, effects and phone
  states, preserved superseded agent proposals, collapsed skipped rows, user
  additions ordered ahead of quiet unchanged reference rows, context-preserving
  inline forms with one solid commitment button, and phone Feedback moved to
  the page foot so it never covers row controls.

- 2026-12-08: Preferences opens from a sliders glyph after Notifications in
  the review header, with the same size, colour and hover as that button, so
  the header gains no new surface. Inferred preferences stay proposals: they
  take effect only after the owner selects Accept on the Preferences page.

- 2026-12-08: Unpaired asks and selected-text messages offer pairing in place,
  because Home Screen PWAs and in-app browser sheets have no editable address
  bar. Reuse native labelled fields, one solid Pair this browser button, and
  a quiet Open Ribbon Field fallback. Errors keep the pasted link; success
  replaces only unavailable controls, preserving the current item and drafts.
  Use existing spacing, typography and touch targets without a new surface.

- 2026-12-09: An ask listed without resolutions is offered Send and Dismiss, as
  Ribbon Field treats it. A structured decision listed that way had no Send, so its
  fields could not be submitted from Triage or All Streams.

- 2026-12-05: Service-generated pages share the quiet Feedback link for bugs and
  feature requests. It opens the shared form in a separate tab. Sandboxed and
  retained agent documents keep their existing script restrictions.

- 2026-12-03: Replace "Do it" with `Approve` (listed option) and `Send` (free-text `answered` resolution via `Custom response` or items without options, forwarding to Ribbon Field when linked), and enable text-selection annotations (`Explain` / `Question…`) directly on active Triage cards.

- 2026-12-02: Round 5 consolidates ask sources into metadata, restores 2 px text gaps, keeps desktop ages, renders inline code, quiets decision utilities, and expands severity rows in Brief with linked counts; full agent text and palette remain locked.

- 2026-12-02: **Refinement round 4.** Unify regular metadata and separate sources/calls; restore
  visible phone boundaries and response-column utilities; remove repeated Brief exceptions,
  standardize disclosure/navigation signifiers and compact phone action strips. Preserve the
  accepted grids, one-tap commitments, palette, counts and reduced-motion behavior.

- 2026-12-02: **Refinement round 3.** Restore direct ask resolutions; align Brief
  and All on the shared decision-first desktop grid and phone section order;
  theme single-row filters; distinguish ~N min effort from elapsed ages; replace
  the queue underline with a position meter and whole rows. Add the Brief
  exception and call previews, aligned footer utilities with a Discuss divider,
  small keyboard keys, momentum notices and reduced-motion-safe press feedback.

- 2026-12-02: **Refinement round 2.** Restore owner vocabulary and one blocking-
  first ask order; compact sticky queue and phone section navigation; put
  Standing beside the desktop main register; compress Brief into two independent
  columns; bring phone figures before the question; add immediate decorative
  progress, arrival, resolution and all-clear feedback. Preserve the winning
  two-column decision sheet, palette and complete reading routes.

- 2026-12-02: **ia-layout working desk.** Replace competing scope and filter
  chip layers with three clearly named places, a compact queue selector and
  labelled native filters. Share actionable-work classification across queue,
  overview and index. Put response beside context on desktop and before
  supporting material on phones, with persistent primary actions. Preserve
  every author-written passage through the active sheet or full report.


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

### Notifications · 2026-12-04

The header bell controls delivery of reports and asks. Its dialog reuses the review surface, native checkboxes, and the existing touch-height token. Report decisions retain their reading order and stay within thumb reach on mobile.

### Structured ask responses · 2026-12-08

Fields are attributes of an ask, rendered inside its existing response area.
Compact integer ratings use 44 px segmented buttons; wide ratings use a range
and number input with an explicit unset state. Optional boolean choices retain
unset, Yes and No. Required errors stay beside each field. Resolved values use
plain definition rows. The existing commitment strip owns submission.
The shared floating Feedback control moves into the existing response footer
while a structured response is open so it cannot cover answer targets; its
keyboard shortcut remains available.

### One sheet under a graduated rule · 2026-12-08

A holistic redesign of Triage, Brief and All (candidate reference-rethink),
keeping the palette, system sans, lexicon and every capability.

- Seed `jIPHQks7Qgu2XZfjpYObclnkCQebErEP8WhBklMw1h6UDl0LnLdkyLHFd4l6PuBsf0QiQGCLxPJD+YFVAUjUkiD8tMsC5flK11RReEzMbzdYhHymQfMpE1M9AXcWS6AL`.
  Its digit run 6060 set the 600 px class reading measure (592) and the cadence
  of small steps; 1111 suggested a tally of single strokes, one item at a time.
- Outside inspiration: a draughtsman's desk, one white sheet at a time under a
  machinist's steel rule. The queue rule is the signature drawn from it.
- Phone first: choices precede figures so comparable options are on the first
  screen; one fixed strip holds the solid button and the three commonest
  deferrals; the stepper has bounded icon buttons and states the count once.
- The opened ask has one metadata line, its text first at the reading measure,
  and labelled Unblocks, Related and From blocks. Related links left collapsed
  rows and Brief. Writing a reply makes Reply without resolving the solid button.
- Work that offers no choice commits with Mark done; Send sits with the note
  and takes the weight once words are written.
- Operation options split into a name and a rationale, both shown whole on
  every width.
- After a blind screenshot critique of the first pass: every rationale is whole
  on phones; the note's own action is quiet text until words exist; buttons in
  one row share a height; the ask's first text is full ink and Unblocks is
  secondary; the rule stands on the sheet edge at full width; options are one
  bordered list; phone All uses a Show menu and a Filters icon button; ask and
  staff rows share one template.
- The floating Feedback control is replaced on the review page by a link in
  the page foot, so it never covers content or an answer target.
- Depth: the 2026-12-02 rule against any shadow is relaxed for the sheet in
  hand and for menus only.
- The review page has its own stylesheet, `review_workspace.css`; `review.css`
  now serves report and delivery pages alone. The earlier ia-layout and
  refinement-round rules for the review page are superseded by the sections above.

### Commitments as buttons, figures above the question, a flat sheet · 2026-12-08 (round 2)

A refinement batch after the blind tournament, from the two critics who ranked
this design first.

- Key figures return to directly above the question on every one-column
  sheet; the desktop margin now reads Call, Why, measures, changes, in groups
  divided by hairlines, and widens from 248 to 280 px (desk 1280, queue 256,
  gap 32) with the 592 px measure kept.
- Send & Hold is again an equal outlined button beside Approve, in the phone
  strip and on desktop, not text in the note's footer. Deferrals are quiet
  text beneath a hairline; on phones Later, Snooze and Mark done form the
  strip's second row so the owner's commonest deferrals stay under the thumb
  without competing with the commitment.
- The full-width tick rule read as a draggable scale and added a band of
  chrome. It is replaced by a ten-tick position meter under the readout, which
  keeps the graduated signature at the size of a reading.
- Phone options list names only, each with a Details control that opens the
  whole rationale; wider sheets keep every rationale visible.
- Reply without resolving is an outlined control in a ruled footer of the
  note, introduced by “Sent with your answer, or”, so it is clear that a
  resolution sends the note too.
- The queue's titles are full ink; the item in hand is a quiet fill with an
  ink edge at the same weight. The sheet, menus and panels are framed by
  hairlines: the 2026-12-02 rule against any shadow is restored in full.
- Triage's count sits beside its tab on every screen; keys are shown in
  lowercase as bordered keys; Full report is outlined with its arrow.

### One Brief row, a composed Brief header, current work before closed asks · 2026-12-08 (round 5)

Four narrow corrections after the final check scored the page on four screens
the climb had not used. Nothing else changed; the phone Brief, All and the
ask screens are pixel-identical to round 2.

- Brief rows: Needs you, Decisions and Explore had lost the right-aligned age
  and the trailing arrow that Standing rows kept, so one screen had two row
  formats and ages did not line up. Every Brief row now uses the Standing
  row's format from 641 px (title, right-aligned tabular age, arrow; details
  and preview beneath the title), and the details line drops its age there so
  each viewport shows age once. Phones keep the age inline.
- Brief header: on the 1280 px desk the register stopped at the 592 px measure,
  16 px short of the column rule beneath and 400 to 510 px short of the Triage
  button. The register now fills the row up to the button at every width from
  641 px, so both ends of the row align with the columns.
- Brief columns: Needs you with Explore left about 670 px empty under the left
  column and put off-course monitors under exploratory reading. The left
  column is now Needs you then Standing, the right Decisions then Explore;
  the one-column order is unchanged.
- Report order: an operation's asks stood above For you to do, and closed asks
  were listed like live work. The asks now follow the current work, and closed
  asks fold behind one Closed asks control. The delivery page's server-rendered
  list folds its closed asks the same way and keeps its position.
- The chosen option: a quiet fill alone measured 1.19:1 against the sheet. The
  chosen row adds a 3 px ink left edge, a solid bar clipped to the list's
  corner and not a shadow, on every sheet.
- Rejected: narrowing Brief to 1120 px (its edges would leave the masthead's
  on the desk shared with Triage), and a hairline-framed register without a
  box (a second register style for the same four counts).

### One response model: asks or does not ask, one panel, stated delivery · 2026-12-08

The owner's notes on the page (twenty, the same day) named one fault many
ways: he could not tell what a button did, which buttons reached an agent,
why a card he had answered came back, or why the Triage count disagreed with
All. Usage data agreed: of 82 decisive responses in fourteen days, 39% were
made from the card alone, and ten items were answered on more than one
version.

- Placement follows one fact, whether the item asks something. The keyword
  classifier that sorted items into staff work, prototypes and standing work
  by their words (and by personal names) is deleted. `work_type` is an
  optional label an author may set; it places nothing, and the Work type
  filter is removed.
- Eight controls with overlapping meanings (Approve, Send, Send & Hold, Mark
  done, Later, Snooze, Dismiss, Discuss) become four on an item that asks
  (Approve or Done, Reply, Not now, Close with a reason) and three on an item
  that does not (Reply, Like and Dislike, Save). Later and Snooze merge into
  Not now, which always has a date. Mark done and Dismiss merge into Close,
  whose reason carries the difference.
- The page states which buttons reach the agent, and Approve, Done and Reply
  are sent at once. Close sends nothing: stopping work is said with Reply.
- A response stands until the ask changes. A new version with the same ask no
  longer returns an answered item to Triage.
- An item that asks nothing has no Done. Reading clears it.
- One component draws the response in Triage and on both item pages, which
  removes the navigation-bar buttons on reports and the fixed strip on item
  pages.
- An interactive document is always as tall as its content (the service adds
  the bridge when the document omits it), and the written report folds
  beneath it so the content is not shown twice.
- Agents can withdraw their own items, and a finished report that asks
  nothing closes once read.
- Like and Dislike appear only on items that ask nothing. On an item that
  asks, his approval, his Close reason and his reply are the signal.
- Rejected: an independent report writer (it would write without knowing the
  work; the author writes and a reader without context checks the card
  before publication), merging reports on one topic into one living report
  (held by the owner: two agents editing one report needs coordination that
  does not exist yet), and sending Close to the agent (a quiet closure must
  not interrupt work).
- A question is counted once. A report's decision or action that names a
  Ribbon Field ask is answered in that ask and is not asked again by the
  report. On the owner's inbox four reports would otherwise have waited for
  answers he had already given in eight asks.
- From a blind comparison of five screens before and after (the new page was
  preferred on three): on a report that asks nothing the panel moved from
  above the report to after it, the actions beside a question gained a label
  and moved below the choices, Reply is no longer dimmed while the note is
  empty, and the caption says "notify no one" in place of "stay on this
  page". Left alone: the order of facts and question in the Triage sheet,
  the three places the count shows, and a button label that repeats the
  chosen option.
- Measured in `status_metrics.py`: the share of responses made from the card
  alone, items answered on more than one version, the age of the oldest item
  waiting for a response, and ratings.

## Foreground reading measurements

Status records estimated active reading for each report version, delivery
version, and Ribbon Field ask. A Triage card and its full-report sheet share
one foreground clock. Selecting a visible item or returning focus starts a
30-second reading window. Pointer, keyboard, and scrolling interactions can
extend it. Hiding the page, leaving focus, or switching items stops the
interval. Passive reading past the window requires another interaction.

The Review API and `read_responses.py` return a nested `reading` record with
`active_dwell_ms`, `view_count`, `first_viewed_at`, `last_viewed_at`, and
`dwell_before_decision_ms`. First and last times are receipt timestamps.
The decision field captures cumulative measured reading at the latest
successful Status submission. Earlier versions have their own totals. An
item with no recorded view has zero views and no timestamps. An individually
addressed measurement is available from `/api/reading/{kind}/{id}` or, for
an ask, `read_responses.py --ask NUMBER`.

The inbox stores the measurements in `usage/reading.sqlite3`. Each view
carries an anonymous identifier and an increasing elapsed counter, so repeat
requests cannot add the same interval twice. The data contains no input
contents, pointer positions, titles, notes, or answers.

The private policy supplies `trusted_peers` (DNS labels) and `feedback_origin`
(the HTTPS App Hub origin on port 8447). On restart an absent or invalid policy
limits forwarding to the host. Owner, suffix and IP snapshots are diagnostic
only. Resolve addresses and check the owner and suffix against live Self on
each refresh. Never use historical addresses as grants.
