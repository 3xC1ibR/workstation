#!/usr/bin/env python3
"""Check a personal application against its definition of done.

The definition lives in the global agent instructions
(/opt/projects/workstation/instructions/AGENTS.md, "Personal applications").
Every check reads live state: git, GitHub, launchd, listening sockets, HTTP,
the application directory registry and the nightly backup record.

An agent that decides a rule does not apply to an application records the
reason in the repository's application.toml:

    [exceptions]
    launcher = "Native macOS application opened from the Dock."

A WARN or FAIL from that check is then reported as EXEMPT with the reason.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from directory_store import DirectoryStore, default_state_home, parse_loopback_target

APPLICATIONS_ROOT = Path("/opt/projects/apps")
STATE_ROOT = Path.home() / ".local" / "state"
LAUNCH_AGENTS = Path.home() / "Library" / "LaunchAgents"
BACKUP_RECORD = STATE_ROOT / "agent-data-backups" / "last-run.json"
DIRECTORY_SERVICE_PORT = 8768
SYSTEM_PYTHON_PREFIXES = (
    "/usr/bin/python",
    "/Library/Developer/CommandLineTools/",
    "/System/Library/Frameworks/Python.framework/",
)
LOCKFILES = {
    "pyproject.toml": ("uv.lock", "poetry.lock", "pdm.lock"),
    "package.json": ("package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock", "bun.lockb"),
}
SEARCH_EXCLUDED = {"node_modules", ".venv", "venv", ".git", ".worktrees", "dist", "build"}
# Ignored paths that are reproducible (dependencies, builds, caches) or disposable
# (logs, editor files). Anything else ignored inside a repository is runtime data.
REPRODUCIBLE_COMPONENTS = {
    "node_modules", ".venv", "venv", "dist", "build", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", ".vite", ".next", ".turbo", "coverage", ".coverage",
    "test-results", "playwright-report", ".worktrees", "cache", ".cache", ".design",
    ".DS_Store", ".idea", ".vscode", "models", ".scratch", "scratch", ".tmp", "tmp",
    ".beads",  # the development issue tracker, not application data
}
DISPOSABLE_SUFFIXES = (".pyc", ".log", ".tsbuildinfo", ".swp")
DATA_DIRECTORY_NAMES = {"data", "state", "audio", "recordings", "uploads", "db"}
DATA_SUFFIXES = (
    ".json", ".jsonl", ".ndjson", ".sqlite", ".sqlite3", ".db", ".csv", ".tsv", ".parquet",
    ".wav", ".mp3", ".m4a", ".flac", ".ogg", ".opus", ".npz", ".npy", ".pkl", ".pickle",
)
EXCEPTIONS_FILE = "application.toml"
CHECK_NAMES = ("repository", "service", "runtime", "health", "launcher", "feedback", "data")
AGENT_PROCESS_PATTERN = re.compile(r"\b(codex|claude|kimi|gemini|muse|agent-coord|antigravity)\b", re.IGNORECASE)


@dataclass
class Finding:
    name: str
    status: str  # PASS, SKIP, EXEMPT (a recorded exception), WARN or FAIL
    detail: str


@dataclass
class ApplicationReport:
    name: str
    path: str
    status: str = "PASS"
    checks: list[Finding] = field(default_factory=list)
    ports: list[int] = field(default_factory=list)
    launcher_ids: list[str] = field(default_factory=list)
    last_opened_at: str | None = None
    open_count: int = 0

    def add(self, name: str, status: str, detail: str) -> None:
        self.checks.append(Finding(name, status, detail))
        rank = {"PASS": 0, "SKIP": 0, "EXEMPT": 0, "WARN": 1, "FAIL": 2}
        if rank[status] > rank[self.status]:
            self.status = status

    def apply_exceptions(self, exceptions: dict[str, str]) -> None:
        """Report WARN and FAIL findings of excepted checks as EXEMPT with the recorded reason."""
        findings, self.checks, self.status = self.checks, [], "PASS"
        for finding in findings:
            reason = exceptions.get(finding.name)
            if reason and finding.status in ("WARN", "FAIL"):
                self.add(finding.name, "EXEMPT", f"{reason.strip()} (check found: {finding.detail})")
            else:
                self.add(finding.name, finding.status, finding.detail)


def run(*arguments: str, timeout: int = 20, cwd: Path | None = None) -> tuple[int, str]:
    try:
        completed = subprocess.run(
            arguments, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout
        )
        return completed.returncode, completed.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def inside(path: str | Path | None, directory: Path) -> bool:
    if not path:
        return False
    text = str(path)
    return text == str(directory) or text.startswith(str(directory) + "/")


class MachineState:
    """Live machine state shared by every application check in one run."""

    def __init__(self) -> None:
        self.uid = os.getuid()
        self.parents = self._process_parents()
        self.commands = self._process_commands()
        self.listeners = self._listeners()
        self.jobs = self._launch_agents()
        self.store = DirectoryStore(default_state_home(), self_port=DIRECTORY_SERVICE_PORT)
        self.registry = self.store._load_registry()
        self.routes = self.store._discover_tailscale_routes(fresh=True)
        self.backup_sources = self._backup_sources()

    @staticmethod
    def _process_parents() -> dict[int, int]:
        parents = {}
        for line in run("ps", "-axo", "pid=,ppid=")[1].splitlines():
            parts = line.split()
            if len(parts) == 2:
                parents[int(parts[0])] = int(parts[1])
        return parents

    @staticmethod
    def _process_commands() -> dict[int, str]:
        commands = {}
        for line in run("ps", "-axo", "pid=,command=")[1].splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) == 2:
                commands[int(parts[0])] = parts[1]
        return commands

    @staticmethod
    def _listeners() -> list[dict]:
        """Return one record per listening TCP port: pid, port, bound address and working directory."""
        listeners: dict[tuple[int, int], dict] = {}
        pid = None
        for line in run("lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-Fpn")[1].splitlines():
            if line.startswith("p"):
                pid = int(line[1:])
            elif line.startswith("n") and pid is not None:
                address = line[1:]
                port = int(address.rsplit(":", 1)[1]) if ":" in address else None
                if port is not None:
                    listeners.setdefault((pid, port), {"pid": pid, "port": port, "address": address.rsplit(":", 1)[0]})
        pids = sorted({key[0] for key in listeners})
        cwds: dict[int, str] = {}
        if pids:
            current = None
            output = run("lsof", "-nP", "-a", "-d", "cwd", "-p", ",".join(map(str, pids)), "-Fpn")[1]
            for line in output.splitlines():
                if line.startswith("p"):
                    current = int(line[1:])
                elif line.startswith("n") and current is not None:
                    cwds[current] = line[1:]
        for record in listeners.values():
            record["cwd"] = cwds.get(record["pid"], "")
        return list(listeners.values())

    def _launch_agents(self) -> list[dict]:
        loaded = {}
        for line in run("launchctl", "list")[1].splitlines()[1:]:
            parts = line.split("\t")
            if len(parts) == 3:
                loaded[parts[2]] = {"pid": None if parts[0] == "-" else int(parts[0]), "last_exit": parts[1]}
        jobs = []
        for plist in sorted(LAUNCH_AGENTS.glob("*.plist")):
            # plutil avoids depending on the interpreter's XML parser.
            code, output = run("plutil", "-convert", "json", "-o", "-", str(plist))
            try:
                data = json.loads(output) if code == 0 else None
            except ValueError:
                data = None
            if not isinstance(data, dict):
                continue
            label = data.get("Label", plist.stem)
            program = data.get("Program") or (data.get("ProgramArguments") or [""])[0]
            jobs.append({
                "label": label,
                "plist": str(plist),
                "plist_target": str(plist.resolve()) if plist.is_symlink() else "",
                "program": program,
                "text": json.dumps(data, default=str),
                "continuous": bool(data.get("KeepAlive")) and not (
                    data.get("StartCalendarInterval") or data.get("StartInterval")
                ),
                "loaded": label in loaded,
                "pid": loaded.get(label, {}).get("pid"),
                "last_exit": loaded.get(label, {}).get("last_exit"),
                "process_type": data.get("ProcessType"),
            })
        return jobs

    @staticmethod
    def _backup_sources() -> set[str]:
        try:
            record = json.loads(BACKUP_RECORD.read_text())
        except (OSError, ValueError):
            return set()
        if record.get("status") != "completed":
            return set()
        return set(record.get("sources") or [])

    def ancestors(self, pid: int) -> list[int]:
        chain, seen = [], set()
        while pid and pid not in seen:
            seen.add(pid)
            chain.append(pid)
            pid = self.parents.get(pid, 0)
        return chain


def application_directories() -> list[Path]:
    if not APPLICATIONS_ROOT.is_dir():
        return []
    return [path for path in sorted(APPLICATIONS_ROOT.iterdir()) if path.is_dir() and not path.name.startswith(".")]


def resolve_application(argument: str | None) -> Path:
    if argument:
        candidate = Path(argument).expanduser()
        if not candidate.is_absolute():
            candidate = APPLICATIONS_ROOT / argument if not candidate.exists() else candidate.resolve()
    else:
        candidate = Path.cwd()
    candidate = candidate.resolve()
    for directory in application_directories():
        if inside(candidate, directory):
            return directory
    raise ValueError(f"Not a personal application under {APPLICATIONS_ROOT}: {argument or candidate}")


def check_repository(report: ApplicationReport, directory: Path) -> None:
    if not (directory / ".git").exists():
        report.add("repository", "FAIL", "not a git repository")
        return
    code, remote = run("git", "-C", str(directory), "remote", "get-url", "origin")
    if code or not remote:
        report.add("repository", "FAIL", "no origin remote")
        return
    match = re.search(r"github\.com[:/]([^/]+/[^/.]+?)(?:\.git)?$", remote)
    if not match:
        report.add("repository", "FAIL", f"origin is not a GitHub repository: {remote}")
        return
    slug = match.group(1)
    code, visibility = run("gh", "repo", "view", slug, "--json", "isPrivate", "-q", ".isPrivate", timeout=20)
    code_upstream, _ = run("git", "-C", str(directory), "rev-parse", "--abbrev-ref", "@{u}")
    unpushed = run("git", "-C", str(directory), "rev-list", "--count", "@{u}..HEAD")[1] if code_upstream == 0 else ""
    dirty = [line for line in run("git", "-C", str(directory), "status", "--porcelain")[1].splitlines() if line]
    problems = []
    if code:
        report.add("repository", "WARN", f"could not read visibility of {slug} from GitHub")
    elif visibility != "true":
        problems.append(f"{slug} is public")
    if code_upstream:
        problems.append("the branch has no upstream")
    elif unpushed and unpushed != "0":
        problems.append(f"{unpushed} commits not pushed")
    if problems:
        report.add("repository", "FAIL", "; ".join(problems))
    else:
        detail = f"private {slug}, pushed"
        if dirty:
            report.add("repository", "WARN", f"{detail}; {len(dirty)} uncommitted changes")
        else:
            report.add("repository", "PASS", detail)


def application_roots(directory: Path) -> list[Path]:
    """The repository and the application's runtime data directory, from which some apps run releases."""
    return [directory, STATE_ROOT / directory.name]


def application_jobs(state: MachineState, directory: Path) -> list[dict]:
    roots = application_roots(directory)
    patterns = [re.compile(re.escape(str(root)) + r"(?:[/\"'\s]|$)") for root in roots]
    selected = []
    for job in state.jobs:
        if any(inside(job["plist_target"], root) for root in roots) or any(p.search(job["text"]) for p in patterns):
            selected.append(job)
        elif job["pid"] and any(  # for example an app bundle whose child process runs from the repository
            job["pid"] in state.ancestors(pid) and any(str(root) + "/" in command for root in roots)
            for pid, command in state.commands.items()
        ):
            selected.append(job)
    return selected


def application_listeners(state: MachineState, directory: Path, jobs: list[dict]) -> list[dict]:
    job_pids = {job["pid"] for job in jobs if job["pid"]}
    roots = application_roots(directory)
    selected = []
    for record in state.listeners:
        command = state.commands.get(record["pid"], "")
        if (any(inside(record["cwd"], root) or str(root) + "/" in command for root in roots)
                or job_pids & set(state.ancestors(record["pid"]))):
            if record["port"] != DIRECTORY_SERVICE_PORT:
                selected.append(record)
    return selected


def check_service(report: ApplicationReport, state: MachineState, directory: Path,
                  jobs: list[dict], listeners: list[dict]) -> None:
    if not jobs and not listeners:
        report.add("service", "SKIP", "no server or scheduled job")
        return
    problems, warnings, notes = [], [], []
    job_by_pid = {job["pid"]: job for job in jobs if job["pid"]}
    for record in listeners:
        chain = state.ancestors(record["pid"])
        owner = next((job_by_pid[pid] for pid in chain if pid in job_by_pid), None)
        agent = next((pid for pid in chain[1:] if AGENT_PROCESS_PATTERN.search(state.commands.get(pid, ""))), None)
        if owner:
            notes.append(f"{owner['label']} runs port {record['port']}")
            if owner.get("process_type") == "Background":
                warnings.append(f"{owner['label']} serves port {record['port']} as a Background job, which macOS slows; "
                                "set ProcessType to Interactive")
        elif agent:
            warnings.append(f"port {record['port']} (pid {record['pid']}) was started by an agent session (pid {agent}); "
                            "stop it before finishing")
        else:
            problems.append(f"port {record['port']} (pid {record['pid']}) is not run by a LaunchAgent")
    for job in jobs:
        if not job["loaded"]:
            problems.append(f"{job['label']} is installed but not loaded")
        elif job["continuous"] and not job["pid"]:
            problems.append(f"{job['label']} is not running (last exit {job['last_exit']})")
        elif not job["continuous"] and job["last_exit"] not in ("0", None, "-"):
            warnings.append(f"{job['label']} last exited {job['last_exit']}")
        if not inside(job["plist_target"], directory) and not definition_in_repository(directory, job["label"]):
            warnings.append(f"{job['label']} definition is not in the repository")
    if problems:
        report.add("service", "FAIL", "; ".join(problems + warnings))
    elif warnings:
        report.add("service", "WARN", "; ".join(warnings + notes))
    else:
        report.add("service", "PASS", "; ".join(notes) or ", ".join(job["label"] for job in jobs) + " loaded")


def definition_in_repository(directory: Path, label: str) -> bool:
    """True when a tracked file other than documentation names the job (a plist, template or generator)."""
    code, output = run("git", "-C", str(directory), "grep", "-l", "-F", "-e", label, "--", ":(exclude)*.md")
    if code == 0 and output:
        return True
    for path in walk(directory, depth=3):
        if path.suffix in (".plist", ".template") or "launchd" in path.parts:
            try:
                if label in path.read_text(errors="ignore"):
                    return True
            except OSError:
                continue
    return False


def walk(directory: Path, depth: int):
    for root, dirnames, filenames in os.walk(directory):
        relative = Path(root).relative_to(directory)
        dirnames[:] = [name for name in dirnames if name not in SEARCH_EXCLUDED and len(relative.parts) < depth]
        for filename in filenames:
            yield Path(root) / filename


def check_runtime(report: ApplicationReport, state: MachineState, directory: Path,
                  jobs: list[dict], listeners: list[dict]) -> None:
    problems = []
    programs = {job["label"]: job["program"] for job in jobs}
    for record in listeners:
        programs[f"port {record['port']}"] = state.commands.get(record["pid"], "").split(" ")[0]
    for owner, program in programs.items():
        if program.startswith(SYSTEM_PYTHON_PREFIXES):
            problems.append(f"{owner} runs macOS's built-in Python ({program})")
    for path in walk(directory, depth=2):
        if path.name not in LOCKFILES:
            continue
        if path.name == "package.json":
            try:
                manifest = json.loads(path.read_text())
            except (OSError, ValueError):
                manifest = {}
            if not (manifest.get("dependencies") or manifest.get("devDependencies")):
                continue
        if not any((path.parent / lock).exists() for lock in LOCKFILES[path.name]):
            problems.append(f"{path.relative_to(directory)} has no lockfile")
    if problems:
        report.add("runtime", "FAIL", "; ".join(problems))
    else:
        report.add("runtime", "PASS", "dependencies locked; no built-in Python")


def probe(port: int) -> int | None:
    context = ssl._create_unverified_context()
    for scheme in ("http", "https"):
        request = urllib.request.Request(f"{scheme}://127.0.0.1:{port}/", method="GET")
        try:
            with urllib.request.urlopen(request, timeout=4, context=context if scheme == "https" else None) as response:
                return response.status
        except urllib.error.HTTPError as error:
            return error.code
        except (urllib.error.URLError, OSError, ValueError):
            continue
    return None


def check_health(report: ApplicationReport, listeners: list[dict]) -> None:
    if not listeners:
        report.add("health", "SKIP", "no listening port")
        return
    problems, notes = [], []
    for record in sorted(listeners, key=lambda item: item["port"]):
        status = probe(record["port"])
        if status is None or status >= 500:
            problems.append(f"port {record['port']} {'does not answer HTTP' if status is None else f'returns {status}'}")
        else:
            notes.append(f"port {record['port']} answers {status}")
    report.add("health", "FAIL" if problems else "PASS", "; ".join(problems + notes))


def route_port(state: MachineState, url: str) -> int | None:
    wanted = url.rstrip("/")
    for route in state.routes:
        if route["url"].rstrip("/") == wanted:
            target = parse_loopback_target(route.get("upstream") or "")
            return target[1] if target else None
    return None


def check_launcher(report: ApplicationReport, state: MachineState, directory: Path, listeners: list[dict]) -> None:
    ports = {record["port"] for record in listeners}
    linked: dict[str, str] = {}
    problems = []
    for identifier, entry in state.registry["applications"].items():
        claims = (
            entry.get("repository") == str(directory)
            or inside(entry.get("source_path"), directory)
            or identifier == directory.name
        )
        port = entry.get("port")
        if port is None and entry.get("url"):
            port = route_port(state, entry["url"])
        if entry.get("kind") == "hosted_static":
            if claims:
                linked[identifier] = "published page"
            continue
        if port in ports:
            linked[identifier] = f"registered, port {port}"
        elif claims:
            owner = next((record for record in state.listeners if record["port"] == port), None)
            where = f"served by {owner['cwd'] or 'pid ' + str(owner['pid'])}" if owner else "nothing listening"
            problems.append(f"registration {identifier} points at port {port}, {where}")
    for route in state.routes:
        target = parse_loopback_target(route.get("upstream") or "")
        if target and target[1] in ports:
            linked.setdefault(route["id"], f"tailnet route {route['path_display']}")
    report.launcher_ids = sorted(linked)
    preferences = state.registry.get("preferences", {})
    opened = [preferences.get(identifier, {}).get("last_opened_at") for identifier in linked]
    report.last_opened_at = max((value for value in opened if value), default=None)
    report.open_count = sum(int(preferences.get(identifier, {}).get("open_count") or 0) for identifier in linked)
    if not ports and not linked:
        report.add("launcher", "SKIP", "no web interface")
    elif problems:
        report.add("launcher", "FAIL", "; ".join(problems))
    elif not linked:
        report.add("launcher", "FAIL", f"ports {', '.join(map(str, sorted(ports)))} are not listed in the launcher")
    else:
        report.add("launcher", "PASS", "; ".join(f"{key} ({value})" for key, value in sorted(linked.items())))


def runtime_data_in_repository(directory: Path) -> list[str]:
    code, output = run("git", "-C", str(directory), "ls-files", "--others", "--ignored", "--exclude-standard", "--directory")
    if code:
        return []
    found = []
    for line in output.splitlines():
        parts = [part for part in line.rstrip("/").split("/") if part]
        if not parts or any(part in REPRODUCIBLE_COMPONENTS or part.startswith("dist") for part in parts):
            continue
        if parts[-1].endswith(DISPOSABLE_SUFFIXES):
            continue
        if line.endswith("/"):
            if any(part in DATA_DIRECTORY_NAMES for part in parts) or contains_data(directory / line):
                found.append(line)
        elif parts[-1].endswith(DATA_SUFFIXES) or any(part in DATA_DIRECTORY_NAMES for part in parts):
            found.append(line)
    return found


def check_feedback(report: ApplicationReport, state: MachineState, directory: Path) -> None:
    """Hosted/proxied apps inherit capture; direct/native apps must integrate it."""
    entries = [state.registry["applications"].get(identifier, {}) for identifier in report.launcher_ids]
    automatic = any(entry.get("kind") in ("hosted_static", "proxied_service") for entry in entries)
    direct = any(entry.get("kind") not in ("hosted_static", "proxied_service") for entry in entries)
    # Search tracked source only: a built artifact or copied SDK is not an integration.
    code, matches = run("git", "-C", str(directory), "grep", "-l", "-E",
                        r"sdk/feedback\.js|/feedback\?application=", "--", "*.html", "*.py", "*.swift", "*.js", "*.mjs", "*.ts", "*.tsx")
    sources = [path for path in matches.splitlines() if not any(
        part in ("tests", "test", "fixtures", "__tests__") or part.startswith("test_")
        for part in Path(path).parts)]
    if code == 0 and sources:
        report.add("feedback", "PASS", "shared feedback entry in application source")
    elif automatic and not direct:
        report.add("feedback", "PASS", "shared feedback is attached by the application host")
    else:
        report.add("feedback", "FAIL", "add the shared Feedback entry (web SDK or native menu link); see personal-applications skill")


def contains_data(path: Path, limit: int = 2000) -> bool:
    for count, file in enumerate(walk(path, depth=6)):
        if count >= limit:
            return False
        if file.name.endswith(DATA_SUFFIXES):
            return True
    return False


def check_data(report: ApplicationReport, state: MachineState, directory: Path) -> None:
    in_repository = runtime_data_in_repository(directory)
    state_directory = STATE_ROOT / directory.name
    notes = []
    if state_directory.is_dir():
        if str(state_directory) in state.backup_sources:
            notes.append(f"~/.local/state/{directory.name} is in the last completed backup")
        else:
            report.add("data", "WARN" if not in_repository else "FAIL",
                       f"~/.local/state/{directory.name} is not yet in a completed backup"
                       + (f"; runtime data inside the repository: {summarize(in_repository)}" if in_repository else ""))
            return
    if in_repository:
        report.add("data", "FAIL", f"runtime data inside the repository is not backed up: {summarize(in_repository)}")
    else:
        report.add("data", "PASS", "; ".join(notes) or "no runtime data found")


def summarize(paths: list[str], limit: int = 4) -> str:
    shown = ", ".join(paths[:limit])
    return shown + (f" (+{len(paths) - limit} more)" if len(paths) > limit else "")


def check_application(directory: Path, state: MachineState, *, require_interfaces: bool = False) -> ApplicationReport:
    report = ApplicationReport(name=directory.name, path=str(directory))
    jobs = application_jobs(state, directory)
    listeners = application_listeners(state, directory, jobs)
    report.ports = sorted({record["port"] for record in listeners})
    check_repository(report, directory)
    check_service(report, state, directory, jobs, listeners)
    check_runtime(report, state, directory, jobs, listeners)
    check_health(report, listeners)
    check_launcher(report, state, directory, listeners)
    check_feedback(report, state, directory)
    check_data(report, state, directory)
    if require_interfaces or (directory / "interfaces.json").is_file():
        from application_interfaces import check_interfaces
        check_interfaces(report, directory, installed=require_interfaces)
    exceptions, problem = recorded_exceptions(directory)
    report.apply_exceptions(exceptions)
    if problem:
        report.add("exceptions", "WARN", problem)
    return report


def recorded_exceptions(directory: Path) -> tuple[dict[str, str], str | None]:
    """Read [exceptions] from application.toml: check name -> the reason the rule does not apply."""
    path = directory / EXCEPTIONS_FILE
    if not path.is_file():
        return {}, None
    try:
        import tomllib
    except ImportError:
        return {}, f"{EXCEPTIONS_FILE} needs Python 3.11 or later to read"
    try:
        exceptions = tomllib.loads(path.read_text()).get("exceptions", {})
    except (OSError, ValueError) as error:
        return {}, f"{EXCEPTIONS_FILE} cannot be read: {error}"
    if not isinstance(exceptions, dict):
        return {}, f"{EXCEPTIONS_FILE} [exceptions] must be a table of check names"
    valid = {name: reason for name, reason in exceptions.items()
             if name in CHECK_NAMES and isinstance(reason, str) and reason.strip()}
    invalid = sorted(set(exceptions) - set(valid))
    problem = (f"{EXCEPTIONS_FILE} ignores {', '.join(invalid)}: each key must be one of "
               f"{', '.join(CHECK_NAMES)} with a written reason") if invalid else None
    return valid, problem


def check_applications(arguments: list[str] | None = None, *, every: bool = False, require_interfaces: bool = False) -> list[ApplicationReport]:
    if every:
        directories = application_directories()
    else:
        directories = [resolve_application(argument) for argument in (arguments or [None])]
    state = MachineState()
    return [check_application(directory, state, require_interfaces=require_interfaces) for directory in directories]


def format_report(report: ApplicationReport) -> str:
    lines = [f"{report.name}  {report.status}"]
    for finding in report.checks:
        lines.append(f"  {finding.status:6}  {finding.name:10}  {finding.detail}")
    if report.last_opened_at:
        lines.append(f"        usage       opened {report.open_count} times, last {report.last_opened_at[:10]}")
    return "\n".join(lines)


def report_dictionary(report: ApplicationReport) -> dict:
    return asdict(report)
