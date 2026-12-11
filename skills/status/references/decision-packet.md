# Decision-packet contract

A report or proactive delivery is a **decision packet**, not an activity log.
The principal runs many operations across hundreds of threads and reads the
review page—often on a phone—to decide what to approve, redirect, or ignore
without dropping down to the thread level. His attention is the scarce input:
every unnecessary minute spent reconciling contradictions, auditing hidden
assumptions, or looking up options is a tax on every other operation.

This contract defines **what a packet must accomplish**, not a single rigid
template. Let the work choose the posture and blocks; let the criteria below
judge whether the packet is ready to publish.

## 1. Choose the posture to fit the work

Do not force every report into the same shape. Pick the posture that matches
what the principal actually needs from this update:

| Posture | `posture` / `work_type` | When to use | Lead with |
| --- | --- | --- | --- |
| **Opportunity / application brief** | `"posture": "brief"`, `work_type: "staff_work"` or `"exploratory"` | Introducing an external opportunity, grant/fellowship/job application, vendor comparison, or pre-start plan where the principal does *not* yet have shared context | 2–3 sentence plain-English overview + clickable primary `links`, then unfolded requirements & approaches (`sections`), then **at most one** `decisions` block at the bottom |
| **Decision packet** | `work_type: "staff_work"` | The principal already shares context on an active operation and must choose among alternatives, approve spend/risk, or authorize an irreversible step (e.g., AWS cost cuts, choosing a vendor/entity, launching a paid test) | Verdict + BLUF, then `decisions` (or `recommended_default` + `decision`), contrastive options, reversibility, confidence, key assumptions |
| **Operation pulse** | `standing` | Routine material change on an active operation with no strategic decision needed | `state` + BLUF, `changes`, `needs_you` (pure tasks, if any), key `metrics` with targets/trends, `workstreams` or `timeline` |
| **Blocker / escalation** | `staff_work` or `standing` | An operation is `blocked`, `off_track`, or a core assumption broke | `state` (`blocked`/`off_track`), what broke and what it costs, `decisions` with pivot/stop/fix options and a clear recommendation |
| **Research / exploratory showcase** | `prototype` or `exploratory` | Proactive research, exploratory lab sprint, unsolicited prototype, or synthesis with no urgent decision gate | Plain-English hook + what the 1–2 strongest results physically do, concrete demo/evidence/links; move extra prototypes or brainstorms to attachments/appendix and **omit `decision` ceremony** |

Always tag the item's `work_type`, `domain` (`income` | `infra` | `research` | `learning` | `life` | `meta`), `impact` (`high` | `medium` | `low`), `effort_minutes`, and `deadline` (when applicable) so the review page groups, prioritizes, and filters it accurately.

A single operation report may shift postures across versions as the work moves
from execution to a decision gate. **Do not force exploratory R&D into a
Decision Packet:** a principal cannot approve an unfamiliar prototype before
understanding the premise and seeing whether it resonates.

## 2. Seven criteria every decision-bearing packet must satisfy

Grounded in *Completed Staff Work* (Lerch, 1942), Army BLUF (AR 25-50), ODNI
ICD 203 Analytic Tradecraft Standards, Amazon Type 1 / Type 2 reversibility
(Bezos, 2015–2017), Minto's Pyramid Principle, Nygard ADRs (2011), and
2024–2026 HCI research on verification-cost errors and contrastive
explanations.

### Criterion 1 — Completed staff work: advise, do not delegate homework
Present a finished recommendation the principal can approve, modify, or
reject—not an open question that forces him to research options.
- **Pass:** Names the single recommended course of action and why; if the
  principal must act, every prerequisite he does not hold (prices, links,
  tradeoffs, drafts) is already assembled.
- **Fail:** `"Choose and activate the serviceable imprint address (15-25 min)"`
  with zero options, prices, or recommendation; or a delivery with `decision`
  and no `recommended_default`.
- **The Lerch test:** *If you were the principal, would you sign this decision
  today without opening another tab or thread?*

### Criterion 2 — Plain-English BLUF and single-source-of-truth (comprehension before choices)
Lead with the governing answer and bottom line in everyday words (at most 60
words for an operation `summary`, 80 words for a proactive delivery `summary`).
Put supporting numbers, timelines, and option comparisons in their dedicated
blocks or write-up—never duplicate a 150-word stat dump in both `summary` and
body.
- **Plain English before options (the Cold-Reader Test):** BLUF fails if you hit
  the word budget by packing unexplained codenames or cross-domain metaphors
  into the summary and immediately opening `--document` with an **Options &
  Tradeoffs** table. Before publishing, ask:
  1. *Could a reader who forgot this thread explain what each item physically
     does from the title and summary alone?*
  2. *If you deleted every clever metaphor or invented codename, would it get
     shorter and clearer?*
  3. *Is there a real decision here, or just an exploratory demo that shouldn't
     have a decision table at all?*
- Every option in `decision.options` must be a **distinct alternative** to
  `recommended_default` (the review page already shows `recommended_default` as
  the first choice).
- The recommendation in the header (`recommended_default` or
  `decisions[].recommendation`) and the body prose must agree completely.

### Criterion 3 — Contrastive options and honest tradeoffs (ADR + CHI 2025)
Research on human-AI decision making (Buçinca et al., CHI 2025) shows that
unilateral justifications induce overreliance, whereas **contrastive
explanations**—why the recommended choice beats the realistic runner-up—preserve
principal judgment. Following Nygard ADRs, state positive, negative, and
neutral consequences.
- List at least **2 realistic options** (including doing nothing / waiting when
  credible) whenever a real choice exists.
- Give every option its concrete **upside** and **tradeoff** (cost, delay,
  risk, lock-in, or effort). Never pad with strawmen.

### Criterion 4 — Reversibility first (Type 1 vs. Type 2 doors)
Scale rigor to the cost of being wrong (Bezos, 2015). Mark every decision or
actionable delivery with one of three levels:
- `reversible` — Two-way door; easy to undo at near-zero cost (default for
  routine branches, reversible config changes, drafts). Keep the packet short.
- `costly` — Reversible only with real time, money, downtime, or reputation
  cost (e.g., resizing live infra, canceling a paid subscription, publishing
  public offers). State the rollback cost in `reversibility_note`.
- `irreversible` — One-way door (e.g., deleting cloud resources or data,
  sending external outreach/money, legal filings, closing accounts). **Must**
  state `assumptions` and `if_wrong`. On the review list, irreversible
  deliveries withhold one-click hover `Approve` so the principal opens the packet.
- **Never hide a conditional or irreversible item inside a "safe" bundle.**
  Split unconditional reversible actions from conditional/destructive ones.

### Criterion 5 — Calibrated confidence, separate from probability (ICD 203)
Following ODNI ICD 203 Standard 2, **never conflate confidence in your
analysis with the likelihood of an event**, and **never rate `confidence: "high"`
just because local unit tests or linters passed**.
- *Confidence* (`high`, `moderate`, `low`) rates the **quality and completeness
  of your evidence that the claim or recommendation holds in the real world**
  (e.g., `high`: verified against live billing and dry-run; `moderate`: based on
  24 h telemetry, untested under peak load; `low`: script tests pass locally,
  but behavioral/user impact is unvalidated).
- *Likelihood / chance* belongs in the claim itself (e.g., *"Low chance of
  hitting $1,000 by midnight"* is an outcome forecast; you can have **high
  confidence** that the chance is low).
- State `confidence_basis` in one concrete clause: what was verified directly
  vs. inferred or untested.

### Criterion 6 — Explicit linchpin assumptions and falsifiers (ICD 203)
Separate directly observed evidence from assumptions and judgments (ICD 203
Standard 3). For any `costly` or `irreversible` decision, or any `at_risk` /
`off_track` judgment:
- List the 1–4 **linchpin assumptions** that would break the recommendation if
  false.
- State **`if_wrong`**: what happens if the recommendation or a key assumption
  fails, and what signal would tell us to reverse or pivot.

### Criterion 7 — Low verification cost and clean boundaries (FAccT 2026)
Recent oversight studies (Dhanorkar et al., FAccT 2026; Crescitelli et al.,
2026) show that smooth, authoritative prose raises **Verification-Cost Errors**
by inviting eyeballing and hiding unverified gaps.
- **Zero hidden scope:** Every concrete action or target the principal is
  approving (every bundle item, LaunchAgent, resource, or spend item) must be
  explicitly explained and verifiable in the packet body. Never slip an
  undiscussed item into `recommended_default` or `decision.options`.
- **State what was done vs. left untouched:** Distinguish executed work,
  prepared/staged work, and untouched boundaries (especially for proactive
  work).
- **Name things cleanly:** No raw internal IDs (`acct_...`, `i-...`, hex thread
  IDs) in prose; verify dollar figures survive shell quoting; remove stale chat
  reply instructions (`Reply "bundle" to approve`).
- **Proposal and verified facts only—zero internal draft, critic, or prompt-grading narration:**
  Do not recount unpublished first drafts (`v1 → v2`), internal model critiques,
  blind refutations, PII/secret grep counts, public-surface safety checks, or
  intermediate prompt iterations. Internal review happens before publication;
  the principal sees only the finished proposal and real-world state changes.
  Never put unpublished draft diffs or informational comparisons inside
  `plan_diffs`, whose rows carry live `Include` / `Edit` execution controls, and
  never pass unclickable local filesystem paths (`/opt/projects/...`) in `links`,
  `sources`, or `decisions[].link` (use external `https://` URLs or
  `publish-document` private Tailscale `/reader` links).

## 3. Verification before publishing

Rely on the seven criteria above and the deterministic checks in
`scripts/report_checks.py` (run automatically **before** writing/publishing by
`build_status.py` and `publish_delivery.py`, or standalone with `--check`).

- **Blocking vs. advisory gates:** Clear mechanical defects (hard summary cap
  >75 words on reports / >95 words on deliveries, `decision` without
  `recommended_default`, duplicated options, missing `reversibility` or
  `confidence` when asking for a decision, raw IDs in headers/prose, chat-reply
  residue, unexplained reverse-DNS targets, decisions hidden in `needs_you`, or
  irreversible decisions without `assumptions`/`if_wrong`) **block publication**
  unless `--force` is passed with a reason. Editorial checks (target summary
  length 60/80w, premature options tables before explanations, stacked
  Title-Case jargon or opaque `Seed N` labels, long prose blocks) print as
  advisory warnings—fix them or have a concrete reason before shipping.
- **A fresh reader checks the card:** Before publishing anything that asks
  something, print the card with `scripts/card_text.py --document` (or
  `--delivery-document`) and give only that text to a reader with no context
  (a new subagent or a separate model call). Ask it what is being asked, what
  exactly happens on Approve, and what it could not tell. Fix the card until
  its answers match your intent. You remain the writer; the reader stands in
  for a person without your context. (Owner decision 2026-12-08, replacing the
  2026-11-23 decision against a judge pass: 61% of his responses needed the
  full report open, and he approved a bundled card whose second half he had
  not understood.) The check is a way to see your card as he will, not a gate
  with a pass mark: in a first test on 59 answered cards, two readers' verdicts
  did not predict which cards he opened in full, while both found that about
  half the cards bundled separable actions under one Approve. Use what the
  reader says it could not tell and what it found bundled; his likes, dislikes
  and Close reasons are the measure of whether cards improve.
- **Layout check when structure changes:** For an operation's first report or
  a structural visual change, verify the rendered page with
  `scripts/capture_report.py` (see `references/briefing.md`).

## 4. Concrete before / after examples (from live reports)

### Example A — Proactive delivery: AWS bill reduction (why the best delivery still took 5 minutes)

**Before (Nov 22 live delivery):**
- `summary`: 150-word wall repeating 17 cost numbers that also appeared verbatim
  in `document.md`.
- Contradiction: `recommended_default` was `"Execute safe bundle (items 1-6) +
  AWS Budget"` (no Langfuse change), while `document.md` said `"My lean: resize
  to t3.large after a day of memory readings"`, AND `decision.options[1]`
  (`"Bundle only, keep Langfuse as is"`) duplicated `recommended_default`.
- Hidden risk: Item 4 (`"Delete Datadog stack — only if you no longer use
  Datadog"`) sat inside an unconditionally labeled `"safe bundle"`, forcing the
  principal to audit all 6 items manually.
- Stale chat residue: bottom of `document.md` still said `Reply "bundle" to
  approve 1–6`.

**After (Decision-packet delivery):**
```json
{
  "title": "Cut AWS bill 29% ($44/mo) with 5 unconditional cleanups",
  "summary": "Live AWS audit found $151/mo current run rate and $44/mo in verified idle waste (5 stopped/unattached resources plus a $100 budget alert). Two further cuts—deleting the Datadog stack ($12/mo) and downsizing Langfuse ($30/mo)—carry active-use or memory risk, so I separated them.",
  "recommended_default": "Clean up the 5 verified idle resources and add a $100 AWS Budget alert (saves $44/mo; leaves Datadog and Langfuse untouched).",
  "decision": {
    "question": "Approve the 5-item cleanup now, or also include Datadog / Langfuse?",
    "options": [
      "Include Datadog stack deletion too (saves $56/mo total; confirms Datadog is unused)",
      "Include Datadog deletion + downsize Langfuse to t3.large after 24 h memory check (saves ~$86/mo)",
      "Hold: review itemized cost table first"
    ]
  },
  "reversibility": "costly",
  "reversibility_note": "Snapshot/volume deletions cannot be undone after removal; snapshots are backed up first for 7 days.",
  "confidence": "high",
  "confidence_basis": "Verified directly against AWS Cost Explorer, EC2/EBS state, and CloudWatch 30-day metrics.",
  "category": "Money"
}
```
And `document.md` starts with a compact 3-row **Options & tradeoffs** table,
splits the itemized resources cleanly into **Included in safe default (5 items)**
vs. **Excluded conditional cuts (Datadog, Langfuse)**, states the 2 linchpin
assumptions and rollback plan, and omits `Reply "bundle"`. Principal review
drops from ~5 minutes to under 60 seconds.

### Example B — Operation report: HoldCo EU e-invoice preflight (delegated homework → completed staff work)

**Before (Nov 23 v9):**
- `needs_you[0]`: `"Choose and activate the serviceable imprint address (15-25
  min including provider identity/payment if Firmenhafen)"`
- Zero options, prices, legal tradeoff comparison, or recommendation. The
  principal had to open the thread to figure out what Firmenhafen is, what
  alternatives exist, and what they cost.

**After (`decisions` block in report opening):**
```json
"state": {
  "level": "blocked",
  "label": "Waiting on legal imprint address choice to unlock EU preflight",
  "confidence": "high",
  "confidence_basis": "German §5 DDG requirements and provider pricing verified from primary pages Nov 23."
},
"decisions": [
  {
    "question": "Which serviceable German imprint address should we activate for the EU e-invoice preflight?",
    "recommendation": "Activate Firmenhafen Basic (€9/mo, monthly cancel) today.",
    "why": "Beats a full virtual office (€49+/mo) on burn rate while satisfying German §5 DDG serviceable-address rules for B2B SaaS; beats using a personal address by avoiding public home-address exposure.",
    "reversibility": "reversible",
    "reversibility_note": "Monthly billing; can migrate to a GmbH address later with one imprint edit.",
    "confidence": "high",
    "confidence_basis": "Verified Firmenhafen terms, §5 DDG summons-serviceability requirement, and 24 h activation SLA.",
    "effort": "15-25 min (identity check + card)",
    "unblocks": "Public landing page, imprint compliance, and first 20 outreach sends",
    "options": [
      {
        "label": "Firmenhafen Basic (€9/mo)",
        "recommended": true,
        "summary": "Summons-serviceable commercial address with mail forwarding, active in 24 h.",
        "upside": "Lowest compliant burn (€9/mo, cancel anytime); keeps personal address private.",
        "downside": "Requires 15 min KYC check and card checkout by you."
      },
      {
        "label": "Full virtual office / coworking address (€49-79/mo)",
        "summary": "Commercial address plus business registration eligibility.",
        "upside": "Supports future GmbH incorporation without changing address.",
        "downside": "5-8x higher burn before we have any validated EU demand."
      },
      {
        "label": "Pause EU preflight until first paid signal in US",
        "summary": "Do not activate an imprint address this week.",
        "upside": "Zero cash and zero time spent now.",
        "downside": "Delays EU e-invoice demand probe indefinitely."
      }
    ],
    "assumptions": [
      "Preflight only collects waitlist/pilot replies and does not execute binding German contracts before entity formation."
    ],
    "if_wrong": "If German B2B buyers reject a non-GmbH imprint, cancel Firmenhafen at month-end (€9 total loss) and reallocate to US offers."
  }
]
```

### Example C — Proactive delivery: Disk & Memory Guardian (Verification-Cost Error fixed)

**Before (Nov 23 live delivery):**
- `summary`: 176-word wall.
- Verification-Cost Error: `recommended_default` bundled stopping
  `com.rquinonez.ribbon-field-tunnel` and `decision.options[1]` offered
  archiving 6 retired LaunchAgents—**neither of which appeared anywhere in
  `document.md`**! Clicking `Approve` would have stopped a tunnel service the
  write-up never explained.

**After (Decision-packet delivery):**
- `summary` (58 words): States what was already cleaned safely (zero-risk
  caches), what remains (4.8 GB recoverable + 1 stale tunnel agent), and the
  bottom-line ask.
- `reversibility`: `"reversible"` (`"Unloading a LaunchAgent or moving plists
  to ~/Library/LaunchAgents.disabled can be undone with launchctl load."`)
- `confidence`: `"moderate"` (`"Confirmed ribbon-field-tunnel has 0 active
  connections over 24 h, but have not tested remote phone reconnect while
  stopped."`)
- `document.md`: Includes an explicit **Every target included in approval**
  table listing `com.rquinonez.ribbon-field-tunnel` and each of the 6 retired
  LaunchAgents with PID, last active time, purpose, and exact rollback command.
  `check_delivery()` passes with zero warnings.

### Example D — Exploratory lab sprint: Holiday Lab (jargon + premature decision theater → plain-English showcase)

**Before (Nov 25 live delivery — passed mechanical checks, failed the reader):**
- `summary` (67 words): Packed 4 unexplained invented proper nouns (*Dynamic
  Instruction Gate*, *Reversible Browser Tab Quarantine*, *Ulysses Actuator
  Bus*, *Proof-of-Life Kernel*) into one sentence without saying what any of
  them physically do.
- Premature decision ceremony: Opened `document.md` with a 5-row **Options &
  Tradeoffs** table asking the reader to choose among those 4 unexplained tools
  plus *"Seed 3 (Hyperstition Escrow)"* and *"Seed 4 (Ritual Compiler)"*—before
  explaining what was built (`## What Was Done` sat *below* the options table)
  or what the seeds even were (defined at the bottom of the page).
- Inflated confidence: Set `confidence: "high"` because 15 unit tests passed,
  not because the behavioral tools were validated on real habits.

**After (Exploratory showcase — plain-English BLUF, no fake decision ceremony):**
```json
{
  "title": "You made 802 git commits in 14 days: a prototype dashboard comparing coding velocity against real-world outcomes",
  "summary": "A read-only scan of six repos showed 802 commits in 14 days (221 on Nov 22 alone)—making it easy to stay busy coding while neglecting revenue or social goals. I built an interactive local dashboard that plots daily commits next to real-world milestones and fades out unvalidated side ideas. Three smaller focus scripts (tab saver, coding-nudge banner, thermal reminder slips) are attached; nothing live was touched.",
  "category": "Projects"
}
```
And `document.md` opens with a 3-sentence plain-English walkthrough of the
single best prototype (the commit-vs.-outcome dashboard), points straight to
the interactive demo below, tucks the other 3 small scripts and 5 brainstorm
seeds into attachments/appendix, and omits the 5-way options matrix altogether
until the reader actually expresses interest.
