# Credential output filter

`scripts/filter_credential_output.py` replaces known credential values in tool
output before the model reads them. It is a `PostToolUse` hook for Claude Code
and Codex. It is **not installed** until the entries below are added.

It loads values from `/opt/projects/secrets` and a short list of local token
files on each call, keeps them in memory, and compares them exactly. It also
withholds any fragment of 20 or more characters, because a truncated print is
the common accident. It uses no patterns, so commit hashes and identifiers are
unaffected. The agent sees `[credential withheld: <name>]` in place of the value.

Each finding is appended to `~/.local/state/credential-output-filter/events.jsonl`
with the time, session, tool and credential name, never the value. Any error
leaves the output unchanged and is recorded there by type.

## Measured on December 24, 2026

- Added time per tool call: 27 ms median, 30 ms 95th percentile (1,000 characters
  of output); 74 ms for 1,000,000 characters. Starting Python is 16 ms of that.
- Replay of 40,823 past tool outputs: 5 withheld, all real credentials.

## Limits

- Claude Code cannot replace the output of a command that exits with an error.
  The filter records such a case as `exposed`.
- Claude Code writes very large outputs to a local file before the hook runs, so
  that file keeps the original. Reading it back is filtered.
- Codex replaces the output with the hook's message, which contains the filtered
  output, including for failed commands. Its local session file still keeps the original.
- Values that are not in the listed files, encoded values, and fragments shorter
  than 20 characters pass through.
- Muse, Kimi and Antigravity are not covered.

## Installation

Claude Code, in `~/.claude/settings.json` under `hooks`:

```json
"PostToolUse": [{"matcher": "Bash|Read|Grep|mcp__.*", "hooks": [{"type": "command", "timeout": 5,
  "command": "/opt/homebrew/bin/python3 -I -S /opt/projects/workstation/scripts/filter_credential_output.py claude"}]}],
"PostToolUseFailure": [{"matcher": "Bash", "hooks": [{"type": "command", "timeout": 5,
  "command": "/opt/homebrew/bin/python3 -I -S /opt/projects/workstation/scripts/filter_credential_output.py claude"}]}]
```

Codex, in `~/.codex/hooks.json` under `hooks`, then approve the hook with `/hooks`:

```json
"PostToolUse": [{"matcher": ".*", "hooks": [{"type": "command", "timeout": 5,
  "command": "/opt/homebrew/bin/python3 -I -S /opt/projects/workstation/scripts/filter_credential_output.py codex"}]}]
```

`filter_credential_output.py names` lists the protected names. Remove the entries
to turn the filter off.
