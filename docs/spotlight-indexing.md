# Spotlight indexing on Walle

Continuous multi-agent harnesses (Ribbon Field, Claude Code, Codex, Gemini, Kimi, Canvas Browser) append to
JSONL session transcripts, SQLite write-ahead logs, build trees, and package caches thousands of times per
hour. Unless excluded from macOS Spotlight (`mds`, `mds_stores`, `mdworker_shared`), every write under
`/Users/walle` wakes Spotlight importers to re-parse and full-text index ephemeral machine state.

## Why `Metadata.framework` is used instead of `.metadata_never_index`

On current macOS releases (verified empirically on macOS 26.0.1), placing `.metadata_never_index` inside an
ordinary subdirectory does not stop `mds` from indexing that directory (`mdworker` honors that sentinel only at
volume mount roots). `scripts/configure_spotlight_exclusions.py` calls `Metadata.framework`'s native
`_MDCopyExclusionList` and `_MDSetExclusion` functions — the same API behind **System Settings → Spotlight →
Search Privacy** — which updates Spotlight's volume exclusion list immediately without root privileges or GUI
interaction and removes existing entries from the index.

## Commands

```sh
PYTHON=/Users/walle/.pyenv/versions/3.12.7/bin/python3
cd /opt/projects/workstation

$PYTHON scripts/configure_spotlight_exclusions.py --dry-run   # preview missing exclusions
$PYTHON scripts/configure_spotlight_exclusions.py --apply     # register exclusions and verify
$PYTHON scripts/configure_spotlight_exclusions.py --verify    # exit 0 if all targets are excluded
```

## Scope and protected paths

Excluded when present:

- `/opt/projects` and `/opt/homebrew`
- Agent harnesses, session transcripts, and service state (`~/.local`, `~/.claude`, `~/.codex`, `~/.gemini`,
  `~/.kimi`, `~/.kimi-code`, `~/.canvas-browser`, `~/.cursor`, `~/.vscode`, `~/.agents`, `~/.beads`,
  `~/.ramble-*`, `~/zellij-recovery-*`)
- Language toolchains, virtual environments, build outputs, and caches (`~/.cache`, `~/.cargo`, `~/.rustup`,
  `~/.pyenv`, `~/.npm`, `~/.npm-global`, `~/miniforge3`, `~/go`, `~/node_modules`, `~/datasets`, `~/.docker`,
  `~/.colima`, `~/Library/Caches`, `~/Library/Developer`, `~/Library/Logs`)

Never excluded (enforced by `validate_candidate_path`):

- `/Applications`, `/System/Applications`, and `~/Applications` (Alfred 5 and Spotlight application launching)
- `~/Desktop`, `~/Documents`, `~/Downloads`, `~/Pictures`, `~/Movies`, `~/Music`, `~/Public`, `~/writing`,
  `~/inbox`, `~/plex_media`
- `~/Library` as a whole, `~/Library/Application Support`, `~/Library/Metadata`, and
  `~/Library/PreferencePanes`
