---
name: stoic
description: Use Stoic's public API when the user asks to use Stoic, invokes /stoic or $stoic, or requests their personal Stoic data. Repository development alone does not activate this skill.
---

# Stoic

For “stop using Stoic”, `/stoic off` or `$stoic off`, confirm and stop before
making any request. Local hooks handle conversation sync. Never upload turns
manually. Report a missing-token warning.

Run the installed reader before the first substantive response.

```sh
python3 ~/.agents/skills/stoic/scripts/read_context.py start "<task or question>"
```

Use the live account instructions and personal context it returns.
Run it again after a conversation compaction, on resumption or after a relevant change. If retrieval fails,
identify the missing context and continue work that can proceed independently.
The output lists topics with additional instructions. Read each applicable topic before doing that work,
using the same command with `topic NAME [NAME ...]` in place of `start`.
For example, a sleep retrospective uses `topic evidence sources health`.
`start "<task or question>"` includes KES evidence with source provenance.
`search "<question>"` searches KES directly; both accept `--from YYYY-MM-DD`,
`--to YYYY-MM-DD` and `--detail {summary,full_narrative}`. Bare `start` reads baseline context.
`get|post|put|patch|delete /api/PATH` makes an authenticated request; use `--json 'BODY'`
or `--data-stdin` for JSON. Mutating HTTP methods verify `actor: agent` once per invocation;
HTTP errors include the status and response body. Do not retry an uncertain mutation blindly.
`api` lists the live guide headings; `api 'Toggl timers'` reads a matching section.
The public API is at https://tryblume.ai.

Before writing outside this CLI, verify `GET /api/auth/web/me` returns `actor: agent`. Use the
agent Bearer token from `STOIC_API_TOKEN`, then `STOIC_API_TOKEN_FILE`, then
`~/.config/stoic/codex-token` (0600). Keep it out of prompts, URLs and logs.
For opt-in, fork behavior, sync status or credential renewal, see [local operations](references/local-operations.md).

Read planning records explicitly when the task needs them.

```sh
python3 ~/.agents/skills/stoic/scripts/planning.py goals
python3 ~/.agents/skills/stoic/scripts/planning.py commitments
```

The first lists accepted goals, including paused and finished ones. The second lists all active commitments, including overdue windows awaiting a result. Programs are agents' approaches. Infer which goals they serve. Only the user accepts goals and commitments and sets priorities.

Read `read_context.py api 'Goals and commitments'` for the fields. Submit a proposal using `read_context.py post /api/goals --data-stdin` or `read_context.py post /api/commitments --data-stdin`. Preserve the exact words and reference. Include evidence for an inference. A proposal stays pending until the user accepts it in Review. Never accept, rank, discard or release for the user. A commitment grants no additional authority. Help within your standing authority and the user's instructions. Record a period or close as kept or missed only with evidence and the current revision.

Stoic tasks are the shared agenda. `agreement.responsibility` says who is responsible;
`assignee_role` names the holding agent role. Use the task CLI instead of raw requests:

```sh
tasks="$HOME/.agents/skills/stoic/scripts/tasks.py"
python3 "$tasks" park "Renew passport" --who agent --role Adjutant --remind 21:30 --source URL
python3 "$tasks" inbox                    # agent agenda; --role R, --unassigned, --all-open, --format json
python3 "$tasks" inbox --user [--limit N] # the user's own dated tasks: Today to-dos and dated obligations
python3 "$tasks" touch TASK_ID --hold "Not urgent until Friday"
python3 "$tasks" touch TASK_ID --punt "User deferred to tomorrow" --remind 2026-12-10T09:00
```

`inbox --user` lists tasks the user holds (no agent role) that have a `due_date` or a Today
`metadata.personal_date`, soonest first, capped at `--limit` (default 25) with a truncation line.
It omits undated Someday items and all agent-held or role-assigned work.

`park` adds a mention to an open task with the same title (typos and word order aside) instead
of duplicating it; a distinct name, number or date creates a new task, and near-duplicates are
listed under `similar` in the receipt (`--force-new` skips matching).
When the user asks to save, pin or park an item, use `--who user --requested --source LINK_TO_THE_REQUEST`:
this records the item as confirmed. Omit `--requested` for anything you inferred.
For "park it" with no date, park without `--remind`. Review `inbox` periodically, surface only
what needs the user now, and record every decision with `touch`: `--hold` (not surfaced;
counted), `--punt`, `--acted`, `--dismiss`, `--mention`, `--done`, `--wont-do`, `--role R|none`.
`--remind` takes ISO, HH:MM, or a lead (`0min` … `1week`) before the due time. A time at or after
the due time moves it (a punt); a time before it must be an exact lead, or pass `--due` too.
A reminder on an agent-held task targets the role: Stoic wakes the role holder through
Ribbon Field instead of notifying the user. Output is one JSON receipt per call.

Use the file transfer CLI to store personal files, exchange inbox attachments,
and download an exact version. It streams large files and verifies SHA-256.

```sh
files="$HOME/.agents/skills/stoic/scripts/files.py"
python3 "$files" put report.pdf --path reports/report.pdf
python3 "$files" ls reports
python3 "$files" send --mailbox q --attach path:reports/report.pdf "Please review the report."
python3 "$files" get FILE_ID --message-id MESSAGE_ID -o report.pdf
python3 "$files" rm FILE_ID
```

`put` defaults to the local filename. Use `--replace` to publish a new version.
`get` and `rm` accept a file ID or stored path. `get` defaults to the final path
component and refuses an existing destination. Passing `-o` authorizes replacing
that destination after verification. Pass the inbox message ID when downloading
an attachment so the recipient installation receives credit for the transfer.
`rm` moves a file to the 30-day trash. `ls` prints one JSON object per page.

Repeat `--attach` for up to ten files. A local filename uploads under its
basename and reuses matching stored bytes. Use `path:folder/name` or `id:FILE_ID`
to select a stored version explicitly. The result includes the message ID.

Rerun an interrupted command with the same arguments from the same directory.
The CLI retains pending request IDs and accepted parts in a private local
SQLite journal under `$XDG_STATE_HOME/stoic/file-transfers` (default
`~/.local/state/stoic/file-transfers`). Each installation receives an opaque UUID.
For automated sends or uploads, generate one UUIDv4 per intended operation
before invoking the CLI and pass it with `--request-id` on every retry. This
also makes replay safe after a successful command has exited. Keep this
journal on its own machine. Presigned URLs and credentials stay out of it.
