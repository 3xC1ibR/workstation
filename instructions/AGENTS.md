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

On Walle, `/opt/projects` is sorted by who the work is for:

- Top level: products for other people (agent-coord, stoic, canvas-browser, rig,
  forge, agent-coord-web, career, stoic-ios) and machine infrastructure (infra,
  workstation, agent-daemon, .agent-os). Create nothing else there.
- `.agent-os/`: the private home for standing-agent memory, agendas, recurring
  prompts, and the tools that execute them. Keep run records in `out/`.
- `apps/<name>/`: tools for the user only, each its own repository with a private
  GitHub remote.
- `holdco/`: the business; its research goes in `holdco/research/`.
- `skills/<name>/`: public skills, one public repository each.
- `experiments/`: ML experiments and evaluations only, not app prototypes.
- `out/<subject>-<YYYY-MM-DD>/`: research outputs and run records, each listed in
  `out/manifest.yaml`. Never create `output/`.
- `.dormant/` inactive projects, `.archive/` S3 pointers, `3rd-party/` external
  clones, `tmp/` scratch, `secrets/` credentials (read one only when a task needs
  it; never copy values into outputs).

Nothing runs from `out/`: a service lives in its app's repository with a
LaunchAgent, and a page for one event or week is published with
`personal-applications publish --expires <last day>`.

`/opt/projects/INDEX.md`, regenerated daily, lists every project's path,
repository, served address, jobs and skills; look projects up there first. To
move or remove a project, follow `/opt/projects/workstation/docs/project-moves.md`.

# Relevant projects
Keep this list up to date, it should serve as a quick look up so that when a user mentions a project, you know the path without having to look it up everytime. 

Agent OS
- Standing agents and proactive operations
- /opt/projects/.agent-os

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

# Asking the user

- An ask says what changes if the user says yes: which agent does what, and where. Link the report or delivery that holds the evidence; a bare question with no context cannot be decided. Give separable actions separate choices, so approving one never approves another.
- Ask each question once. A decision on a Status report or delivery already reaches the user, and the answer reaches your conversation; when you also raise a Ribbon Field ask for it, put the ask's number in that entry's `ask` field so the question is listed once.
- Before large work the user did not request (more than about an hour of agent time, or work that rests on a scope assumption the user could overturn in a sentence), ask one short scope question with your recommended scope as the default. Do the work after the answer.

# Stoic context after compaction

In any thread where Stoic has been enabled (`/stoic`, `$stoic`, or "use Stoic"), after conversation compaction, re-run `python3 ~/.agents/skills/stoic/scripts/read_context.py start` before answering so verbatim `llm_directives` and `long_term_memory` are restored into context.

# Standing agents after compaction

If you are Rook, Marshall or Singleton (a standing agent of Agent OS): after a start, a compaction or a restart, follow "Start, compaction and restart" in `/opt/projects/.agent-os/AGENTS.md` before answering. It restores the standing-agent rules, your own instructions and memory, and the `bitter-lesson` skill, none of which load on their own.

# Event-driven waiting in Ribbon Field

Never use recurring `agent-coord schedule` (`schedule_prompt`) polling loops to check whether delegated work finished, CI completed, user responses arrived, or machine/service state changed—polling wakes re-read the entire accumulated conversation context on no-op checks. Use Ribbon Field's event-driven primitives instead:
- Wait on background commands, watchers, or condition gates with `agent-coord job start --wake-self --continue '<instructions>' --timeout <seconds> -- <command> <args...>` (a zero-token OS process that blocks until an actual state change occurs and wakes the conversation once).
- Wait on delegated app agents or specific turns with `agent-coord thread create` (which subscribes to initial turn completion automatically) or `agent-coord subscribe --session <id>` / `--turn <session>:<turn>` / `--job <job-id>`.
- When an automatic or scheduled wake finds nothing worth interrupting the user for, run `agent-coord turn silent` before ending the turn.

# Deployments and Git

- for direct requests from the user: unless specified otherwise, you should always commit your changes to main and deploy your changes. 
- clean up worktree directories when done; create them under the repository's own `.worktrees/`, never at the top level of `/opt/projects`. 
- deploy your changes through CI/CD, generally github. If a ci/cd deployment path does not exist or otherwise does not work, fix it yourself or delegate to an app agent. 

# Application failure logging

Every application we build (web, desktop, mobile, CLI, or service) must record failures durably rather than leaving them only in transient UI banners or ephemeral console output:

- Persist unhandled exceptions, failed requests or background jobs, and user-facing error states (banners, toasts, alerts) to an inspectable failure log or ledger, so an agent can diagnose and triage defects directly without the user having to notice, screenshot, or report them.
- Include the timestamp, surface or route, operation, error message or status, and diagnostic context. Deduplicate repeated identical failures or bound retention so a fault loop cannot exhaust disk, and never log credentials or secret values.
- Keep failure logs in durable runtime storage outside the repository (`~/.local/state/<name>/` for local and personal applications; durable server storage or structured application logs for deployed services).
- Do not wire every application's failure log to wake an agent automatically unless requested; durable, queryable failure logging is the default requirement.

# Personal applications

A personal application is a tool the user keeps using, in `/opt/projects/apps/<name>/`.
Read the `personal-applications` skill before building one. It is done when
`personal-applications check <name>` passes:

- The repository is pushed to a private GitHub remote.
- A web app is in the launcher (the user's app hub): a static app is published
  with `personal-applications publish`; an app with a server runs under a
  LaunchAgent defined in the repository, answers HTTP, and is registered with
  `personal-applications register`. Never leave a server running from a shell or
  `nohup`, and never add a port-443 `tailscale serve` route.
- Dependencies are locked (`uv.lock`, `package-lock.json`); nothing runs on macOS's
  built-in Python.
- Runtime data lives in `~/.local/state/<name>/`, which the nightly backup
  includes. The repository holds only source, dependencies and build output.

These rules exist so an app survives a restart, a lost laptop and a move, and so
the user can find it. Judge how they fit each case: a native Mac app stays out of
the launcher; a page for one event or week is an artifact in `out/`, not an app;
an app the user has stopped using moves to `.dormant/`. When you decide a flagged
rule does not apply, write the reason in the repository's `application.toml` and
the check reports an exception instead of a failure.
