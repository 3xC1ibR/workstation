# Local operations

## Credential renewal and errors

On Walle, `/opt/projects/workstation/scripts/renew_stoic_token.py` exchanges a valid legacy
credential through `POST /api/auth/web/agent-token` (or refreshes a valid agent token through
`POST /api/auth/web/refresh`), verifies `actor: agent` via `GET /api/auth/web/me`, and replaces the
token file atomically with mode `0600`. An expired or server-rejected credential cannot be
refreshed and requires signing in again.

Distinguish missing local credentials from server-rejected credentials:
- **Missing or unreadable local credential:** `STOIC_API_TOKEN` is unset/empty and neither
  `STOIC_API_TOKEN_FILE` nor `~/.config/stoic/codex-token` is a readable file (standalone hooks
  also require mode `0600`—no group or other bits—and `read_context.py` rejects empty or
  invalid-character values). On opt-in, standalone hooks leave sync off and report
  `STOIC_API_TOKEN is missing`; `read_context.py` fails locally before making any network request.
- **Rejected credential:** A locally readable token is present, but Stoic rejects it (`HTTP 401`
  expired/invalid or `HTTP 403` insufficient permissions). Because standalone hooks decode only the
  JWT `sub` claim locally on `UserPromptSubmit`, an expired or revoked token can still create a
  local session marker while delivery later fails on `Stop` or `SessionEnd` (`Stoic sync deferred:
  ...`), leaving turns queued locally. `read_context.py` reports the HTTP status (`401` or `403`).

## Conversation sync

### Explicit invocation at startup

Conversation sync is opt-in and per session, from the user's explicit invocation forward:
- Earlier turns are never uploaded retroactively.
- Reading Stoic context (`read_context.py`) alone never enables sync.
- Never upload conversation turns manually; local hooks (or a host's own sync bridge, where
  configured) handle sync.
- Standing agent roles and appointments do not auto-enroll a session.
- A forked session gets a new session ID (does not inherit opt-in) and requires a fresh explicit
  invocation. If invocation did not enable sync, explain how to opt in when relevant.

In standalone Codex and Claude Code sessions, both `UserPromptSubmit` hooks match case-insensitive
opt-in directives in two forms:
- **Prompt prefix** (prompt start, followed by any text): `/stoic`, `$stoic` (optional
  `<command-name>` wrapper; boundary excludes `/stoic-lite`, `$stoical`, and
  `/stoic-article-print`), `use Stoic`, or `please use Stoic`.
- **Standalone typed line** (any non-excluded line, including the last line): `/stoic`, `$stoic`,
  `/stoic on`, or `$stoic on` alone or beside sibling `/...`/`$...` skill tokens (`namespace:name`
  allowed), or standalone `use Stoic` or `please use Stoic` (optional `.`/`!`).

Scanning for typed lines skips fenced code (`` ``` ``, `~~~`, `"""`, `'''`), indented code (tab or
4+ spaces), `>` quotes, `<tag>...</tag>` blocks, and (for opt-in) multi-line double-quoted
passages (`"..."` / `“...”`). Opt-in is also rejected for prompts containing an ask reference
(`Re ask #<N>`), line separators other than LF/CRLF (`\v`, `\f`, `\x1c`–`\x1e`, `\x85`, `\u2028`,
`\u2029`, or bare `\r`), or recognized machine/automated prompts. If both on and off directives
appear in the same prompt, **off wins**.

### Disabling sync

Case-insensitive off directives—`/stoic off`, `$stoic off` (optional `<command-name>` wrapper), or
`stop using Stoic` (prompt prefix or standalone non-excluded line, optional `.`/`!` on a
standalone line)—disable sync immediately. If both on and off appear, off wins.

In the standalone hooks, an off directive removes the session marker first (stopping delivery
before the next request, since consent is rechecked before every turn and image upload) and
discards unsent turns waiting locally for that session, including any left in the legacy queue
layout. In managed-host sessions, an off directive still clears any standalone hook marker and local queue
(silently, with no `systemMessage`). Per [SKILL.md](../SKILL.md), confirm and stop before making
any Stoic API request.

### Standalone hooks vs. host-managed sessions

The installed standalone hooks (`~/.codex/hooks/stoic_codex_hook.py` and
`~/.claude/hooks/stoic_claude_code_hook.py`) apply **only** to direct interactive Codex and Claude
Code sessions:
- **Standalone scope:** Direct Codex `cli` and `vscode` sessions, and direct non-SDK Claude Code
  sessions. Once enabled, the marker persists across `SessionEnd` under the same session ID until
  an off directive removes it.
- **Host-managed sessions excluded from standalone hooks:** Neither hook opts in, saves, or
  delivers when software hosts the session—any process with `AGENT_COORD_DB`,
  `AGENT_COORD_SESSION_ID`, or `AGENT_COORD_CLIENT` set; subagent events (`agent_id` or
  `agent_type`); Codex sessions started by `agent_coord*`, `exec`, `mcp`, or a parent agent; or
  Claude Code SDK entrypoints (`CLAUDE_CODE_ENTRYPOINT=sdk*`) and transcript entries marked with
  software/SDK origins (`task_notification`, `task-notification`, `scheduled`, `system`, `sdk`) or
  `isCompactSummary`.
- **Unproven turns are held, not sent:** A turn is delivered only when its transcript shows a person
  typed it: a Claude Code prompt entry with a direct client (`cli`, `claude-vscode`,
  `claude-desktop`), or a Codex session whose first record names a client and the source `cli` or
  `vscode`. A missing, unreadable or ambiguous transcript leaves the turn in the local queue,
  prints `Stoic sync held ...` to stderr, and is checked again at the next `Stop` or `SessionEnd`.
- **Host-managed sync boundaries:** In host-managed sessions (such as Ribbon Field across clients
  or terminal delegates), any conversation sync belongs to the host's own bridge if configured—not
  the standalone hooks. Do not assume every provider is live or that all hosts and sources are
  verified.
- **Automatic prompts and syntactic limits:** Even in an already-enabled standalone session,
  recognized automated prompts (`[Automatic Agent Coord ...]` / `not a human message]`,
  `<task-notification>`, `<subagent_notification>`, `<turn_aborted>`,
  `Stoic execution context (immutable occurrence):`, continuation prefixes, and known Agent Coord
  wake prompts) are never saved or delivered. Detection remains syntactic text matching, not
  cryptographic proof of human authorship: unquoted pasted text without excluded markers can still
  match a prefix or standalone line, and Codex transcripts record no per-prompt author field.
- **Interrupted turns, queue isolation, and images:** Neither client runs a `Stop` hook for an
  interrupted turn; the next prompt or `SessionEnd` closes unreplied turns using any partial
  assistant reply in the transcript or `[The turn was interrupted before a reply was recorded.]`.
  Each standalone session flushes only its own completed turns under a per-session lock, and files
  left in the older `<state-root>/<account-key>/*.json` layout are never delivered. The Claude
  Code hook also uploads attached prompt images (including image-only prompts).

### Checking results

- **Visibility:** Standalone Codex hooks show `systemMessage` confirmations to the agent;
  standalone Claude Code hooks show them only to the user; managed-host sessions receive no
  `systemMessage` from the standalone hooks.
- **Do not infer completed delivery from a marker:** Local markers (under `$STOIC_SYNC_STATE_DIR`
  if set) record only that a standalone hook enabled that session ID for an account key:
  - Codex: `~/.local/state/stoic-codex-sync/sessions/<sha256-of-session-ID>.json`
  - Claude Code: `~/.local/state/stoic-claude-code-sync/sessions/<sha256-of-session-ID>.json`

  A marker proves neither human intent nor completed delivery (nor server-side storage or
  downstream processing), and host-managed sync does not use standalone hook markers.
- **Verifying delivery:** In standalone sessions, completed turns queue under
  `<state-root>/<account-key>/turns/<sha256>.json` and flush on `Stop` and `SessionEnd` when a
  matching local token is present (errors print `Stoic sync deferred: ...` to stderr and leave
  turns queued). Confirm actual persistence by checking Stoic directly (for example via
  `read_context.py` API readback or Stoic's Conversation Sessions view), not from a local marker
  alone. The reader's `api 'conversation sync'` command gives upstream hook installation and source
  paths.
