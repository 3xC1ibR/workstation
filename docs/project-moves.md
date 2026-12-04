# Moving or removing a project on Walle

Agent and service state is keyed by absolute path, so a move needs more than `mv`.

Before the move, find everything that names the path:

- LaunchAgents in `~/Library/LaunchAgents/` (often symlinks into the repository)
  and plist templates inside the repository
- `~/.agents/skills/` links, git hooks, app bundles (`Info.plist` values) and `~/.config`
- Claude plugin marketplaces in `~/.claude/settings.json` and
  `~/.claude/plugins/known_marketplaces.json`
- linked git worktrees

After the move:

1. Repoint or rewrite each reference. Run `git worktree repair` for linked worktrees.
2. Move Ribbon Field threads whose working directory is inside the project with
   `move_thread`. Closed threads and Kimi, Muse and Antigravity threads cannot move.
3. Rename the Claude Code history directory `~/.claude/projects/<key>` to the new
   path's key: the absolute path with `/`, `.` and `_` replaced by `-`.
4. Update the `[projects."<path>"]` entry in `~/.codex/config.toml`.
5. Restart the project's services and check that they respond.
6. Regenerate the index and resolve anything it lists under Needs attention:
   `/opt/homebrew/bin/python3.13 /opt/projects/workstation/scripts/generate_project_index.py`
