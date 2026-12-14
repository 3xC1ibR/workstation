#!/usr/bin/env python3
"""Generate /opt/projects/INDEX.md, the catalog of where everything lives.

The catalog is derived from the filesystem and the running machine, never
maintained by hand: directory placement gives the category; git, GitHub,
~/.agents/skills, launchd and Tailscale Serve give the remaining columns.
It also lists layout violations so drift is visible.

Usage: generate_project_index.py [--root /opt/projects] [--output PATH]
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import sqlite3
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

HOME = Path.home()
TAILSCALE = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
GITHUB_OWNER = "3xC1ibR"

# Directories that belong at the top level. Everything else at the top level
# must be one of the container directories below.
PRODUCTS = {
    "agent-coord": "Ribbon Field (agent-coord)",
    "agent-coord-web": "ribbonfield.com site",
    "canvas-browser": "Canvas Browser",
    "career": "Résumé, LinkedIn text and rquinonez.com",
    "forge": "Forge sandbox platform",
    "rig": "Rig agent harness",
    "stoic": "Stoic",
    "stoic-ios": "Stoic iOS client",
}
INFRASTRUCTURE = {
    ".agent-os": "Standing-agent state, operating prompts and tools",
    "agent-daemon": "AgentMail bridge and send-email delivery",
    "infra": "Shared infrastructure (Terraform)",
    "workstation": "Machine configuration, instructions and private skills",
}
CONTAINERS = [
    ("apps", "Apps", "Standalone tools for the user only."),
    ("skills", "Public skills", "One public repository per skill."),
    ("holdco", "HoldCo", "The business: products, skills, tools and research."),
    ("experiments", "Experiments", "ML experiments and evaluations: a hypothesis and a result."),
    (".dormant", "Dormant", "Inactive for more than 30 days and not running."),
    ("3rd-party", "Third-party", "External repositories cloned for reference."),
    (".archive", "Archived", "Archived to S3; local directories are pointers."),
]
SPECIAL = {"out", "tmp", "secrets"}
INACTIVE_CATEGORIES = {"Dormant", "Archived", "Third-party"}
ALLOWED_TOP_LEVEL_FILES = {"INDEX.md", ".DS_Store", ".ignore"}
SKIP_NAMES = {".DS_Store", ".git", "node_modules", "__pycache__", ".venv"}


def run(*args: str, timeout: int = 30, environment: dict | None = None) -> str:
    try:
        result = subprocess.run(
            args, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=timeout, check=False, env=environment,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout if result.returncode == 0 else ""


@dataclass
class Entry:
    path: Path
    category: str
    description: str = ""
    repository: str = ""
    last_change: str = ""
    worktree: bool = False
    skills: list[str] = field(default_factory=list)
    services: list[str] = field(default_factory=list)
    addresses: list[str] = field(default_factory=list)
    done: str = ""
    last_opened: str = ""
    state_written: str = ""


def github_repositories() -> dict[str, dict]:
    output = run(
        "gh", "repo", "list", GITHUB_OWNER, "--limit", "300",
        "--json", "name,isPrivate,description", timeout=60,
    )
    try:
        return {item["name"].lower(): item for item in json.loads(output)}
    except (json.JSONDecodeError, TypeError):
        return {}


def shorten(text: str, limit: int = 110) -> str:
    text = text.replace("`", "").replace("|", "/").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def readme_summary(path: Path) -> str:
    for name in ("README.md", "README", "readme.md"):
        readme = path / name
        if not readme.is_file():
            continue
        try:
            lines = readme.read_text(errors="replace").splitlines()[:40]
        except OSError:
            return ""
        heading = ""
        for line in lines:
            text = line.strip()
            if not text or text.startswith(("```", "<", "|", "!", "[!", "---")):
                continue
            if text.startswith("#"):
                heading = heading or text.lstrip("#").strip()
                continue
            return shorten(text)
        return shorten(heading)
    return ""


def describe(entry: Entry, repositories: dict[str, dict], label: str = "") -> None:
    path = entry.path
    git_marker = path / ".git"
    if git_marker.exists():
        entry.worktree = git_marker.is_file()
        remote = run("git", "-C", str(path), "remote", "get-url", "origin").strip()
        entry.last_change = run("git", "-C", str(path), "log", "-1", "--format=%cs").strip()
        match = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?$", remote)
        if match:
            owner, name = match.groups()
            info = repositories.get(name.lower()) if owner == GITHUB_OWNER else None
            if info:
                visibility = "private" if info.get("isPrivate") else "public"
                entry.repository = f"{owner}/{name} ({visibility})"
                entry.description = shorten(info.get("description") or "")
            else:
                entry.repository = f"{owner}/{name}"
        elif remote:
            entry.repository = remote
        elif (path / "ARCHIVE.md").is_file() or (git_marker.is_dir() and not any(git_marker.iterdir())):
            entry.repository = "archive pointer"
        else:
            entry.repository = "NO REMOTE"
    else:
        entry.repository = "not a repository"
    if not entry.last_change:
        try:
            entry.last_change = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d")
        except OSError:
            pass
    if not entry.description:
        entry.description = readme_summary(path) or label
    if (path / "ARCHIVE.md").is_file():
        entry.description = (entry.description + " (archived; see ARCHIVE.md)").strip()


def installed_skills() -> dict[str, Path]:
    directory = HOME / ".agents" / "skills"
    if not directory.is_dir():
        return {}
    return {
        link.name: Path(os.path.realpath(link))
        for link in sorted(directory.iterdir())
        if link.is_symlink()
    }


def launchd_jobs() -> tuple[list[tuple[str, set[Path], str]], list[str]]:
    """Return LaunchAgents that name /opt/projects, and plists that cannot be read.

    A LaunchAgent is often a symlink into its repository, so moving the
    repository leaves a link to a missing file that launchd silently skips.
    """
    loaded = {}
    for line in run("launchctl", "list").splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) == 3:
            loaded[parts[2]] = parts[0]
    jobs = []
    unreadable = []
    for plist in sorted((HOME / "Library" / "LaunchAgents").glob("*.plist")):
        try:
            data = plistlib.loads(plist.read_bytes())
        except FileNotFoundError:
            unreadable.append(f"{plist.name} -> {os.readlink(plist)} (link target missing)")
            continue
        except Exception as error:
            unreadable.append(f"{plist.name} ({type(error).__name__})")
            continue
        label = data.get("Label", plist.stem)
        text = json.dumps(data, default=str)
        paths = {Path(p.rstrip(".,)")) for p in re.findall(r"/opt/projects/[^\"'\s;&:]+", text)}
        if not paths:
            continue
        pid = loaded.get(label)
        state = "not loaded" if pid is None else ("running" if pid != "-" else "scheduled")
        jobs.append((label, paths, state))
    return jobs, unreadable


def listening_process(port: int) -> tuple[Path | None, str]:
    pids = run("lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t").split()
    if not pids:
        return None, "nothing listening"
    pid = pids[0]
    command = run("ps", "-o", "command=", "-p", pid).strip()
    cwd_lines = run("lsof", "-a", "-p", pid, "-d", "cwd", "-Fn").splitlines()
    cwd = next((Path(line[1:]) for line in cwd_lines if line.startswith("n")), None)
    for candidate in [cwd, *[Path(p) for p in re.findall(r"/opt/projects/\S+", command)]]:
        if candidate and str(candidate).startswith("/opt/projects/"):
            return candidate, command
    return None, command


def served_addresses() -> list[tuple[str, int, Path | None, str]]:
    try:
        # Tailscale.app treats an invocation without TAILSCALE_BE_CLI as a GUI
        # launch and never returns when started from launchd.
        environment = {**os.environ, "TAILSCALE_BE_CLI": "1"}
        status = json.loads(run(TAILSCALE, "serve", "status", "--json", timeout=10, environment=environment))
    except json.JSONDecodeError:
        return []
    routes = []
    for host, web in (status.get("Web") or {}).items():
        for prefix, handler in (web.get("Handlers") or {}).items():
            match = re.match(r"https?://(?:127\.0\.0\.1|localhost):(\d+)", handler.get("Proxy", ""))
            if not match:
                continue
            port = int(match.group(1))
            url = f"https://{host.removesuffix(':443')}{prefix}"
            directory, command = listening_process(port)
            routes.append((url, port, directory, command))
    return sorted(routes)


def owner_of(path: Path, entries: list[Entry]) -> Entry | None:
    best = None
    for entry in entries:
        if path == entry.path or entry.path in path.parents:
            if best is None or len(entry.path.parts) > len(best.path.parts):
                best = entry
    return best


def collect(root: Path) -> tuple[list[Entry], dict]:
    repositories = github_repositories()
    entries: list[Entry] = []
    attention: dict[str, list[str]] = {
        "Outside the layout": [],
        "Loose files at the top level": [],
        "Repositories without a remote": [],
        "Linked git worktrees": [],
        "Broken skill links": [],
        "LaunchAgents that cannot be read": [],
        "Services pointing at missing paths": [],
        "Served addresses with nothing listening": [],
        "Services running from out/": [],
        "Apps failing their definition of done": [],
        "Apps unopened for 30 days": [],
    }
    container_titles = {name: title for name, title, _ in CONTAINERS}
    for child in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        name = child.name
        if name in SKIP_NAMES:
            continue
        if not child.is_dir():
            if name not in ALLOWED_TOP_LEVEL_FILES:
                attention["Loose files at the top level"].append(name)
            continue
        if name in PRODUCTS or name in INFRASTRUCTURE:
            category = "Products" if name in PRODUCTS else "Infrastructure"
            entries.append(Entry(child, category))
            describe(entries[-1], repositories, PRODUCTS.get(name) or INFRASTRUCTURE[name])
        elif name in container_titles:
            for item in sorted(child.iterdir(), key=lambda p: p.name.lower()):
                if item.is_dir() and item.name not in SKIP_NAMES and not item.name.startswith("."):
                    entries.append(Entry(item, container_titles[name]))
                    describe(entries[-1], repositories)
        elif (child / ".git").is_file():
            entries.append(Entry(child, "Linked git worktrees"))
            describe(entries[-1], repositories)
        elif name.startswith("."):
            continue  # Hidden tool state (caches, editor and deployment settings).
        elif name not in SPECIAL:
            entries.append(Entry(child, "Outside the layout"))
            describe(entries[-1], repositories)
            attention["Outside the layout"].append(name)

    for entry in entries:
        relative = str(entry.path.relative_to(root))
        if entry.repository == "NO REMOTE" and entry.category not in INACTIVE_CATEGORIES:
            attention["Repositories without a remote"].append(relative)
        if entry.worktree:
            attention["Linked git worktrees"].append(relative)

    skills = installed_skills()
    for skill, target in skills.items():
        if not (target / "SKILL.md").is_file():
            if not str(target).startswith(str(root)):
                continue  # Provider-managed skills are outside this layout.
            attention["Broken skill links"].append(f"{skill} -> {target}")
        elif owner := owner_of(target, entries):
            owner.skills.append(skill)

    jobs, unreadable_plists = launchd_jobs()
    attention["LaunchAgents that cannot be read"].extend(unreadable_plists)
    for label, paths, state in jobs:
        missing = sorted(str(p) for p in paths if not p.exists() and not p.parent.exists())
        if missing:
            attention["Services pointing at missing paths"].append(f"{label}: {', '.join(missing)}")
        if any(str(p).startswith(str(root / "out") + "/") for p in paths):
            attention["Services running from out/"].append(label)
        owners = {id(o): o for o in (owner_of(p, entries) for p in paths) if o}
        for owner in owners.values():
            owner.services.append(f"{label} ({state})")

    routes = served_addresses()
    for url, port, directory, command in routes:
        if command == "nothing listening":
            attention["Served addresses with nothing listening"].append(f"{url} (port {port})")
        elif directory and str(directory).startswith(str(root / "out") + "/"):
            attention["Services running from out/"].append(f"{url} ({directory.relative_to(root)})")
        if directory and (owner := owner_of(directory, entries)):
            owner.addresses.append(url)

    out_summary = {}
    out_directory = root / "out"
    if out_directory.is_dir():
        runs = [p.name for p in out_directory.iterdir() if p.is_dir() and not p.name.startswith(".")]
        manifest = out_directory / "manifest.yaml"
        listed = set()
        if manifest.is_file():
            listed = set(re.findall(r"^path:\s*(\S+)", manifest.read_text(errors="replace"), re.M))
        out_summary = {"runs": len(runs), "registered": sum(r in listed for r in runs)}
    usage_since = assess_applications(entries, attention)
    return entries, {"attention": attention, "skills": skills, "routes": routes, "out": out_summary,
                     "usage_since": usage_since}


STATE_HOME = HOME / ".local/state"
# Runtime state that automation writes, not the user: logs, diagnostics,
# locks, caches, verification output and database journals.
AUTOMATED_DIRECTORY_MARKERS = (
    "log", "cache", "tmp", "temp", "verification", "validation", "backup",
    "screens", "screenshot", "failure", "heartbeat", "health", "lock",
)
AUTOMATED_FILE_MARKERS = ("fail", "error", "heartbeat", "health", "lock", "cache")
AUTOMATED_FILE_SUFFIXES = (
    ".log", ".err", ".lock", ".pid", ".sock", ".tmp", ".swp", ".partial",
    "-wal", "-shm", "-journal",
)
DORMANCY_DAYS = 30


def application_state_activity(name: str, state_home: Path | None = None) -> datetime | None:
    """Return the newest modification time of an application's runtime state,
    ignoring files that daemons, logging and verification write on their own."""
    base = (state_home or STATE_HOME) / name
    if not base.is_dir():
        return None
    newest = 0.0
    for directory, subdirectories, files in os.walk(base):
        subdirectories[:] = [
            d for d in subdirectories
            if not d.startswith(".") and not any(m in d.lower() for m in AUTOMATED_DIRECTORY_MARKERS)
        ]
        for file in files:
            lowered = file.lower()
            if file.startswith(".") or lowered.endswith(AUTOMATED_FILE_SUFFIXES) \
                    or any(m in lowered for m in AUTOMATED_FILE_MARKERS):
                continue
            try:
                newest = max(newest, (Path(directory) / file).stat().st_mtime)
            except OSError:
                continue
    return datetime.fromtimestamp(newest).astimezone() if newest else None


def describe_application_usage(
    has_interface: bool, launcher_opened: str | None, state_activity: datetime | None,
) -> tuple[str, str]:
    """Return the (launcher opens, state written) table cells.

    A missing launcher open is "none recorded", never "never": the launcher
    cannot see direct tailnet routes, bookmarks or installed web apps."""
    state = state_activity.strftime("%Y-%m-%d") if state_activity else "none"
    if not has_interface:
        return "n/a", state
    return ((launcher_opened or "")[:10] or "none recorded"), state


def is_dormancy_candidate(
    launcher_opened: str | None, state_activity: datetime | None,
    tracked_long_enough: bool, now: datetime,
) -> bool:
    """True only when neither launcher opens nor runtime state show use in 30 days."""
    if not tracked_long_enough:
        return False
    for moment in (datetime.fromisoformat(launcher_opened) if launcher_opened else None, state_activity):
        if moment and (now - moment).days < DORMANCY_DAYS:
            return False
    return True


def assess_applications(entries: list[Entry], attention: dict[str, list[str]]) -> str:
    """Run `personal-applications check` on every app and record launcher usage.

    Returns the date launcher usage tracking began, the earliest recorded open.
    """
    scripts = Path("/opt/projects/workstation/skills/personal-applications/scripts")
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    try:
        from application_check import check_applications

        reports = check_applications(every=True)
    except Exception as error:  # The index must still be written when a check cannot run.
        attention["Apps failing their definition of done"].append(f"check could not run: {error}")
        return ""
    try:
        registry = json.loads((HOME / ".local/state/personal-applications/registry.json").read_text())
        opens = [p.get("last_opened_at") for p in registry.get("preferences", {}).values() if p.get("last_opened_at")]
    except (OSError, ValueError):
        opens = []
    usage_since = min(opens)[:10] if opens else ""
    now = datetime.now().astimezone()
    tracked_long_enough = bool(usage_since) and (now - datetime.fromisoformat(min(opens))).days >= 30
    by_path = {str(e.path): e for e in entries}
    for report in reports:
        entry = by_path.get(report.path)
        failures = [c for c in report.checks if c.status == "FAIL"]
        if entry:
            entry.done = "pass" if report.status == "PASS" else (
                "fails: " + ", ".join(c.name for c in failures) if failures else "warnings")
            exempt = [c.name for c in report.checks if c.status == "EXEMPT"]
            if exempt and not failures:
                entry.done += f" (exception: {', '.join(exempt)})"
            activity = application_state_activity(Path(report.path).name)
            entry.last_opened, entry.state_written = describe_application_usage(
                bool(report.launcher_ids), report.last_opened_at, activity)
        if failures:
            attention["Apps failing their definition of done"].append(shorten(
                f"{report.name}: " + "; ".join(f"{c.name}: {c.detail}" for c in failures), 240))
        if report.launcher_ids and is_dormancy_candidate(
                report.last_opened_at, application_state_activity(Path(report.path).name), tracked_long_enough, now):
            last = report.last_opened_at
            attention["Apps unopened for 30 days"].append(
                f"{report.name} (no launcher open recorded{' since ' + last[:10] if last else ''} and no "
                f"user state written in {DORMANCY_DAYS} days; candidate for .dormant/)")
    return usage_since



def render(root: Path, entries: list[Entry], extra: dict) -> str:
    now = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    lines = [
        "# /opt/projects index",
        "",
        f"Generated {now} by `workstation/scripts/generate_project_index.py`. Do not edit",
        "by hand; rerun the script. Placement rules are in `/opt/projects/workstation/instructions/AGENTS.md`.",
        "",
    ]
    feedback_path = Path(os.environ.get("PERSONAL_APPLICATIONS_HOME", str(HOME / ".local/state/personal-applications"))) / "feedback.sqlite3"
    if feedback_path.is_file():
        try:
            with sqlite3.connect(feedback_path.as_uri() + "?mode=ro", uri=True) as database:
                count = database.execute("SELECT count(*) FROM feedback_items WHERE status='open'").fetchone()[0]
                reports = database.execute("SELECT application_id,kind,summary FROM feedback_items WHERE status='open' ORDER BY created_at LIMIT 20").fetchall()
            lines += ["## Personal application feedback", "", f"{count} open reports. Read and claim them with `personal-applications feedback list --status open --json`.", ""]
            if reports:
                lines += ["| Application | Type | Summary |", "|---|---|---|"]
                for application, kind, summary in reports:
                    lines.append(f"| {shorten(application)} | {kind} | {shorten(summary)} |")
                lines.append("")
        except sqlite3.Error:
            lines += ["Personal application feedback could not be read; inspect `personal-applications feedback list --json`.", ""]
    order = [
        "Products", "Infrastructure", *[t for _, t, _ in CONTAINERS],
        "Linked git worktrees", "Outside the layout",
    ]
    notes = {t: d for _, t, d in CONTAINERS}
    for category in order:
        group = [e for e in entries if e.category == category]
        if not group:
            continue
        lines += [f"## {category}", ""]
        if category in notes:
            lines += [notes[category], ""]
        applications = category == "Apps"
        if applications:
            lines += [
                "Done is the result of `personal-applications check`. Launcher opens counts only clicks on"
                + (f" the :8447 launcher card (recorded since {extra['usage_since']})" if extra.get("usage_since") else " the :8447 launcher card")
                + "; it cannot see direct tailnet routes, bookmarks or installed web apps, so `none recorded`",
                "does not mean unused. State written is the newest modification of a file in",
                "`~/.local/state/<app>/`, excluding logs, caches, locks, diagnostics and verification output; it can",
                "still include writes by scheduled jobs, so it shows the app's data is live, not that the user opened it.",
                "",
                "| Path | Description | Repository | Last change | Runs as | Done | Launcher opens | State written |",
                "|---|---|---|---|---|---|---|---|",
            ]
        else:
            lines += ["| Path | Description | Repository | Last change | Runs as |", "|---|---|---|---|---|"]
        for e in group:
            runs_as = [
                *(f"skill `{s}`" for s in sorted(e.skills)),
                *e.addresses,
                *(f"launchd {s}" for s in e.services),
            ]
            path = str(e.path.relative_to(root)) + ("/ (worktree)" if e.worktree else "/")
            row = f"| `{path}` | {e.description} | {e.repository} | {e.last_change} | {'<br>'.join(runs_as)} |"
            if applications:
                row += f" {e.done} | {e.last_opened} | {e.state_written} |"
            lines.append(row)
        lines.append("")

    lines += ["## Served addresses", "", "| Address | Source | Process |", "|---|---|---|"]
    for url, port, directory, command in extra["routes"]:
        owner = owner_of(directory, entries) if directory else None
        shown = owner.path if owner else directory
        source = f"`{shown.relative_to(root)}/`" if shown else ""
        process = shorten(command.replace(str(HOME), "~"), 90)
        lines.append(f"| {url} | {source} | port {port}: `{process}` |")
    lines += ["", "## Installed skills", "", "| Skill | Source |", "|---|---|"]
    for skill, target in sorted(extra["skills"].items()):
        lines.append(f"| `{skill}` | `{str(target).replace(str(HOME), '~')}` |")
    lines.append("")

    if out := extra["out"]:
        lines += [
            "## out/", "",
            f"{out['runs']} run directories; {out['registered']} have a `manifest.yaml` entry.", "",
        ]

    lines += ["## Needs attention", ""]
    attention = {k: v for k, v in extra["attention"].items() if v}
    if not attention:
        lines += ["Nothing.", ""]
    for heading, items in attention.items():
        lines += [f"**{heading}** ({len(items)})", "", *[f"- `{item}`" for item in items], ""]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path("/opt/projects"))
    parser.add_argument("--output", type=Path)
    arguments = parser.parse_args()
    root = arguments.root.resolve()
    output = arguments.output or root / "INDEX.md"
    entries, extra = collect(root)
    temporary = output.with_suffix(".tmp")
    temporary.write_text(render(root, entries, extra))
    temporary.replace(output)
    counts = {k: len(v) for k, v in extra["attention"].items() if v}
    print(f"wrote {output}: {len(entries)} entries; attention {counts or 'none'}")


if __name__ == "__main__":
    main()
