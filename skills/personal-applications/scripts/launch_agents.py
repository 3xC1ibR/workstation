#!/usr/bin/env python3
"""Inventory and control of the user's macOS LaunchAgents.

Every inventory reads live state: the property lists in ~/Library/LaunchAgents
and `launchctl print gui/<uid>/<label>` for each job. Nothing is cached between
requests except parsed source files, which are keyed by modification time.

Control is limited to the jobs discovered in the LaunchAgents directory and to
four verbs (run, restart, stop, resume). Core services (this directory and
Status) cannot be stopped from a browser; they can only be restarted.

All commands go through an injectable runner so tests never touch launchd.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import threading
from typing import Callable

LAUNCH_AGENTS_DIRECTORY = Path.home() / "Library" / "LaunchAgents"
PROJECTS_ROOT = Path("/opt/projects")
APPLICATIONS_ROOT = PROJECTS_ROOT / "apps"
STATE_ROOT = Path.home() / ".local" / "state"

SELF_LABEL = "com.workstation.personal-applications"
PROTECTED_LABELS = frozenset({SELF_LABEL, "com.workstation.status"})
USER_LABEL_PREFIXES = (
    "local.",
    "com.rquinonez.",
    "com.ronnie.",
    "com.workstation.",
    "com.agent-os.",
    "com.holdco.",
)
THIRD_PARTY_LABEL_PREFIXES = ("com.google.", "homebrew.mxcl.", "sh.brew.", "com.apple.", "com.microsoft.")
# Prefixes removed from a label to form its display name, longest first.
DISPLAY_PREFIXES = tuple(sorted(USER_LABEL_PREFIXES + ("net.tailffa31c.",), key=len, reverse=True))
# Words a display name keeps in their conventional capitalization.
DISPLAY_WORDS = {"crt": "CRT", "qa": "QA", "bfcm": "BFCM", "irs": "IRS", "ipad": "iPad", "llm": "LLM",
                 "api": "API", "ui": "UI", "pdf": "PDF", "tv": "TV", "ios": "iOS", "macos": "macOS"}
LABEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@+-]{0,200}$")
ACTIONS = ("run", "restart", "stop", "resume")
COMMAND_TIMEOUT_SECONDS = 15
INSPECTION_WORKERS = 12

WEEKDAY_NAMES = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MONTH_NAMES = ("", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

# Language model configuration signals.
MODEL_VARIABLE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*_(MODEL|PROVIDER|LLM|CLIENT)$")
MODEL_VARIABLE_SUFFIXES = {"model", "provider", "llm", "client"}
GENERIC_VARIABLE_TOKENS = {"default", "llm", "ai"}
CREDENTIAL_VARIABLES = {
    "ANTHROPIC_API_KEY": "anthropic",
    "OPENAI_API_KEY": "openai",
    "GEMINI_API_KEY": "gemini",
    "GOOGLE_API_KEY": "google",
    "OPENROUTER_API_KEY": "openrouter",
    "MISTRAL_API_KEY": "mistral",
    "GROQ_API_KEY": "groq",
}
MODEL_ARGUMENT_FLAGS = ("--model", "--provider", "--client", "--llm")
AGENT_PROGRAMS = {"claude", "codex", "gemini", "ollama", "llm", "agy", "kimi", "aider"}
SOURCE_SUFFIXES = (".py", ".js", ".mjs", ".ts", ".sh", ".zsh")
SOURCE_EXCLUDED = {
    "node_modules", ".venv", "venv", ".git", ".worktrees", "dist", "build", "__pycache__",
    "tests", "test", "__tests__", "fixtures", ".pytest_cache", "site-packages",
}
SOURCE_MAX_DEPTH = 5
SOURCE_MAX_FILES = 3000
SOURCE_MAX_BYTES = 512 * 1024
SOURCE_DEFAULT_PATTERNS = (
    # os.environ.get("NAME_MODEL", "value") and os.getenv("NAME_MODEL", "value")
    re.compile(r"""(?:environ\.get|getenv)\(\s*["']([A-Z][A-Z0-9_]*)["']\s*,\s*["']([^"'\n]{1,80})["']"""),
    # process.env.NAME_MODEL ?? "value" and process.env.NAME_MODEL || "value"
    re.compile(r"""process\.env\.([A-Z][A-Z0-9_]*)\s*(?:\?\?|\|\|)\s*["'`]([^"'`\n]{1,80})["'`]"""),
    # ${NAME_MODEL:-value} in shell scripts
    re.compile(r"""\$\{([A-Z][A-Z0-9_]*):-([^}\s"']{1,80})\}"""),
)


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str = ""


CommandRunner = Callable[[list[str]], CommandResult]


def execute_command(arguments: list[str]) -> CommandResult:
    """Run a command without a shell and return its exit status and output."""
    try:
        completed = subprocess.run(
            arguments,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=COMMAND_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return CommandResult(1, "", str(error))
    return CommandResult(completed.returncode, completed.stdout, completed.stderr)


def launch_detached(arguments: list[str]) -> None:
    """Start a command in its own session so it outlives the calling service."""
    subprocess.Popen(
        arguments,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def read_property_list(path: Path) -> dict | None:
    """Parse a property list with plistlib, or with plutil when the interpreter's XML parser is unusable.

    Some Homebrew Python builds ship a pyexpat that cannot load against the system libexpat;
    plutil keeps the inventory working there, as it does for application_check.
    """
    try:
        import plistlib
    except ImportError:
        plistlib = None
    if plistlib is not None:
        try:
            with path.open("rb") as handle:
                value = plistlib.load(handle)
        except (OSError, plistlib.InvalidFileException, ValueError, OverflowError):
            return None
        return value if isinstance(value, dict) else None
    try:
        completed = subprocess.run(["plutil", "-convert", "json", "-o", "-", str(path)], stdin=subprocess.DEVNULL,
                                   capture_output=True, text=True, timeout=COMMAND_TIMEOUT_SECONDS)
        value = json.loads(completed.stdout) if completed.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return value if isinstance(value, dict) else None


class ControlError(Exception):
    """A control request that cannot be carried out; status is the HTTP status to report."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


# --- Property list interpretation -------------------------------------------------------------


def display_name(label: str) -> str:
    """Human-readable name: the label without its owner prefix, with separators as spaces."""
    name = label
    for prefix in DISPLAY_PREFIXES:
        if label.startswith(prefix) and len(label) > len(prefix):
            name = label[len(prefix):]
            break
    words = [DISPLAY_WORDS.get(word.lower(), word) for word in re.split(r"[._-]+", name) if word]
    if not words:
        return label
    if words[0] == words[0].lower():
        words[0] = words[0][:1].upper() + words[0][1:]
    return " ".join(words)


def calendar_entries(value) -> list[dict]:
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [entry for entry in value if isinstance(entry, dict)]
    return []


def describe_calendar(entries: list[dict]) -> str:
    """Describe StartCalendarInterval entries, grouping entries that share their day fields."""
    groups: dict[tuple, list[dict]] = {}
    for entry in entries:
        groups.setdefault((entry.get("Month"), entry.get("Day")), []).append(entry)
    phrases = []
    for (month, day), members in groups.items():
        # Within one day pattern, gather weekdays that share the same clock times.
        by_clock: dict[tuple, set[int] | None] = {}
        for entry in members:
            clock = (entry.get("Hour"), entry.get("Minute"))
            weekday = entry.get("Weekday")
            if weekday is None:
                by_clock[clock] = None  # Every day at this time includes any single weekday.
            elif clock not in by_clock:
                by_clock[clock] = {int(weekday) % 7}
            elif by_clock[clock] is not None:
                by_clock[clock].add(int(weekday) % 7)
        by_days: dict[tuple | None, list[tuple]] = {}
        for clock, weekdays in by_clock.items():
            key = tuple(sorted(weekdays)) if weekdays is not None else None
            by_days.setdefault(key, []).append(clock)
        for weekdays, clocks in by_days.items():
            phrases.append(describe_calendar_group(month, day, weekdays, clocks))
    return "; ".join(phrases) or "Scheduled"


def describe_calendar_group(month, day, weekdays: tuple | None, clocks: list[tuple]) -> str:
    if weekdays == (1, 2, 3, 4, 5):
        days = "Weekdays"
    elif weekdays == (0, 6):
        days = "Weekends"
    elif weekdays:
        days = ", ".join(WEEKDAY_NAMES[number] for number in weekdays)
    elif day is not None and month is not None:
        days = f"Yearly on {MONTH_NAMES[int(month)]} {int(day)}"
    elif day is not None:
        days = f"Monthly on day {int(day)}"
    elif month is not None:
        days = f"Daily in {MONTH_NAMES[int(month)]}"
    else:
        days = "Daily"
    hourly = sorted(int(minute or 0) for hour, minute in clocks if hour is None and minute is not None)
    timed = sorted((int(hour), int(minute or 0)) for hour, minute in clocks if hour is not None)
    every_minute = any(hour is None and minute is None for hour, minute in clocks)
    parts = []
    if timed:
        parts.append(f"{days} at " + ", ".join(f"{hour:02d}:{minute:02d}" for hour, minute in timed))
    if hourly:
        minutes = ", ".join(f":{minute:02d}" for minute in hourly)
        parts.append(f"Hourly at {minutes}" if days == "Daily" else f"{days}, hourly at {minutes}")
    if every_minute:
        parts.append("Every minute" if days == "Daily" else f"{days}, every minute")
    return "; ".join(parts)


def describe_interval(seconds: int) -> str:
    seconds = int(seconds)
    if seconds <= 0:
        return "On demand"
    if seconds % 86400 == 0:
        days = seconds // 86400
        return "Every day" if days == 1 else f"Every {days} days"
    if seconds % 3600 == 0:
        hours = seconds // 3600
        return "Every hour" if hours == 1 else f"Every {hours} h"
    if seconds > 3600:
        return f"Every {seconds // 3600} h {seconds % 3600 // 60} min"
    if seconds % 60 == 0:
        minutes = seconds // 60
        return "Every minute" if minutes == 1 else f"Every {minutes} min"
    return f"Every {seconds} s"


def job_kind(definition: dict) -> str:
    """daemon (kept alive), scheduled (calendar or interval) or on_demand."""
    if definition.get("StartCalendarInterval") or definition.get("StartInterval"):
        return "scheduled"
    if definition.get("KeepAlive"):
        return "daemon"
    return "on_demand"


def describe_cadence(definition: dict) -> str:
    calendar = calendar_entries(definition.get("StartCalendarInterval"))
    phrases = []
    if calendar:
        phrases.append(describe_calendar(calendar))
    if definition.get("StartInterval"):
        phrases.append(describe_interval(definition["StartInterval"]))
    if phrases:
        return "; ".join(phrases)
    keep_alive = definition.get("KeepAlive")
    if keep_alive is True:
        return "Always on"
    if isinstance(keep_alive, dict) and keep_alive:
        if keep_alive.get("SuccessfulExit") is False:
            return "Restarts on failure"
        return "Kept alive on condition"
    if definition.get("WatchPaths") or definition.get("QueueDirectories"):
        return "On file change"
    if definition.get("RunAtLoad"):
        return "At login"
    return "On demand"


def job_arguments(definition: dict) -> list[str]:
    arguments = definition.get("ProgramArguments")
    if isinstance(arguments, list) and arguments:
        return [str(argument) for argument in arguments]
    program = definition.get("Program")
    return [str(program)] if program else []


def label_ownership(label: str, definition: dict) -> str:
    """'user' for the user's own jobs, 'third_party' for vendor updaters and package-manager services."""
    if label.startswith(USER_LABEL_PREFIXES):
        return "user"
    if label.startswith(THIRD_PARTY_LABEL_PREFIXES):
        return "third_party"
    text = " ".join(job_arguments(definition) + [str(definition.get("WorkingDirectory") or "")])
    if str(PROJECTS_ROOT) + "/" in text or str(STATE_ROOT) + "/" in text:
        return "user"
    return "third_party"


def repository_root(path: Path) -> Path | None:
    """The git repository under /opt/projects that contains path, or its project directory."""
    try:
        relative = path.relative_to(PROJECTS_ROOT)
    except ValueError:
        return None
    if not relative.parts:
        return None
    candidate = path
    while candidate != PROJECTS_ROOT and candidate != candidate.parent:
        if (candidate / ".git").exists():
            return candidate
        candidate = candidate.parent
    top = PROJECTS_ROOT / relative.parts[0]
    if relative.parts[0] in ("apps", "skills", "holdco", "experiments") and len(relative.parts) > 1:
        top = top / relative.parts[1]
    return top


EMBEDDED_PATH_PATTERN = re.compile(r"""(/[^\s"';&|()<>]+)""")


def referenced_paths(definition: dict, plist_target: str) -> list[str]:
    """Absolute paths the job names, including paths inside shell command strings."""
    values = [plist_target, str(definition.get("WorkingDirectory") or "")] + job_arguments(definition)
    paths: list[str] = []
    for value in values:
        for match in EMBEDDED_PATH_PATTERN.finditer(value or ""):
            if match.group(1) not in paths:
                paths.append(match.group(1))
    return paths


def project_path(definition: dict, plist_target: str) -> str | None:
    candidates = referenced_paths(definition, plist_target)
    for value in candidates:
        root = repository_root(Path(value))
        if root is not None:
            return str(root)
    for value in candidates:
        if value.startswith(str(STATE_ROOT) + "/"):
            name = Path(value).relative_to(STATE_ROOT).parts[0]
            if (APPLICATIONS_ROOT / name).is_dir():
                return str(APPLICATIONS_ROOT / name)
    return None


# --- Live launchd state ------------------------------------------------------------------------

UNLOADED_STATE = {"loaded": False, "running": False, "pid": None, "runs": None,
                  "last_exit_code": None, "last_signal": None}


def parse_launchctl_print(output: str) -> dict:
    """Read the top-level fields of `launchctl print` output (nested blocks are ignored)."""
    fields: dict[str, str] = {}
    for line in output.splitlines():
        if not line.startswith("\t") or line.startswith("\t\t"):
            continue
        key, separator, value = line.strip().partition(" = ")
        if separator and key not in fields:
            fields[key] = value.strip()
    state: dict = {
        "loaded": True,
        "running": fields.get("state") == "running",
        "pid": None,
        "runs": None,
        "last_exit_code": None,
        "last_signal": fields.get("last terminating signal"),
    }
    if fields.get("pid", "").isdigit():
        state["pid"] = int(fields["pid"])
        state["running"] = True
    if fields.get("runs", "").isdigit():
        state["runs"] = int(fields["runs"])
    exit_text = fields.get("last exit code", "")
    if re.fullmatch(r"-?\d+", exit_text):
        state["last_exit_code"] = int(exit_text)
    return state


def classify_state(kind: str, live: dict) -> tuple[str, str]:
    """Return (state, human-readable state) from the job kind and its live launchd fields."""
    if not live.get("loaded"):
        return "stopped", "Stopped"
    if live.get("running"):
        return "running", f"Running · PID {live['pid']}" if live.get("pid") else "Running"
    exit_code = live.get("last_exit_code")
    if exit_code not in (None, 0):
        return "failed", f"Failed · exit {exit_code}"
    if kind == "daemon":
        signal = live.get("last_signal")
        return "failed", f"Not running · {signal}" if signal else "Not running"
    if kind == "scheduled":
        return "scheduled", "Scheduled"
    return "idle", "Idle"


# --- Language model configuration -------------------------------------------------------------


def label_tokens(label: str, arguments: list[str]) -> set[str]:
    words = re.split(r"[^a-z0-9]+", " ".join([label] + arguments[1:]).lower())
    return {word for word in words if word}


def variable_tokens(name: str) -> set[str]:
    tokens = [token for token in name.lower().split("_") if token]
    return {token for token in tokens if token not in MODEL_VARIABLE_SUFFIXES and token not in GENERIC_VARIABLE_TOKENS}


def safe_value(value: str) -> str:
    text = str(value).strip()
    return text if len(text) <= 80 else text[:77] + "..."


class SourceDefaults:
    """Model and provider defaults declared in application source, keyed by file modification time."""

    def __init__(self) -> None:
        self._files: dict[str, tuple[int, list[tuple[str, str]]]] = {}
        self._lock = threading.Lock()

    def declarations(self, root: str | None) -> list[dict]:
        if not root or not Path(root).is_dir():
            return []
        found: list[dict] = []
        for path in self._source_files(Path(root)):
            for name, value in self._file_declarations(path):
                found.append({"name": name, "value": value, "source": str(path.relative_to(root))})
        return found

    @staticmethod
    def _source_files(root: Path):
        count = 0
        for directory, directory_names, file_names in os.walk(root):
            relative = Path(directory).relative_to(root)
            directory_names[:] = sorted(
                name for name in directory_names
                if name not in SOURCE_EXCLUDED and not name.startswith(".") and len(relative.parts) < SOURCE_MAX_DEPTH
            )
            for file_name in sorted(file_names):
                if not file_name.endswith(SOURCE_SUFFIXES) or file_name.startswith("test_"):
                    continue
                count += 1
                if count > SOURCE_MAX_FILES:
                    return
                yield Path(directory) / file_name

    def _file_declarations(self, path: Path) -> list[tuple[str, str]]:
        try:
            status = path.stat()
        except OSError:
            return []
        key = str(path)
        with self._lock:
            cached = self._files.get(key)
        if cached and cached[0] == status.st_mtime_ns:
            return cached[1]
        declarations: list[tuple[str, str]] = []
        if status.st_size <= SOURCE_MAX_BYTES:
            try:
                text = path.read_text(errors="ignore")
            except OSError:
                text = ""
            for pattern in SOURCE_DEFAULT_PATTERNS:
                for match in pattern.finditer(text):
                    if MODEL_VARIABLE_PATTERN.match(match.group(1)):
                        declarations.append((match.group(1), safe_value(match.group(2))))
        with self._lock:
            self._files[key] = (status.st_mtime_ns, declarations)
        return declarations


def detect_language_model(label: str, definition: dict, project: str | None, sources: SourceDefaults) -> dict:
    """Report the language model configuration a job carries, with where each value comes from."""
    configurations: list[dict] = []
    seen: set[str] = set()
    environment = definition.get("EnvironmentVariables")
    environment = environment if isinstance(environment, dict) else {}
    arguments = job_arguments(definition)

    for name, value in environment.items():
        if MODEL_VARIABLE_PATTERN.match(str(name)) and str(value).strip():
            configurations.append({"name": name, "value": safe_value(value), "source": "LaunchAgent environment"})
            seen.add(name)
        elif name in CREDENTIAL_VARIABLES:
            # Never report a credential value; its presence identifies the provider.
            configurations.append({"name": name, "value": CREDENTIAL_VARIABLES[name], "source": "LaunchAgent credential"})
        elif Path(str(value)).name in AGENT_PROGRAMS and "/" in str(value):
            # An executable path for an agent command-line program (for example FILM_CODEX_EXECUTABLE).
            configurations.append({"name": name, "value": Path(str(value)).name, "source": "LaunchAgent environment"})
    for index, argument in enumerate(arguments):
        flag, equals, inline = argument.partition("=")
        if flag in MODEL_ARGUMENT_FLAGS:
            value = inline if equals else (arguments[index + 1] if index + 1 < len(arguments) else "")
            if value and not value.startswith("-"):
                configurations.append({"name": flag, "value": safe_value(value), "source": "program argument"})
    for argument in arguments[:2]:
        name = Path(argument).name
        if name in AGENT_PROGRAMS:
            configurations.append({"name": "program", "value": name, "source": "program"})

    tokens = label_tokens(label, arguments)
    for declaration in sources.declarations(project):
        name = declaration["name"]
        wanted = variable_tokens(name)
        if name in seen or not wanted or not wanted <= tokens:
            continue
        seen.add(name)
        configurations.append({
            "name": name,
            "value": declaration["value"],
            "source": f"default in {declaration['source']}",
        })

    def preference(item: dict) -> int:
        name = item["name"]
        if name.endswith("_MODEL") or name == "--model":
            return 0
        if name.endswith("_PROVIDER") or name == "--provider":
            return 1
        return 2

    primary = min(configurations, key=preference)["value"] if configurations else None
    return {"detected": bool(configurations), "summary": primary, "configurations": configurations}


# --- Inventory and control ---------------------------------------------------------------------


class LaunchAgentManager:
    """Discover, inspect and control the LaunchAgents in one user's LaunchAgents directory."""

    def __init__(
        self,
        *,
        directory: Path = LAUNCH_AGENTS_DIRECTORY,
        runner: CommandRunner | None = None,
        detached_launcher: Callable[[list[str]], None] | None = None,
        uid: int | None = None,
        self_label: str = SELF_LABEL,
        protected_labels: frozenset[str] = PROTECTED_LABELS,
        source_defaults: SourceDefaults | None = None,
    ) -> None:
        self.directory = Path(directory)
        self.runner = runner or execute_command
        self.detached_launcher = detached_launcher or launch_detached
        self.uid = os.getuid() if uid is None else uid
        self.self_label = self_label
        self.protected_labels = protected_labels
        self.sources = source_defaults or SourceDefaults()
        self._control_lock = threading.Lock()

    @property
    def domain(self) -> str:
        return f"gui/{self.uid}"

    def definitions(self) -> dict[str, tuple[Path, dict]]:
        """Label -> (property list path, parsed definition) for every readable property list."""
        found: dict[str, tuple[Path, dict]] = {}
        if not self.directory.is_dir():
            return found
        for path in sorted(self.directory.glob("*.plist")):
            definition = read_property_list(path)
            if definition is None:
                continue
            label = str(definition.get("Label") or path.stem)
            if LABEL_PATTERN.fullmatch(label):
                found.setdefault(label, (path, definition))
        return found

    def live_state(self, label: str) -> dict:
        result = self.runner(["launchctl", "print", f"{self.domain}/{label}"])
        if result.returncode != 0:
            return dict(UNLOADED_STATE)
        return parse_launchctl_print(result.stdout)

    def allowed_actions(self, label: str, ownership: str, live: dict) -> list[str]:
        if ownership != "user":
            return []
        if label in self.protected_labels:
            return ["restart"] if live.get("loaded") else ["resume"]
        if not live.get("loaded"):
            return ["run", "resume"]
        if live.get("running"):
            return ["restart", "stop"]
        return ["run", "stop"]

    def describe(self, label: str, path: Path, definition: dict, live: dict) -> dict:
        plist_target = str(path.resolve()) if path.is_symlink() else ""
        kind = job_kind(definition)
        state, state_label = classify_state(kind, live)
        ownership = label_ownership(label, definition)
        project = project_path(definition, plist_target)
        arguments = job_arguments(definition)
        language_model = (detect_language_model(label, definition, project, self.sources) if ownership == "user"
                          else {"detected": False, "summary": None, "configurations": []})
        return {
            "label": label,
            "name": display_name(label),
            "ownership": ownership,
            "protected": label in self.protected_labels,
            "kind": kind,
            "cadence": describe_cadence(definition),
            "state": state,
            "state_label": state_label,
            "pid": live.get("pid"),
            "runs": live.get("runs"),
            "last_exit_code": live.get("last_exit_code"),
            "last_signal": live.get("last_signal"),
            "loaded": bool(live.get("loaded")),
            "run_at_load": bool(definition.get("RunAtLoad")),
            "plist_path": str(path),
            "plist_target": plist_target,
            "program": arguments[0] if arguments else "",
            "arguments": arguments[1:],
            "working_directory": str(definition.get("WorkingDirectory") or ""),
            "log_path": str(definition.get("StandardErrorPath") or definition.get("StandardOutPath") or ""),
            "project_path": project,
            "language_model": language_model,
            "actions": self.allowed_actions(label, ownership, live),
        }

    def inventory(self) -> list[dict]:
        definitions = self.definitions()
        labels = list(definitions)
        with ThreadPoolExecutor(max_workers=INSPECTION_WORKERS) as pool:
            states = dict(zip(labels, pool.map(self.live_state, labels)))
        return [self.describe(label, *definitions[label], states[label]) for label in labels]

    def job(self, label: str) -> dict:
        definitions = self.definitions()
        if label not in definitions:
            raise ControlError(f"No LaunchAgent named {label} in {self.directory}.", 404)
        return self.describe(label, *definitions[label], self.live_state(label))

    def control(self, label: str, action: str) -> dict:
        """Carry out one action on a discovered user job and return its new state."""
        if not isinstance(label, str) or not LABEL_PATTERN.fullmatch(label):
            raise ControlError("Invalid LaunchAgent label.")
        if action not in ACTIONS:
            raise ControlError(f"Unsupported action; use one of {', '.join(ACTIONS)}.")
        with self._control_lock:
            definitions = self.definitions()
            if label not in definitions:
                raise ControlError(f"No LaunchAgent named {label} in {self.directory}.", 404)
            path, definition = definitions[label]
            if label_ownership(label, definition) != "user":
                raise ControlError(f"{label} belongs to third-party software and is read-only here.", 403)
            if label in self.protected_labels and action == "stop":
                raise ControlError(f"{label} is a protected core service and cannot be stopped from here.", 403)
            live = self.live_state(label)
            target = f"{self.domain}/{label}"

            if label == self.self_label and action in ("run", "restart") and live.get("loaded"):
                # Restarting this service ends the process answering the request, so the restart
                # runs detached, after the response has been sent.
                self.detached_launcher(["/bin/sh", "-c", f"sleep 1; exec launchctl kickstart -k {target}"])
                return {"label": label, "action": action, "deferred": True,
                        "job": self.describe(label, path, definition, live)}

            if action == "stop":
                if live.get("loaded"):
                    self._require(["launchctl", "bootout", target], "stop")
            elif action == "resume":
                if not live.get("loaded"):
                    self._require(["launchctl", "bootstrap", self.domain, str(path)], "resume")
            else:
                if not live.get("loaded"):
                    self._require(["launchctl", "bootstrap", self.domain, str(path)], "load")
                    live = self.live_state(label)
                if live.get("running") and action == "run" and job_kind(definition) == "daemon":
                    pass  # Already running; a run request does not interrupt a daemon.
                elif live.get("running"):
                    self._require(["launchctl", "kickstart", "-k", target], action)
                else:
                    self._require(["launchctl", "kickstart", target], action)
            return {"label": label, "action": action, "deferred": False,
                    "job": self.describe(label, path, definition, self.live_state(label))}

    def _require(self, arguments: list[str], verb: str) -> None:
        result = self.runner(arguments)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip().splitlines()
            message = detail[-1] if detail else f"exit status {result.returncode}"
            raise ControlError(f"Could not {verb} the job: {message}", 502)


def read_log_tail(path: str, limit: int = 40, max_bytes: int = 64 * 1024) -> list[str]:
    """The last lines of a job's log file, read from the end without loading the whole file."""
    if not path:
        return []
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - max_bytes))
            data = handle.read()
    except OSError:
        return []
    lines = data.decode("utf-8", errors="replace").splitlines()
    if size > max_bytes and lines:
        lines = lines[1:]
    return [line[:400] for line in lines[-limit:]]
