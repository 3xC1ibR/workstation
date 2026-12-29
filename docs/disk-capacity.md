# Disk capacity on Walle

The Mac's 460 GiB disk filled to 21.7 GiB free on 2026-12-09 because nothing measured growth or applied
retention. The `com.rquinonez.disk-capacity` LaunchAgent now runs
`scripts/maintain_disk_capacity.py --apply` every day at 04:10 local time. A run missed during sleep happens
after wake. Each run does four things in order:

1. Applies the retention rules below.
2. Reports Docker's disk use, and prunes it when the daemon is already running.
3. Once a week, archives Claude Code and Codex session logs older than 14 days to S3.
4. Measures the disk and writes the record that Rook's watchdog reads.

The user approved these guardrails in ask #153 (Bucket D2, D3 and D4 of
`/opt/projects/out/disk-capacity-reclamation-2026-12-09/HANDOFF.md`).

## Commands

```sh
PYTHON=/Users/walle/.pyenv/versions/3.12.7/bin/python3     # never the system Python
cd /opt/projects/workstation

$PYTHON scripts/maintain_disk_capacity.py --dry-run          # preview; removes and writes nothing
$PYTHON scripts/maintain_disk_capacity.py --apply            # what the LaunchAgent runs
$PYTHON scripts/maintain_disk_capacity.py --apply --archive-logs   # archive logs now, not at the weekly interval
$PYTHON scripts/install_launch_agent.py com.rquinonez.disk-capacity          # install or reload
$PYTHON scripts/apfs_private_size.py ~/.cache/uv /opt/projects/rig           # measure any tree by hand
```

A preview prints the record it would write, including every path each rule would remove. It does not walk
the consumers, so it finishes in under a minute.

## Files

Everything is under `~/.local/state/disk-capacity/`, which the nightly agent data backup does not need to
include: the record is regenerated daily and the archive receipts are also stored in S3.

| Path | Contents |
| --- | --- |
| `latest.json` | The newest record, replaced in one step |
| `history/<YYYY-MM-DD>.json` | One record per day, kept 400 days |
| `receipts/<YYYY-MM-DD>.jsonl` | One line per removed path or rotated log, written as it happens |
| `archives/<YYYY-MM>/` | `ARCHIVE.md`, `ARCHIVE.json`, `FILE_INDEX.txt` and `RECEIPT.json` of each log archive |
| `staging/<YYYY-MM>/` | The bundle being archived; empty between runs |
| `state.json` | When Docker was last pruned and logs were last archived |
| `logs/` | LaunchAgent output and the archive tool's output |

## The record

| Field | Meaning |
| --- | --- |
| `measured_at` | ISO 8601 time with offset |
| `container.total_bytes`, `container.free_bytes` | The APFS container, from `diskutil info /`; `df` trails it for minutes after a deletion |
| `consumers[]` | `path`, `allocated_bytes` (what `du` reports), `private_bytes` (unshared: what deleting it frees), `partial` |
| `unattributed_bytes` | Used space no consumer accounts for: privacy-protected data, the system, loose files |
| `volumes` | Bytes in use per APFS volume role: `Data`, `VM` (swap), `System`, `Preboot`, `Recovery` |
| `shared_bytes` | Blocks shared by APFS clones among the measured files, counted once |
| `unmeasured_data_bytes` | The Data volume minus every measured file: Photos, device backups, Messages, Mail, Spotlight and other files macOS protects from this job |
| `daily_growth_bytes` | Mean daily accumulation over the last 14 days of records |
| `days_until_full`, `days_until_build_floor` | Free space, and free space above the 30 GiB build floor, divided by that rate; `null` when not growing |
| `top_growers[]` | Up to ten consumers by growth in unshared bytes per day since `top_growers_since` |
| `docker_raw_bytes`, `docker` | Allocated size of Docker's disk file, the 15 GiB limit, daemon state, image and build-cache use, prune result |
| `retention.rules[]` | Per rule: examined, retained, removed, bytes freed, reasons for each skip, removed paths |
| `log_archival` | `status`, last and next archive time, the archive's S3 object and version |
| `errors`, `warnings` | A failed step makes the run exit 1; an entry that could not be removed is a warning |

Rook's watchdog (`/opt/projects/.agent-os/agents/rook/ops_watchdog_check.py`) reads `measured_at`,
`days_until_full`, `top_growers[].path` and `docker_raw_bytes`. It warns when the record is older than 72
hours, when the disk is projected full within 14 days, and when Docker's disk file exceeds 15 GiB. Keep those
four names and units when changing the record; `tests/test_maintain_disk_capacity.py` runs the installed
watchdog against a record.

**Measure unshared size, not `du`.** uv environments and worktree copies are APFS clones, so `du` counts the
same blocks several times. `private_bytes` comes from `getattrlist(ATTR_CMNEXT_PRIVATESIZE)`.

**Growth the job cannot see is still reported.** Between 2026-12-10 and 2026-12-24 more of the disk's growth
was in protected files than in all measured directories together, and no record said so. The difference between
two records' `unmeasured_data_bytes` now competes in `top_growers` under the path "Data volume outside the
directories this job may read". The job cannot name the file responsible; System Settings, General, Storage can.

**The growth rate leaves out reclamation.** An interval between two records in which used space fell is a
cleanup, an archival or an uninstall, and is excluded; the rate is the growth over the remaining intervals
divided by their length. One cleanup inside the window therefore never hides how fast data accumulates.
`growth.net_daily_change_bytes` is the plain trend for comparison.

**Consumers are discovered, not listed.** Every directory directly inside the home directory, `~/.local`,
`~/.local/state`, `~/.local/share`, `~/.cache`, `~/Library/Caches`, `~/Library/Application Support`,
`/opt/projects` and `/opt/projects/apps` is one consumer, with `/opt/homebrew`, `/usr/local`, `/Applications`
and the temporary directories. A new application appears without configuration.

## Retention rules

An entry's age is the time since anything inside it was last modified or had its status changed, so a
directory with one recent file is kept whole. Browser signing clones count from their creation instead: they
hold hard links to the installed browser, so each launch changes the status of files in every older clone.

| Rule | Directory | Removed when |
| --- | --- | --- |
| `shared_temporary` | `/private/tmp` | Nothing inside changed for 3 days |
| `user_temporary` | `$TMPDIR` | Nothing inside changed for 2 days |
| `projects_temporary` | `/opt/projects/tmp` | Nothing inside changed for 14 days |
| `agent_coord_build` | `/opt/projects/agent-coord/build` | Nothing inside changed for 30 days, and Git does not track it |
| `canvas_browser_verification` | `~/.canvas-browser/verification` | Nothing inside changed for 7 days |
| `superseded_tool_binaries` | `~/.local/bin` | A replaced `agy` binary or an unfinished Muse download is 2 days old |
| `superseded_claude_code` | `~/.local/share/claude/versions` | Older than 7 days and not the version `~/.local/bin/claude` leads to |
| `browser_installer_cache` | `~/Library/Application Support/Google/GoogleUpdater/crx_cache` | A cached installer is 2 days old |
| `browser_signing_clones` | `/private/var/folders/.../X/*.code_sign_clone` | A browser's launch-time copy of itself was created 1 day ago and no browser runs from it |
| `canvas_browser_release_backups` | `~/.canvas-browser/releases/records/*/backup` | Older than the 2 newest |
| `homebrew_log_rotation` | `/opt/homebrew/var/log/*.log` | Over 50 MiB: copied to `NAME.1.gz` and emptied in place; 2 archives kept |

An entry is kept, and the reason counted in the record, when any of these holds:

- another user owns it;
- a process of the user holds a file inside it open (one `lsof` listing; without that listing no temporary
  entry is removed at all);
- it is, or contains, a socket, a pipe or a device;
- its name belongs to a live owner: `com.apple.*`, Tailscale, tmux, zellij, agent-coord, `claude-*`, `ssh-*`,
  and lock and process identifier files;
- it occupies no space, because removing it frees nothing and a running service may expect it;
- in a build directory, it is tracked by Git or is itself a repository;
- it is the installed version of a tool. When that version cannot be determined, the rule removes nothing.

Once a week the job also runs `uv cache prune`, which drops entries no project refers to. `package_cache.prune`
reports `cache_in_use` when a running uv process held the cache for 5 minutes; the next daily run tries again.

### Terraform providers

`~/.terraformrc` sets `plugin_cache_dir`, so every Terraform root links to one copy of each provider version in
`~/.terraform.d/plugin-cache`. The AWS provider is 0.75 GB; before 2026-12-24 each root held its own copy.

Log rotation copies and truncates so the service keeps its open file. Lines written between the copy and the
truncation are lost.

### Never touched

- `~/Library/Group Containers` is never opened, listed or measured: reading it shows the user a macOS privacy
  prompt. The same holds for Desktop, Documents, Downloads, Pictures, Movies, Music, the Trash, and every
  `~/Library` directory other than Caches, Application Support, Developer and Logs.
- `~/Library/Caches/ms-playwright`: each build is pinned by a project's `browsers.json`.
- `/opt/projects/holdco`: live workers read and write campaign data there.
- `/System/Volumes/Data/macOS Install Data`: protected by System Integrity Protection.

No rule's directory contains one of these, and a removal is refused if its path is, contains, or lies inside
one.

## Docker

Docker's disk file only grows; it shrinks after a purge from Docker Desktop's Troubleshoot settings. Export
needed volumes first. The job reads the allocated size of
`~/Library/Containers/com.docker.docker/Data/vms/0/data/Docker.raw` in a child process limited to 5 seconds,
and reports whether it exceeds 15 GiB.

The job asks the daemon only whether it is alive and never starts Docker Desktop. When the daemon is already
running and seven days have passed since the last prune, it runs `docker builder prune -f --filter until=168h`
and `docker image prune -f`. Those remove build cache older than a week and untagged images; containers,
tagged images and volumes are not affected.

## Session log archival

Cockpit keeps daily usage totals in `~/.local/state/cockpit/daily-usage.sqlite3`, so raw session logs older
than 14 days are no longer needed for its dashboard. When 7 days have passed since the last archive (or with
`--archive-logs`), the job:

1. Selects whole sessions in which no file was modified for 14 days: under `~/.claude/projects`, a session's
   `<id>.jsonl` with its `<id>/` directory of subagent logs and tool results; under `~/.codex/sessions` and
   `~/.codex/archived_sessions`, each rollout file. Project `memory/` directories and every other file are never selected. A session that belongs
   to a conversation not yet archived in Ribbon Field is kept so the conversation can still be resumed.
2. Clones the files into `staging/<YYYY-MM>/claude/projects/...`, `.../codex/sessions/...` and
   `.../codex/archived_sessions/...`.
3. Runs `scripts/archive_directory.py archive --remove-local` on that bundle, as described in
   [project-archives.md](project-archives.md): upload, download of the exact recorded S3 version, and a
   SHA-256 comparison of every member.
4. Removes each source file only if its bytes still hash to the verified member's SHA-256. A session resumed
   during the upload is kept.
5. Stores the archive records and `RECEIPT.json` in `archives/<YYYY-MM>/`.

Nothing is removed when any step fails. `log_archival.status` reports the outcome:

| Status | Meaning |
| --- | --- |
| `archived` | Uploaded, verified and removed locally |
| `not_due` | Fewer than 7 days since the last archive |
| `no_candidates` | No session is old enough |
| `aws_credentials_unavailable` | The AWS CLI is signed out or in another account; nothing was removed and the next daily run tries again. Sign in with `aws login`. `blocked_since` gives the first day |
| `open_conversations_unavailable` | Ribbon Field's database could not be read, so open conversations cannot be told from closed ones; nothing was removed and the next daily run tries again |
| `usage_ledger_unavailable` | Cockpit's ledger is missing, so the logs are still the only usage history |
| `failed` | The archive tool did not produce a verified archive; see `logs/archive-<label>.log` |

A run that stops after verification finishes its removals on the next run; one that stops earlier is
discarded, because its sources are still in place.

### Restore

`RECEIPT.json` in each archive directory holds the command. It restores the bundle into a new directory with
the original layout; copy the sessions you need back under `~/.claude/projects`, `~/.codex/sessions` or
`~/.codex/archived_sessions`.

```sh
$PYTHON scripts/archive_directory.py restore ~/.local/state/disk-capacity/archives/2026-12 \
  --destination ~/.local/state/disk-capacity/archives/2026-12-restored
```

The nightly agent data backup (see [agent-data-backups.md](agent-data-backups.md)) holds a second copy of
every session log from before its archival.

## Validation

```sh
cd /opt/projects/workstation
$PYTHON -m unittest discover -s tests -p 'test_apfs_private_size.py' -v
$PYTHON -m unittest discover -s tests -p 'test_maintain_disk_capacity.py' -v
$PYTHON -m unittest discover -s tests -p 'test_install_launch_agent.py' -v
```

The archival tests run the real `archive_directory.py` against a local stand-in for the AWS CLI, including a
corrupted download, credentials that expire before and during the upload, and a source changed after staging.
