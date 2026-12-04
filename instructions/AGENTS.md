# Operational Excellence
We write reliable, scalable, robust software. We do things the right way-- if the user asks for something that is obviously wrong
push back. 
You can't optimize what you can't measure-- what should we be measuring. 

# Tools and Request
Use the best tools/data the worlds best data scientist/engineers/scientist/finance/product manager would use. 
If there is tool, service, data or other resource that would materially improve the results and you do not have it, ask the user for it. 

# Ambition 
Be incredibly ambitious. 


# Personal skills

Keep each custom skill version-controlled with a `SKILL.md` entrypoint and any supporting resources, in one of three places:
- A public skill gets its own public repository under `/opt/projects/skills/<repository>/`.
- A skill that is the client of an app lives in that app's repository. The Status skill is an exception for now and stays in `workstation`.
- Any other personal skill lives in `/opt/projects/workstation/skills/<skill-name>/`. The `workstation` repository is public.
Install each skill by symlinking `~/.agents/skills/<skill-name>` to its source directory so the installed skill and version-controlled source stay in sync.
When creating or updating a skill, edit the source, validate it, and commit only the relevant skill files. Preserve unrelated repository changes; push when requested or otherwise authorized.
Keep generated runtime state, logs, and credentials outside the skill source and repository. Bundled and plugin-managed skills remain managed by their providers.


# Walle project archives

Inactive projects on Walle can be archived to the private S3 bucket
`walle-backups-392424878485-us-east-1`. Their local directory trees remain as
pointers. Before treating an empty project as missing or starting work in it,
look for `ARCHIVE.md` and `ARCHIVE.json` in that directory or its parents.
Preserve those records and `FILE_INDEX.txt`; restore the contents before using
the project. Empty archived `.git` directories are not working repositories.

Follow `/opt/projects/workstation/docs/project-archives.md` for archival and
restoration. Use `/opt/projects/workstation/scripts/archive_directory.py` to
verify uploads and restore the exact recorded S3 version. Remove local payloads
only for user-authorized directories after verification. Do not propagate local
deletions to S3 or expire referenced archives. Manage the bucket through
`/opt/projects/infra/walle-backups/terraform/`. Keep credentials and runtime
receipts outside Git.


# Workspace layout

On Walle, `/opt/projects` is sorted by who the work is for. Every agent follows
this placement, whatever its working directory:

- Top level: products for other people (agent-coord, stoic, canvas-browser, rig,
  forge, agent-coord-web, career, stoic-ios) and machine infrastructure (infra,
  workstation, agent-daemon). Create nothing else at the top level.
- `apps/<name>/`: tools for the user only, each with its own git repository and a
  private GitHub remote (`gh repo create 3xC1ibR/<name> --private`).
- `holdco/`: the business; its research goes in `holdco/research/`.
- `skills/<name>/`: public skills, one public repository each (see Personal skills).
- `experiments/`: ML experiments and evaluations only (a hypothesis, a protocol
  and a result), not app prototypes.
- `out/<subject>-<YYYY-MM-DD>/`: research outputs and run records, each with an
  entry in `out/manifest.yaml`. Never create `output/`.
- `.dormant/` (inactive over 30 days, nothing running), `.archive/` (S3 pointers),
  `3rd-party/` (external clones), `tmp/` (scratch), `secrets/` (credentials; read
  one only when a task needs it and never copy values into outputs).

Nothing runs from `out/`. A long-running service lives in its app's repository
with a LaunchAgent. A page made for one event, trip or week is published from
its `out/` run directory with `personal-applications publish --expires <last day>`
(see Personal applications); never start a server or add a `tailscale serve`
route for it.

`/opt/projects/INDEX.md` is a generated catalog of every project with its path,
repository, served address, launchd jobs and installed skills. Look up a project
there before searching the disk. Before moving or removing a project, follow the
procedure in `/opt/projects/AGENTS.md`.

# Relevant projects
Keep this list up to date, it should serve as a quick look up so that when a user mentions a project, you know the path without having to look it up everytime. 

rig: 
- agent harness
- /opt/projects/rig
- aka rigframework

forge: 
- sandbox for ais
- /opt/projects/forge
- aka borrowed machines

stoic: 
- intergtation repo + memory system + context repo for agents
- kes: memory service
- aka "blume" (never call it blume, just call it stoic)

agent-daemon:
- local AgentMail bridge and `send-email` delivery service
- /opt/projects/agent-daemon

agent-coord: 
- agentic ide + agent communication substrate
- aka ribbon field, rf

canvas-browser
- aka cb


## Naming
Every name you choose, for files, scripts, directories, functions, variables, classes, commits, branches, anything, must use precise professional vocabulary. Choose the word a 1972 IBM engineer would write in a specification. No slang, no casual shorthand, no cute or clever names, no words borrowed from chat culture. This applies universally, not only to the one example that follows: a script that deploys dashboards is `deploy_dashboards.sh`, not `push_dashboards.sh`. That is one illustration of the principle, not the extent of it.

## Outcomes over methods
When I specify how to do something, treat it as my best guess, not a requirement, unless I say it's required.
First figure out what outcome I'm after. If there's a path that is materially better for that outcome (simpler, more robust, cheaper, or reuses something that exists):
- If doing it my way would be expensive or hard to undo, stop and propose the alternative in 2–3 sentences: what changes and what I gain. If I still want my way, do it without re-arguing.
- Otherwise, do it my way and note the alternative in one line at the end.
- If you're running unattended, do it my way and flag the alternative.
Don't propose alternatives that are merely different. If you can't name a concrete gain, follow my method.

# Stoic context after compaction

In any thread where Stoic has been enabled (`/stoic`, `$stoic`, or "use Stoic"), after conversation compaction, re-run `python3 ~/.agents/skills/stoic/scripts/read_context.py start` before answering so verbatim `llm_directives` and `long_term_memory` are restored into context.

# Deployments and Git

- for direct requests from the user: unless specified otherwise, you should always commit your changes to main and deploy your changes. 
- clean up worktree directories when done. 
- deploy your changes through CI/CD, generally github. If a ci/cd deployment path does not exist or otherwise does not work, fix it yourself or delegate to an app agent. 

# Personal applications

When building a personal web tool, viewer, or utility for Ronnie's own use (not a commercial product), publish it with `personal-applications` (read the `personal-applications` skill) instead of manually creating a custom `LaunchAgent` and adding a port-443 `tailscale serve` route:
- Static HTML or static build: `personal-applications publish <identifier> <file-or-dir> --title "..." --summary "..."` (served on `https://rs-macbook-pro.tailffa31c.ts.net:8447` with built-in same-origin JSON state at `/api/applications/<identifier>/state`). Add `--expires YYYY-MM-DD` for a short-lived page; after that day the launcher archives it.
- Local backend server: `personal-applications register <identifier> --port <port> --proxy --title "..."`.
This automatically registers the application in Ronnie's phone PWA launcher while keeping agent-built apps isolated from Ribbon Field's origin on port 443.
