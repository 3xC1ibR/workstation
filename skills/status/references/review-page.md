# Review page

The skill's own page shows operations and proactive deliveries from every
agent, provider, and project directory on this host, and reads open asks from
Ribbon Field. It has no Ribbon Field dependency: without Ribbon Field it shows
reports and deliveries and states that asks are unavailable.

The page has three places.

- **Triage** shows one item at a time. Its count is the number of items that
  need a response and nothing else: open asks from Ribbon Field, and reports
  and deliveries that ask something he has not answered. A second queue,
  **Reports to read**, holds unread items that ask nothing; it is a feed, never
  a debt, and reading an item clears it.
- **Brief** is the short daily reading of what changed.
- **All** lists everything in sections: **Needs you** (asks), **Decisions**
  (items that ask something), **Reports to read**, **Ongoing** (operations
  still running, grouped by state) and a collapsed **Not now**. Its views are
  Open, With agents, Saved, Closed and Everything; search and the Area and time
  filters apply to the whole page.

Where an item appears follows from one fact: whether it asks something. A
delivery asks when it has a `decision` or a `recommended_default`; a report
asks when it has `decisions` or `needs_you`. An entry that names a Ribbon
Field ask in its `ask` field is not asked a second time: the ask is listed,
counted and answered once, and a report whose every entry names an ask is a
report to read. The service computes one `place` for each item:

| `place` | Meaning |
| --- | --- |
| `needs_response` | Asks something he has not answered |
| `unread_report` | Asks nothing, is not ongoing work, and he has not read the latest version |
| `ongoing` | An operation still running (on track, at risk, off track, blocked or paused) that asks nothing |
| `with_agent` | He replied and the agent has not published since |
| `not_now` | He deferred it to a date that has not arrived |
| `closed` | Answered, closed, read with nothing asked, withdrawn, or finished |

**One set of controls.** The Triage sheet, a report's page and a delivery's
page show the same response panel. On an item that asks something: **Approve**
(or **Done** when it names an action and no choices), **Reply**, **Not now**
with a date, and **Close** with a reason. On an item that asks nothing:
**Reply**, **Like**, **Dislike** and **Save**. Under the buttons one line says
which of them reach the agent now: Approve, Done and Reply are sent to the
agent's conversation; Not now, Close, Like, Dislike and Save notify no one.
A report that asks nothing shows the panel after the report, so it is read
before it is rated.
SKILL.md lists what each control records.

**When an item returns.** A response stands until the item asks something it
did not ask when he responded. A new version with the same ask leaves an
approved, closed or deferred item where it is; a version with a new or changed
ask returns it to Triage. A Not now item also returns on its date, and an item
he replied to returns on any new version.

**Withdrawn items.** An agent can withdraw the latest version of its own item
with `scripts/withdraw_item.py`. The item shows "Withdrawn by the agent" with
the reason and leaves the open lists until a newer version is published.

Opening an operation shows its latest report with a version menu for earlier
versions and, above the report, the open asks from that operation's
conversations and workspace. Reports with response fields are answered in the
report; see [responses.md](responses.md).

The page is a host for what agents build. A report version or a delivery may
carry one interactive document, shown inside the item's page under the summary
and response controls, in a sandbox that never has the page's origin. With an
interactive document the page shows the summary, the response panel and the
document; the rest of the written report is folded under **Written report**.
See
[interactive-documents.md](interactive-documents.md).

## Links stay in the page

Only another website opens a new tab. Everything on this host opens in the
same tab with a way back:

- A link to a report, a delivery, or an attachment opens that page. An address
  written for the tailnet host or for `127.0.0.1` leads to the same page on
  the address in use.
- A link to another application on the tailnet host (a plain path outside the
  review page, such as `/thanksgiving/`, or a full address there) opens
  `<page>/embedded?address=/thanksgiving/&from=<item-id>`: the page's frame
  with a link back to the item and "Open on its own", around the application
  in the same sandbox as an interactive document. When `from` names the item
  whose interactive document is that same address, the view keeps that item's
  saved document state, as the item's page does; otherwise it keeps none. On
  the local address, where the application is not served, that view links to
  itself on the tailnet address.
- An address on the tailnet host that cannot be framed (its root, or one with
  a query or fragment) is an ordinary link in the same tab.
- A bare path is a file of the Mac, shown as text with Copy path, when it
  begins with a directory that exists on the Mac or ends in a file suffix
  other than `.html`. Without a recorded tailnet address every bare path is a
  file.

This applies to Markdown write-ups and attachments, delivery link lists,
report sources, addresses in asks, and links an interactive document asks the
page to open.

## Open the page

```sh
python3 -B <skill-directory>/scripts/status_server.py start
```

Use the printed address, normally `http://127.0.0.1:8766/`. The service starts
detached from the invoking agent and reuses a running service for the same
store. It binds only to this machine. `--port` chooses another port; it never
replaces another service occupying that port.

On macOS, keep the page available after login with:

```sh
python3 -B <skill-directory>/scripts/status_server.py install
```

This installs `~/Library/LaunchAgents/com.workstation.status.plist`. The log is
`<inbox>/viewer/service.log`. Run `install` again after a skill update: it
reloads the service and preserves reports, deliveries, responses, and the
recorded public address. To stop login startup, use
`launchctl bootout gui/$(id -u)/com.workstation.status`, then remove that plist.
If an earlier or manually started Status process occupies the port, `install`
says so: confirm with `lsof -nP -iTCP:8766 -sTCP:LISTEN` that it is
`status_server.py` for this inbox, stop that specific process, and the login
service starts by itself. Do not stop unrelated processes.

The page's service worker fetches the page, its scripts and its styles from the
service on every visit; the service answers an unchanged file with 304. The
worker's cache is read only when the service cannot be reached, so the first
visit after a deployment runs the deployed code. `GET /api/review` carries
`assets`, a tag of the page code as deployed; a review page that loaded under
another tag reloads once nothing is in progress (no pending response, no
written note, no open menu).

For development, run `serve --inbox /temporary/inbox --port 0` in a terminal. It
prints its address and stops with Control-C. Only `install` records the public
address used in printed links; a development `serve` never changes it. Production and test data must use
separate inbox directories.

## Another device on the tailnet

The service listens on loopback only. To read and respond from a phone, relay a
path of the machine's Tailscale address to it and tell the service that address:

```sh
/Applications/Tailscale.app/Contents/MacOS/Tailscale serve --bg --set-path /status http://127.0.0.1:8766
python3 -B <skill-directory>/scripts/status_server.py install --public-url https://<machine>.<tailnet>.ts.net/status
```

`tailscale serve` is reachable only from the user's tailnet. Add this one path;
do not change other serve entries, and never use `tailscale funnel`, which is
public. The service then accepts that host besides loopback, prefixes links and
assets with the path, and accepts writes from that origin with the page token.
Other applications served from the same tailnet host share its origin: opened
at their own address they are trusted with this page and with Ribbon Field.
Shown inside the review page they run in a sandbox without that origin.
`publish_delivery.py` and `build_status.py`
print the public address of each item when one is recorded. Remove the relay
with `tailscale serve --set-path /status off`.

Ribbon Field links (`agentcoord://thread/<id>`) open Ribbon Field on the device
where they are tapped. File paths in a delivery exist only on the Mac; retained
documents and attachments are readable everywhere.

## Registration

`build_status.py` registers every generated report by default. Provide actual
`--workspace`, `--agent`, `--provider`, and, when known, `--thread-id` metadata,
and `--operation` for an operation that spans conversations or worktrees. The
thread ID defaults from the agent environment when available. Unknown metadata
remains unknown.

The default inbox is `~/.local/state/agent-status/inbox`. `AGENT_STATUS_INBOX`
selects another directory for producers; the service accepts the same variable
or `--inbox`. All producers and the service must use the same inbox.
Registration works while the service is stopped. New items appear while the
page is open or when it is refreshed.

Report versions are immutable. Registering the same document and origin again
preserves the original copy and its dismissal. A changed report is a new
version of its operation, even when the agent reuses its output filename.
Removing the original file does not remove its retained copy.

To register an existing report without changing its observations:

```sh
python3 -B <skill-directory>/scripts/register_status.py /path/status.json \
  --html /path/status.html --workspace /absolute/project/path \
  --agent stable-agent-name --provider claude --operation operation-key
```

Do not register test fixtures or previews as operational reports. Do not change
`generated_at` merely to make an old report look current.

## Operation identity

Every report belongs to one operation, identified by the first of these that
its origin records:

1. the explicit operation key (`--operation`), the same on every workspace;
2. the workspace with the stable agent name;
3. the workspace with the originating conversation;
4. the workspace with the report title.

Reports registered before operations existed group by rules 2 to 4 without
being rewritten. An agent that changes its name or workspace starts a new
operation unless it passes the same explicit key.

## Asks from Ribbon Field

Ribbon Field owns asks. This page never stores an ask or an answer.

**Reading.** The service runs `agent-coord ask --list --all-sessions --status all`
and keeps the listing in memory. A page refresh never waits for that command:
it receives the last listing at once, and a listing older than about 20 seconds
is renewed by one background read. Only the service's first read and the read
after an answer given on the page wait for Ribbon Field. It finds
the command at `AGENT_COORD_CLI`, then `~/.local/bin/agent-coord`, then `PATH`.
The queue includes open, unsnoozed asks. Report and delivery pages show related
asks with their current status. **Open ask** opens the question and its response
controls. Resolved, withdrawn, and snoozed asks link to their conversation.

File a related Ask with the Status URL in `--link`, or in `--context` if the
link points to the place the user acts. On an Ask, explicit references come
first, followed by matching conversations. Each link opens the latest version.
An otherwise unmatched Ask can use the existing single-operation workspace match. A row leads with one line (the question's first line, or its first
sentence when that line is long); opening the row shows the whole question,
what it unblocks, and the agent's context, with web addresses as links. When
the command is missing, too old, slow, or failing, the page states that asks
are not shown and why; it does not show an empty list.

**Answering.** The page offers the resolutions Ribbon Field lists for the
ask's kind (choices and free text for a decision; Done or Not done; Approve or
Decline; Accept or Request changes; Grant or Decline), an optional note,
Not now, and Dismiss. Ribbon Field records the resolution as the user's and
wakes the asking agent through its inbox. After Ribbon Field accepts, the page
reads the list again. A refused request keeps the typed text and shows Ribbon
Field's reason. The answer reaches Ribbon Field by one of two paths. The page
first reads Status's `GET /api/config` on a `.ts.net` address; when
`local_forwarding` is true it uses the same forwarding path as loopback,
without asking Ribbon Field to pair this browser.

- **Another device at the tailnet address.** The page and Ribbon Field's web interface share one
  origin, so the page's script sends the resolution straight to Ribbon Field
  with the browser's own Ribbon Field pairing:
  1. `GET /api/browser/config` returns the request token when the browser is paired.
  2. `POST /api/browser/asks/<id>` with `{resolution, option?, answer?, note?}`
     resolves the ask; `POST /api/browser/asks/<id>/snooze` with `{until}` snoozes it.

  Ribbon Field checks the paired-device cookie, the token, and the origin. The
  Status service takes no part and refuses its own forwarding endpoints for
  another device. When the browser is not paired (Ribbon Field answers 401),
  create a pairing link in Ribbon Field on the Mac (Remote access), then paste
  the full link or raw token into **Pairing link or token** inside the open ask
  and press **Pair this browser**. The device name defaults to Status on iPhone,
  Status on iPad, Status mobile, or Status browser and can be edited (1–80
  characters; blank uses the default).

  Pair inside the container you use for Status: an iOS/iPadOS Home Screen PWA
  or in-app browser sheet can have cookies separate from Safari and the Ribbon
  Field PWA, and has no editable address bar. No navigation is needed. Status
  extracts `#pair=` or `pair=` locally and posts only `{token, name}` to the
  same-origin `/api/remote/pair` with same-origin credentials and no caching.
  The secret never enters a request URL or browser storage. On `{paired: true}`,
  Ribbon Field sets its origin-wide Secure, HttpOnly, SameSite=Strict
  `__Host-agent-coord-device` cookie. Status renews `/api/browser/config` and
  replaces the visible unpaired controls in place, keeping the current Triage
  item and drafts. Invalid or expired links show Ribbon Field's error beside
  the unchanged input, so a fresh link can be pasted. **Open Ribbon Field**
  remains a secondary fallback. Pairing does not grant Status loopback
  forwarding to remote devices.
- **This Mac, at loopback or its tailnet address.** No pairing is needed.
  Loopback includes `http://127.0.0.1:8766`. At the configured tailnet address,
  Status requires exactly one valid IP across every comma-separated entry in
  every `X-Forwarded-For` header line, matching one of this Mac's normalized
  `Self.TailscaleIPs`. Missing, malformed, multi-hop, and duplicate entries
  are refused, including repeated copies of the Mac's own IP. Addresses come
  from `tailscale status --json` only while `BackendState` is `Running`, with
  a cache of at most 60 seconds; failed discovery grants no forwarding access.
  A live check on 2026-12-08 found that Serve supplies a single IP and replaces
  injected forwarding headers. The exact-one-entry rule also rejects injected
  chains if a proxy appends them in a future version.
  The page posts `{id, body, snooze?}` to the Status service's `POST /api/ask-resolution`
  under the same accepted-Host, trusted `Origin`, and `X-Status-Token` rules as
  every other write. A self-IP match never bypasses those checks. The service
  forwards the resolution to Ribbon Field's loopback interface, whose address
  it reads from Ribbon Field's discovery record. Ribbon Field authorizes
  loopback requests itself, so this adds no authority beyond what any process
  on the Mac already has, and the service holds no Ribbon Field credential.
  When Ribbon Field is not running, the page says so and keeps the typed text.

Neither path is open to an interactive document: its sandbox has no origin, so
Ribbon Field and the Status service refuse its requests.

**Replying without resolving.** When no offered answer fits, **Reply** sends
the words in the ask's text line to the asking conversation as a user message
that names the ask number and title, and leaves the ask open. On this Mac,
at loopback or the verified tailnet self-IP, the Status service forwards it
(`POST /api/ask-reply {id, text}`) to Ribbon Field's loopback interface under
the exact single-IP, Host, Origin, and token checks above. On another tailnet
device the paired browser calls Ribbon Field directly. Both paths use the same
sequence for ask replies, selection questions and custom report or delivery responses.
They first post `{"attention":"now","quiet":false}` to
`/api/browser/threads/<conversation>` with `Prefer: return=minimal` to reopen
the conversation and enable reply notifications. They read the session queue,
resume a queue blocked solely by closure, and post the message and its
`requestId` to `/api/browser/sessions/<conversation>/queue`. A pause requiring
review is reported before the new message is submitted.
An answer or approval that resolves an open ask checks the ask's current
conversation in Ribbon Field first. If closed, Status applies the same thread
update and resumes a queue paused solely by closure. Ribbon Field then records
the resolution and sends its message through the conversation's inbox.
Ribbon Field delivers a queued message when the conversation is idle. The ask
then shows "Replied" until the agent resolves, replaces or withdraws it; that
mark is read from the usage log (an `ask_resolution` event with action
`replied`), which holds the ask number and a time, never the words. The
conversation is taken from Ribbon Field's listing, not from the page. A reply
to an ask from a conversation Ribbon Field cannot message (a terminal session)
fails with its reason; use **Reply in conversation**, which opens the thread.

## Measurement

The page records content-free usage events in `<inbox>/usage/<year-month>.jsonl`:
page opens, item opens, interactive document opens, responses, and ask
resolutions made on the page, each
with a time, the view, an item identifier, whether the viewport was narrow, and
whether the request came through the public address. No titles, text, notes, or
answers are recorded; an ask resolution records the ask's number and the
resolution's name only.

```sh
python3 -B <skill-directory>/scripts/status_metrics.py --days 7
```

The output reports, for the period: page opens per day; for proactive
deliveries, the median minutes from delivery to first open and to first
response, and the shares accepted, dismissed, ignored, and pending; asks
resolved on the page by resolution (compare with `agent-coord ask --metrics`,
which counts every resolution wherever it was made); the number of times an
interactive document was shown, by item kind; and opens per operation
report. A delivery with several versions is counted once, from the arrival of
its first version. `--since`, `--until`, and `--timezone` adjust the period;
`definitions` in the output states how each share is counted.

## Other machines

An agent on a different machine can transfer its JSON and HTML to this host
through an existing authorized connection, then run the registration command
here with its original workspace, agent, and provider metadata. Independent
machines do not share local directories. Do not expose the service publicly or
upload private reports to another service without a request.

## Storage contract

All records live under the inbox directory.

| Path | Contents | Written by |
| --- | --- | --- |
| `reports/<sha256>/` | `manifest.json`, `report.json`, `report.html`, optional `interactive.html`; immutable | producers, by atomic directory rename |
| `dismissed/<sha256>.json` | dismissal time of one report version | the user, through the page |
| `operation-state/<operation>.json` | the version last opened and when | the page |
| `responses/<sha256>.json` | answers to a report's response fields, with a revision | the user |
| `response-keys/<sha256>` | access key restricting a portable report to its own answers | producers |
| `deliveries/<sha256>/` | one version: `delivery.json`, optional `document.md`, `attachments/<n>`, optional `interactive.html`; immutable | producers |
| `delivery-state/<series>.json` | read time and version, current response, discussion time, history; each response names its version | the user |
| `document-state/<series or operation>.json` | what an item's interactive document saved: `{state, saved_at, revision, version}` | the page, for the document |
| `usage/<year-month>.jsonl` | usage events | the service |
| `viewer/` | service log, the recorded public address, and the bounded failure logs `ask-action-failures.jsonl` and `response-delivery-failures.jsonl` | the service |

The version-1 report manifest records title, subject, summary, generation and
receipt times, origin metadata (with the optional operation key),
`response_field_count`, and `interactive` when the version has an interactive
document. A report ID hashes its canonical document and origin, and its
interactive document when it has one. A delivery manifest also records `key`
or `series` when it is a version of a living delivery. A delivery's series is
the hash of its key, the series it joined through `--replaces`, or its own
identifier, so records written before versions existed are read unchanged.
Hidden staging directories are never listed. Earlier records remain readable.

Only registered items are served. Reports are rendered from their validated
JSON with the current design and run only the service's own script files.
A record retained as HTML alone is served sandboxed, without script or network
access. Delivery documents are rendered from Markdown with all markup escaped;
only `http`, `https`, and `agentcoord` links and links to the delivery's own
attachments are active.

Agent-built HTML is served by two routes only, `<page>/deliveries/<id>/interactive`
and `<page>/reports/<id>/interactive`, always with a `Content-Security-Policy`
`sandbox` directive, and is shown in a sandboxed frame; it is never written
into a page. `<page>/document_bridge.js` is the one file readable from the
sandbox. The frame is given one browser permission, `clipboard-write`. The
pages' own policy allows frames from this origin and the recorded
tailnet origin and is otherwise unchanged. An interactive document saves
state through the page: `POST /api/document-state` with `{kind, id, state}`
(`kind` is `delivery` or `report`, `id` the latest version) under the same
Origin and token rules as every other write, and `GET /api/document-state/<kind>/<id>`.
Requests from the sandbox itself carry an opaque origin and are refused.

## Messages about a selection and live versions

On a report or delivery page, selecting text shows **Explain** and
**Question…**. The message goes to the conversation of the agent behind the
item: for a report, the conversation of its operation's latest version; for a
delivery, its `thread`. The message carries only the item's title and version, the
section, the selection, its passage, and the request; how to respond is in SKILL.md. On this Mac the page posts `{kind, id, message}` to
`/api/item-message` and the service queues it in Ribbon Field (the same
forwarding path and verification as an ask's reply, including the Mac's own
tailnet address). On another tailnet device a paired browser queues it in
Ribbon Field directly. An unpaired browser offers the same inline pairing
form after a send attempt; pairing preserves the selected passage and written
question, and the user then presses Send or Explain. **Approve**, **Done** and
**Reply** on a report or delivery use this same connection discovery, and the
message is sent **before** the response is recorded. Where the service forwards,
the page posts the response with its `message` to `/api/delivery-response` or
`/api/operation-triage`; the service sends it and writes the response with
`notified_at` in the same write, or answers 502 and writes nothing. A paired
browser on another device queues the message first and then posts the response
with `sent_request`, the identifier of that Ribbon Field request; the service
writes the response and its receipt in one write. When the message
cannot be sent, nothing is recorded: the item stays open with his choice and
note, and the error is shown as an alert.

The service enforces this, whatever code the page runs. An `accept` or `hold`
for an item that has a conversation, posted with neither `message` nor
`sent_request`, is answered 409 (“This page is out of date…”) and nothing is
written. `absorb`, `dismiss` and `snooze` notify no one and need neither. An
item without a conversation is recorded for the agent's next check. Every
refusal and failed send is appended to
`<inbox>/viewer/response-delivery-failures.jsonl` (two segments of at most
256 KB): time, route, item, conversation, action, status, and the cause
`outdated_page`, `delivery_failed` or `not_forwarding`. His words and Ribbon
Field's reply are never written there. `GET /api/config` reports
`ribbon_field_reachable`; when the service forwards and Ribbon Field does not
answer, Approve, Done and Reply are disabled up front with a note saying why,
while Not now and Close, which notify no one, still work. **Send to agent**
remains on an item's page for a response recorded unsent. In the list, an
approval or reply recorded since 2026-12-11 on the latest version, with a
conversation and no receipt, carries `response_unsent`: its row reads
“Approved · not sent” and offers **Send to agent**. To list them without the
page:

```sh
python3 -B <skill-directory>/scripts/audit_response_delivery.py --format markdown
```

The audit reads only. It counts recorded approvals and replies by the rule in
force when each was recorded, names the ones without a receipt, says whether
the page recorded each, and counts the turns the agent's conversation has
started since. It exits 1 when any response is stranded. The service
resolves the conversation from the item; the page cannot choose another.
Usage events record `item_message` with the action `explain` or `question`.

An open report polls `GET /api/operations/<operation>/latest` every 5 seconds
while visible and switches to a newer version at the same scroll position. If
he is writing, it shows "A newer version arrived" with **Show it** instead.
