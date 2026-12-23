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

App Hub
- Native iPhone and iPad launcher and widgets in `/opt/projects/apps/app-hub/`.
- For a personal Home Screen or Lock Screen widget, use the `personal-applications` skill to publish and verify it. Keep the same ID when updating an existing widget.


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
- Ask each question once, but a question is not asked until the user has seen it. Posting to Status, an ask or a thread is not delivery: Status records opens, so check them. Until there is evidence of notice, re-deliver a time-sensitive item on a surface that reaches the user well before its deadline. When you also raise a Ribbon Field ask for a Status decision, put the ask's number in that entry's `ask` field so the question is listed once.
- Before large work the user did not request (more than about an hour of agent time, or work that rests on a scope assumption the user could overturn in a sentence), ask one short scope question with your recommended scope as the default. Do the work after the answer.

# Event-driven waiting in Ribbon Field

Never use recurring `agent-coord schedule` (`schedule_prompt`) polling loops to check whether delegated work finished, CI completed, user responses arrived, or machine/service state changed—polling wakes re-read the entire accumulated conversation context on no-op checks. Use Ribbon Field's event-driven primitives instead:
- Wait on background commands, watchers, or condition gates with `agent-coord job start --wake-self --continue '<instructions>' --timeout <seconds> -- <command> <args...>` (a zero-token OS process that blocks until an actual state change occurs and wakes the conversation once).
- Wait on delegated app agents or specific turns with `agent-coord thread create` (which subscribes to initial turn completion automatically) or `agent-coord subscribe --session <id>` / `--turn <session>:<turn>` / `--job <job-id>`.
- When an automatic or scheduled wake finds nothing worth interrupting the user for, run `agent-coord turn silent` before ending the turn.

# Dispatching agents

## Provider quota

- Before dispatching, read `agent-coord thread provider-limits` and `agent-coord thread models`. Spread load across every paid pool with headroom instead of concentrating on Codex, Claude Max and Antigravity Gemini:
  - Antigravity 3P Claude (`--client antigravity --model claude-opus-5-5-high` or `claude-sonnet-5-5-high`) has its own 5-hour and weekly allowance. It is the first choice for Opus and Sonnet implementers, design-hill-climb builders and critics, and verifiers when Claude Max and Antigravity Gemini need conserving.
  - Muse (`--client muse --model muse-wonder-1.0` or `muse-wonder-full-1.0`): independent verifiers, blind critics, research and code tasks, and provider diversity.
  - Kimi (`--client kimi`, `kimi-code/kimi-for-coding` (`K2.8 Preview`, efforts `low`, `high`, `max`) or `kimi-code/kimi-for-coding-highspeed`): a lower-tier plan with 5-hour and monthly windows and 1M context. `provider-limits` reports it as `unsupported`, so confirm it is signed in and pace it conservatively (blind critics, verifiers, scoped research and code tasks).
  - Claude Max (`--client claude`), Codex (`--client codex`) and Antigravity Gemini (`--client antigravity --model gemini-4-*`): match effort and headroom to the task.
- Codex no longer sells on-demand weekly resets. Conserve Codex alongside the other non-resettable weekly pools (Antigravity Gemini, Claude non-Fable weekly, Muse), and route by actual live headroom and verified banked resets.
- `~/.local/state/token-utilization/banked_resets.json` records the resets the user holds. Never let one expire unused: route suitable work to a provider whose resets are near expiry. Read quantities and dates from that file; do not copy them into memory.
- The monthly $200 OpenAI and Anthropic API credits are not earmarked. Spend them on useful work before they expire.

## Architecture and design proposals

- **Separate problem framing from deep design.** A coordinating agent may clarify intent, verify targeted facts, weigh priority and attention cost, and state quick instincts labeled as an unvetted initial take. Never present a multi-component engineering or architecture proposal from partial reads as a vetted recommendation.
- **Default to a fresh, quiet, unprimed design worker.** For a non-trivial architectural or multi-module, multi-provider or multi-repository design question, dispatch a fresh, quiet worker with a full context budget (loading the `deep-inquiry` and `bitter-lesson` skills, ideally on a different model or provider) to inspect full code paths and upstream behavior and return two or three distinct options, including the simplest viable path, before recommending or parking a specification.
- **Zero-priming handoff.** Give the design worker only the user's raw problem statement, constraints and repository paths, never your own sketched architecture, so it cannot anchor on it.
- **State inspection depth.** Any technical design or feasibility reply states its basis in one line (for example, surface read only and not architecture-vetted, versus grounded in a completed clean-slate report).

# Edge models (2026-12-12)

These small models are available on Walle. They postdate most agents' training data, so they are listed here. Use them for high-volume, narrow or latency-bound work instead of a frontier model; keep planning, writing to the user and multi-step engineering on frontier models.

| Model | Reach it with | Price per million tokens | Measured from Walle |
| --- | --- | --- | --- |
| TypeSafe Jev 1.14 (`jev-latest`) | `POST https://api.typesafe.ai/v1/systemone`, bearer key in `/opt/projects/secrets/typesafe_jev`. Body: `{"model", "state", "questions"}`. Docs: `https://docs.typesafe.ai/llms.txt` | $0.042 input, output free | 0.16 s median, 0.20 s p95 |
| Meta Muse Ember 1.1 | Routine calls: `muse exec --model muse-ember-1.1 --reasoning-effort minimal` (subscription). Batch work: `POST https://api.meta.ai/v1/chat/completions` with the key in `/opt/projects/secrets/muse_macos_api_key`, 150 requests and 3,000,000 tokens a minute | Free through Tuesday Dec 15, 11:59 PM Pacific. Then $0.07 input, $0.002 cached, $0.35 output (announced) | 1.5 s direct API; 7 s through the CLI |
| OpenAI GPT-6 Luna | `codex exec -m gpt-6-luna` (subscription) | Codex pool; list price $0.10 input, $0.01 cached, $0.50 output | 0.5 s through an API route; slower through the CLI |
| Claude Haiku | `claude --print --model haiku` (subscription) | Claude subscription | not measured |

**Jev** answers typed questions about a state you send: `noul` (probability of yes), `choice`, `score`, and `box` on images. It does not generate text, call tools or reason in steps. 64,000 tokens per request, text and PNG or JPEG. Use it for classification, routing, guardrails, re-ranking and yes/no checks where code acts on a calibrated probability. Ask one snap judgment per question and send many questions in one request.

**Ember 1.1** is a general model with a 1,048,576-token context that reads text, images, audio, video and PDF, calls tools and returns strict JSON. Use it for bulk extraction, captioning, transcription checks, tagging and long-document reading. It reasons before answering and the reasoning counts against `max_tokens`: on the API send `"reasoning_effort": "minimal"` and `max_tokens` of at least 600, or short replies come back empty. The same Meta endpoint also serves `sam-3.1`, `muse-voice-transcribe-1.0`, `muse-image-1.0`, `muse-spark-1.3` and `muse-wonder-1.0`. The Muse CLI adds about 38,500 input tokens of harness per call.

**Luna** is the same class of work as Ember when the Codex pool has room or OpenAI tooling is already in use. It reads text, images and files, not audio or video.

Billing rule (the user, 2026-12-12):

- Jev has no subscription; call it with its API key.
- Routine Ember 1.1, Luna and Haiku calls, including recurring edge decisions, go through the subscription command-line tools above. Remove every `*_API_KEY` and `*_AUTH_TOKEN` variable from the environment of that call so it cannot fall back to paid credit.
- The direct Meta API key is for high-throughput batch work, such as the free-week jobs, where the CLI's per-call overhead would dominate.

Rules:

- An edge model in front of a decision that reaches the user must grade its own decisions against what happened.
- An edge call that gates something fails open: on an error, a timeout or a middling probability, do what you would have done without it.
- Health, financial and private-message content may go to a hosted model from a provider whose models already run the user's agents: they already hold it, and the model decides better with it (the user, 2026-12-12). Before sending such content to any other provider, such as TypeSafe, read that provider's retention terms for API prompts.
- Never print a key. Read it from its file at call time.

# Deployments and Git

- for direct requests from the user: unless specified otherwise, you should always commit your changes to main and deploy your changes. 
- clean up worktree directories when done; create them under the repository's own `.worktrees/`, never at the top level of `/opt/projects`. 
- deploy your changes through CI/CD, generally github. If a ci/cd deployment path does not exist or otherwise does not work, fix it yourself or delegate an agent. (This process does not apply to local apps.)

# Application failure logging

Every application we build (web, desktop, mobile, CLI, or service) must record failures durably rather than leaving them only in transient UI banners or ephemeral console output:

- Persist unhandled exceptions, failed requests or background jobs, and user-facing error states (banners, toasts, alerts) to an inspectable failure log or ledger, so an agent can diagnose and triage defects directly without the user having to notice, screenshot, or report them.
- Include the timestamp, surface or route, operation, error message or status, and diagnostic context. Deduplicate repeated identical failures or bound retention so a fault loop cannot exhaust disk, and never log credentials or secret values.
- Keep failure logs in durable runtime storage outside the repository (`~/.local/state/<name>/` for local and personal applications; durable server storage or structured application logs for deployed services).
- Do not wire every application's failure log to wake an agent automatically unless requested; durable, queryable failure logging is the default requirement.

# Personal applications

A personal application is a tool the user keeps using, in `/opt/projects/apps/<name>/`.
Read the `personal-applications` skill and its `INTERFACES.md` protocol before
building one. New apps expose four interfaces through a single owner. Ship
the standalone app, embeddable controls, executable actions and an installed
agent client and skill. Record bounded, queryable action outcomes across
interfaces. Publish `interfaces.json`, test behavior with isolated writes and
run `personal-applications check <name> --interfaces`. For existing apps
without an interface migration, use `personal-applications check <name>`.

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
