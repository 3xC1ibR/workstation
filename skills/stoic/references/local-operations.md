# Local operations

## Credential renewal

On Walle, `/opt/projects/workstation/scripts/renew_stoic_token.py` exchanges a valid legacy
credential through `POST /api/auth/web/agent-token`, verifies the agent identity and replaces
the credential file atomically. An expired credential requires sign-in.

## Conversation sync (installed Codex and Claude Code hooks)

**Requirement and scope:** Conversation sync is opt-in and per session, intended for explicit
human consent from the opt-in prompt forward, covering only the installed Codex and Claude Code
hooks. Earlier turns are never uploaded retroactively, reading Stoic context (`read_context.py`)
never opts a session in, and local hooks handle sync—never upload turns manually. Once enabled,
the marker persists across `SessionEnd` under the same session ID until an off directive removes
it and discards unsent turns waiting locally; a forked session gets a new session ID and needs a
fresh opt-in. If invocation did not enable sync, explain how to opt in when relevant.

**Recognized directives:** Both `UserPromptSubmit` hooks match case-insensitive text in two forms:
- **Legacy prefix** (prompt start, followed by any text): `/stoic`, `$stoic` (`on` or
  `<command-name>` wrapper allowed; boundary excludes `/stoic-lite`, `$stoical` and
  `/stoic-article-print`), `use Stoic`, or `please use Stoic`; off with `/stoic off`, `$stoic off`,
  or `stop using Stoic` (e.g., `/stoic summarize today`, `Use Stoic for my week`).
- **Standalone line** (any non-excluded line, including the last line): `/stoic`, `$stoic`,
  `/stoic on`, `$stoic on`, `/stoic off`, or `$stoic off` alone or beside sibling `/...`/`$...`
  skill tokens (`namespace:name` allowed), or standalone `use Stoic`, `please use Stoic`, or
  `stop using Stoic` (optional `.`/`!`). Examples: last line `Plan my week\n$stoic`; multi-skill
  line `Draft reply\n$stoic  $other-skill:topic`. Non-initial lines with prose or extra
  punctuation do not match; scanning skips fenced code, indented code (tab or 4+ spaces), `>`
  quotes and `<tag>...</tag>` blocks. If both on and off appear, off wins. Without a valid token
  (`STOIC_API_TOKEN`, `STOIC_API_TOKEN_FILE`, or mode-0600 `~/.config/stoic/codex-token`), sync
  stays off and reports `STOIC_API_TOKEN` is missing.

**Installed limits:** Detection is syntactic text matching, not a technical guarantee of human
consent. Text can misidentify pasted, agent-written, or mixed inputs, including embedded line
breaks (prefix checks cross `\s+` line breaks without block exclusions; unquoted pasted lines can
match). Recognized automated labels (`[Automatic Agent Coord ... not a human message]`,
`<task-notification>`, `Stoic execution context (immutable occurrence):`, continuation prefixes,
and known Agent Coord wake prompts) suppress changes to consent, but automated prompts in
already-enabled sessions can still queue.

**Status, visibility and attachments:** Codex shows hook confirmations to the agent; Claude Code
shows them only to the user. Check the local marker (under `$STOIC_SYNC_STATE_DIR` if set):
- Codex: `~/.local/state/stoic-codex-sync/sessions/<sha256-of-session-ID>.json`
- Claude Code: `~/.local/state/stoic-claude-code-sync/sessions/<sha256-of-session-ID>.json`

A local marker shows enabled state only and proves neither human intent nor delivery (completed
turns queue locally and flush on `Stop` and `SessionEnd` with a matching token). The Claude Code
hook also uploads attached prompt images. The reader's `api 'conversation sync'` command gives
hook installation and source paths.
