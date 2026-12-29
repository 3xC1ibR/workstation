#!/usr/bin/env python3
"""Record this Mac's disk capacity each day, apply retention policies, and archive old agent session logs.

    maintain_disk_capacity.py --dry-run            preview: remove, rotate, prune and upload nothing; write nothing
    maintain_disk_capacity.py --apply              the daily run of the com.rquinonez.disk-capacity LaunchAgent
    maintain_disk_capacity.py --apply --archive-logs    also archive session logs now, whether or not a week passed

An --apply run writes ~/.local/state/disk-capacity/latest.json, a dated copy in history/, and one line per
removed path in receipts/. Rook's watchdog reads latest.json. See docs/disk-capacity.md.

Run with /Users/walle/.pyenv/versions/3.12.7/bin/python3, never the system Python.
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.util
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import fnmatch
from functools import partial
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from apfs_private_size import PrivateSizeReader, container_space, container_volumes, measure_tree

GIB = 1024 ** 3
MIB = 1024 ** 2
DAY = 86400
SCHEMA_VERSION = 1
BUILD_FLOOR_BYTES = 30 * GIB                      # heavy agent builds refuse to start below this much free space
DOCKER_DISK_FILE_LIMIT_BYTES = 15 * GIB
DOCKER_PRUNE_INTERVAL_DAYS = 7
DOCKER_BUILD_CACHE_AGE = "168h"
PACKAGE_CACHE_PRUNE_INTERVAL_DAYS = 7
PACKAGE_CACHE_PRUNE_SECONDS = 300
LOG_ROTATION_THRESHOLD_BYTES = 50 * MIB
LOG_ROTATION_ARCHIVES = 2
LOG_ARCHIVE_AGE_DAYS = 14
LOG_ARCHIVE_INTERVAL_DAYS = 7
RELEASE_BACKUPS_RETAINED = 2
GROWTH_WINDOW_DAYS = 14
GROWTH_MINIMUM_SPAN_SECONDS = 20 * 3600
BASELINE_MAXIMUM_AGE_DAYS = 8
TOP_GROWER_COUNT = 10
# Growth of the Data volume that no measured directory explains: files macOS protects from this job, such as
# Photos, device backups, Messages and Mail.
UNMEASURED_DATA = "Data volume outside the directories this job may read"
MEASUREMENT_SECONDS = 40 * 60
HISTORY_RETAINED_DAYS = 400
REMOVED_PATHS_IN_RECORD = 50
ARCHIVE_BUCKET_ACCOUNT = "392424878485"
ARCHIVE_VERIFICATION = "downloaded_sha256_and_all_file_contents"
VERIFIED_ARCHIVE_STATES = ("verified_remote", "removing_local_contents", "archived")
ARCHIVE_RECORD_NAMES = ("ARCHIVE.md", "ARCHIVE.json", "FILE_INDEX.txt")
UUID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
COMMAND_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

# A background process that opens one of these shows the user a macOS privacy prompt, or is refused. They are
# never opened, listed or measured. Docker's disk file is the single exception and is read through
# docker_disk_file(), which never touches ~/Library/Group Containers.
HOME_PRIVACY_PROTECTED = ("Desktop", "Documents", "Downloads", "Pictures", "Movies", "Music", "Public", ".Trash")
LIBRARY_MEASURED = ("Caches", "Application Support", "Developer", "Logs")
LIBRARY_CHILDREN_PROTECTED = ("AddressBook", "CallHistoryDB", "CallHistoryTransactions", "CloudDocs",
                              "FileProvider", "Knowledge", "MobileSync")
# Names that belong to a live owner in a temporary directory: launchd and Tailscale sockets, terminal
# multiplexers, the coordination runtime, agent working trees, and lock and process identifier files.
TEMPORARY_PROTECTED_NAMES = ("com.apple.*", "*tailscale*", "tmux-*", "zellij*", "agent-coord*", "claude-*",
                             "ssh-*", ".X11-unix", "TemporaryItems", "*.sock", "*.socket", "*.pid",
                             "*lock*", "*Lock*")


@dataclass
class Configuration:
    """Every path the job reads or changes; tests substitute a temporary tree."""
    home: Path
    state: Path
    projects: Path
    shared_temporary: Path
    user_temporary: Path
    homebrew_logs: Path
    applications: tuple = ()                      # further whole trees to measure, such as /opt/homebrew
    interpreter: str = sys.executable
    archive_tool: Path = Path(__file__).resolve().parent / "archive_directory.py"
    archive_state: Path | None = None             # where archive_directory.py stages; default ~/.local/state/walle-archives

    @classmethod
    def default(cls):
        home = Path.home()
        try:
            user_temporary = Path(os.confstr(65537))            # _CS_DARWIN_USER_TEMP_DIR
        except (OSError, ValueError, TypeError):
            user_temporary = Path(os.environ.get("TMPDIR") or "/private/tmp")
        return cls(home=home, state=home / ".local/state/disk-capacity", projects=Path("/opt/projects"),
                   shared_temporary=Path("/private/tmp"), user_temporary=user_temporary,
                   homebrew_logs=Path("/opt/homebrew/var/log"),
                   applications=(Path("/opt/homebrew"), Path("/usr/local"), Path("/Applications"), Path("/Library"),
                                 Path("/private/var/db"), Path("/System/Library/AssetsV2")))

    @property
    def never_removed(self):
        """Trees no retention rule may remove, contain, or reach through."""
        return (self.home / "Library/Caches/ms-playwright",             # builds pinned by projects' browsers.json
                self.projects / "holdco",                              # live workers read and write their data here
                Path("/System/Volumes/Data/macOS Install Data"),       # protected by System Integrity Protection
                self.home / "Library/Group Containers", self.home / "Library/Containers")

    @property
    def docker_disk_file(self):
        return self.home / "Library/Containers/com.docker.docker/Data/vms/0/data/Docker.raw"

    @property
    def usage_ledger(self):
        return self.home / ".local/state/cockpit/daily-usage.sqlite3"

    @property
    def coordination_database(self):
        return self.home / ".local/state/agent-coord/state.sqlite3"

    @property
    def session_log_roots(self):
        """Archive member prefix -> the directory whose old session logs are archived."""
        return {"claude/projects": self.home / ".claude/projects", "codex/sessions": self.home / ".codex/sessions",
                "codex/archived_sessions": self.home / ".codex/archived_sessions"}


@dataclass(frozen=True)
class AgeRule:
    """Remove the top-level entries of `root` in which nothing changed for `maximum_age_days`."""
    name: str
    root: Path
    maximum_age_days: int
    protected_names: tuple = ()
    build_directory: bool = False                 # entries must not be repositories or tracked by the enclosing one
    names: tuple = ()                             # when given, only entries matching one of these are considered
    selected_by: Path | None = None               # the entries this link leads through are the installed version
    age_from_creation: bool = False               # contents share status changes with files outside the entry


def installed_names(rule):
    """Top-level names under the rule's root that its `selected_by` link passes through; None if unresolvable.

    Every step of the chain counts: Claude Code's link names a version that is itself a link into bundles/.
    """
    if rule.selected_by is None:
        return set()
    root, names, path = os.path.realpath(rule.root), set(), os.fspath(rule.selected_by)
    try:
        for _ in range(16):
            parent = os.path.realpath(os.path.dirname(path))
            located = os.path.join(parent, os.path.basename(path))
            if is_within(located, root) and located != root:
                names.add(os.path.relpath(located, root).split(os.sep, 1)[0])
            if not os.path.islink(located):
                return names if names and os.path.exists(located) else None
            path = os.path.join(parent, os.readlink(located))
    except OSError:
        pass
    return None


def signing_clone_rules(config):
    """Chromium browsers clone their whole bundle at launch and leave the clone behind when they do not quit.

    A clone's executables are hard links to the installed ones, so every later launch updates the status-change
    time inside every older clone. Age therefore counts from the creation of the clone's own directory.
    """
    parent = config.user_temporary.parent / "X"
    try:
        roots = sorted(path for path in parent.glob("*.code_sign_clone") if path.is_dir() and not path.is_symlink())
    except OSError:
        roots = []
    return tuple(AgeRule("browser_signing_clones", root, 1, names=("code_sign_clone.*",),
                         age_from_creation=True) for root in roots)


def age_rules(config):
    return (AgeRule("shared_temporary", config.shared_temporary, 3, TEMPORARY_PROTECTED_NAMES),
            AgeRule("user_temporary", config.user_temporary, 2, TEMPORARY_PROTECTED_NAMES),
            AgeRule("projects_temporary", config.projects / "tmp", 14),
            AgeRule("agent_coord_build", config.projects / "agent-coord/build", 30, build_directory=True),
            AgeRule("canvas_browser_verification", config.home / ".canvas-browser/verification", 7, build_directory=True),
            # Self-updating command-line tools leave replaced binaries and unfinished downloads, 0.2 to 0.6 GB each.
            AgeRule("superseded_tool_binaries", config.home / ".local/bin", 2,
                    names=(".muse-update.??????", ".muse-launcher.??????", ".muse-launcher.??????.headers", "agy.*.old")),
            AgeRule("superseded_claude_code", config.home / ".local/share/claude/versions", 7, names=("[0-9]*",),
                    selected_by=config.home / ".local/bin/claude"),
            AgeRule("browser_installer_cache",
                    config.home / "Library/Application Support/Google/GoogleUpdater/crx_cache", 2, names=("?" * 64,)),
            *signing_clone_rules(config))


def iso(moment):
    return datetime.fromtimestamp(moment, timezone.utc).astimezone().isoformat(timespec="seconds")


def parse_iso(value):
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return (moment if moment.tzinfo else moment.astimezone()).timestamp()


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def write_json(path, value):
    """Replace the file in one step, so a reader never sees a partial record."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name(path.name + ".pending")
    with open(pending, "w", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(pending, path)


def command_environment():
    return {**os.environ, "PATH": COMMAND_PATH + os.pathsep + os.environ.get("PATH", "")}


def is_within(path, ancestor):
    path, ancestor = os.path.abspath(path), os.path.abspath(ancestor)
    return path == ancestor or path.startswith(ancestor.rstrip("/") + "/")


def privacy_protected(path, home):
    """True for a path under the home directory that a background process must not open."""
    try:
        parts = Path(os.path.abspath(path)).relative_to(os.path.abspath(home)).parts
    except ValueError:
        return False
    if not parts:
        return False
    if parts[0] in HOME_PRIVACY_PROTECTED:
        return True
    if parts[0] != "Library" or len(parts) == 1:
        return False
    if parts[1] not in LIBRARY_MEASURED:
        return True
    return len(parts) >= 3 and (parts[2].startswith("com.apple.") or parts[2] in LIBRARY_CHILDREN_PROTECTED)


# ---------------------------------------------------------------------------------------------------------
# Retention
# ---------------------------------------------------------------------------------------------------------

def read_open_paths(uid, run=subprocess.run):
    """Every path a process of this user holds open, or None when that cannot be determined.

    One lsof listing covers open files, sockets and working directories. Without it no temporary entry is
    removed: age alone does not prove that a process stopped using a file.
    """
    try:
        result = run(["/usr/sbin/lsof", "-n", "-P", "-u", str(uid), "-F", "n"], capture_output=True, text=True,
                     timeout=180, errors="replace")
    except (OSError, subprocess.SubprocessError):
        return None
    paths = {line[1:] for line in result.stdout.splitlines() if line.startswith("n/")}
    return paths or None                           # lsof exits 1 for unreadable processes yet still lists the rest


def names_in_use(root, open_paths):
    """Top-level names under `root` that hold an open path."""
    prefix = os.path.realpath(root).rstrip("/") + "/"
    return {path[len(prefix):].split("/", 1)[0] for path in open_paths if path.startswith(prefix)}


def removal_permitted(path, root, config):
    """A removal stays directly inside its rule's directory and away from every protected tree."""
    parent = os.path.realpath(os.path.dirname(os.path.abspath(path)))
    if parent != os.path.realpath(root):
        return False
    located = os.path.join(parent, os.path.basename(path))
    protected = [form for tree in config.never_removed for form in (os.path.abspath(tree), os.path.realpath(tree))]
    return not any(is_within(located, tree) or is_within(tree, located) for tree in protected)


def tracked_names(directory, run=subprocess.run):
    """Top-level names in `directory` that its repository tracks; None when that cannot be determined."""
    try:
        inside = run(["git", "-C", str(directory), "rev-parse", "--is-inside-work-tree"], capture_output=True,
                     text=True, timeout=30, env=command_environment())
        if inside.returncode != 0:
            return set()                           # not in a repository: nothing is tracked
        listed = run(["git", "-C", str(directory), "ls-files", "-z", "--", "."], capture_output=True, text=True,
                     timeout=120, check=True, env=command_environment())
    except (OSError, subprocess.SubprocessError):
        return None
    return {name.split("/", 1)[0] for name in listed.stdout.split("\0") if name}


def remove_entry(path):
    """Remove one entry without following links; a read-only directory is made writable and retried."""
    details = os.lstat(path)
    if not stat.S_ISDIR(details.st_mode):
        os.unlink(path)
        return

    def retry_writable(function, failed, error):
        if not isinstance(error, PermissionError):
            raise error
        os.chmod(os.path.dirname(failed), 0o700)
        if os.path.isdir(failed) and not os.path.islink(failed):
            os.chmod(failed, 0o700)
        function(failed)
    shutil.rmtree(path, onexc=retry_writable)


class Receipts:
    """One line per removed path, appended as it happens so an interrupted run still accounts for its removals."""
    def __init__(self, directory, now):
        self.path = Path(directory) / (datetime.fromtimestamp(now).strftime("%Y-%m-%d") + ".jsonl")

    def record(self, **fields):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": iso(time.time()), **fields}, sort_keys=True) + "\n")


def new_summary(rule, root, **fields):
    return {"rule": rule, "root": str(root), "status": "completed", "examined": 0, "retained": 0, "removed": 0,
            "removed_private_bytes": 0, "removed_allocated_bytes": 0, "removed_paths": [], "skipped": {},
            "errors": [], **fields}


def skip(summary, reason):
    summary["skipped"][reason] = summary["skipped"].get(reason, 0) + 1


def remove_candidate(summary, path, measurement, *, apply, receipts):
    """Remove (or, in a preview, count) one candidate and account for it."""
    if apply:
        try:
            remove_entry(path)
        except OSError as error:
            summary["errors"].append(f"{path}: {type(error).__name__}: {error}"[:300])
            return
        receipts.record(rule=summary["rule"], path=str(path), private_bytes=measurement.private_bytes,
                        allocated_bytes=measurement.allocated_bytes)
    summary["removed"] += 1
    summary["removed_private_bytes"] += measurement.private_bytes
    summary["removed_allocated_bytes"] += measurement.allocated_bytes
    if len(summary["removed_paths"]) < REMOVED_PATHS_IN_RECORD:
        summary["removed_paths"].append(str(path))


def apply_age_rule(rule, config, *, apply, now, open_paths, receipts, reader=None, uid=None, run=subprocess.run):
    summary = new_summary(rule.name, rule.root, maximum_age_days=rule.maximum_age_days)
    uid = os.getuid() if uid is None else uid
    root = Path(rule.root)
    if root.is_symlink() or not root.is_dir():
        summary["status"] = "root_absent"
        return summary
    if open_paths is None:
        summary["status"] = "skipped_open_file_listing_unavailable"
        return summary
    tracked = set()
    if rule.build_directory:
        tracked = tracked_names(root, run)
        if tracked is None:
            summary["status"] = "skipped_repository_state_unavailable"
            return summary
    installed = installed_names(rule)
    if installed is None:
        summary["status"] = "skipped_installed_version_unknown"
        return summary
    in_use, cutoff = names_in_use(root, open_paths), now - rule.maximum_age_days * DAY
    with os.scandir(root) as entries:
        listing = sorted((entry for entry in entries if not rule.names or any(
            fnmatch.fnmatchcase(entry.name, pattern) for pattern in rule.names)), key=lambda entry: entry.name)
    for entry in listing:
        summary["examined"] += 1
        try:
            details = entry.stat(follow_symlinks=False)
        except OSError:
            skip(summary, "unreadable")
            continue
        if details.st_uid != uid:
            skip(summary, "owned_by_another_user")
        elif any(fnmatch.fnmatchcase(entry.name, pattern) for pattern in rule.protected_names):
            skip(summary, "protected_name")
        elif not removal_permitted(entry.path, root, config):
            skip(summary, "protected_path")
        elif not (stat.S_ISDIR(details.st_mode) or stat.S_ISREG(details.st_mode) or stat.S_ISLNK(details.st_mode)):
            skip(summary, "socket_or_device")
        elif entry.name in in_use:
            skip(summary, "in_use")
        elif entry.name in installed:
            skip(summary, "installed_version")
        elif rule.build_directory and (entry.name in tracked or os.path.lexists(os.path.join(entry.path, ".git"))):
            skip(summary, "repository_content")
        else:
            measurement = measure_tree(entry.path, reader=reader)
            if measurement.partial:
                skip(summary, "unreadable")
            elif measurement.special_files:
                skip(summary, "socket_or_device")
            elif (details.st_birthtime if rule.age_from_creation else measurement.newest_change) >= cutoff:
                summary["retained"] += 1
            elif measurement.allocated_bytes == 0:
                # An empty directory or file frees nothing, and a running service may still expect it.
                skip(summary, "occupies_no_space")
            else:
                remove_candidate(summary, entry.path, measurement, apply=apply, receipts=receipts)
    return summary


def retain_release_backups(config, *, apply, receipts, reader=None, uid=None):
    """Keep the newest Canvas Browser release backups; its release tool names each record by its start time."""
    root = config.home / ".canvas-browser/releases/records"
    summary = new_summary("canvas_browser_release_backups", root, retained_count=RELEASE_BACKUPS_RETAINED)
    uid = os.getuid() if uid is None else uid
    if root.is_symlink() or not root.is_dir():
        summary["status"] = "root_absent"
        return summary
    backups = sorted((path for path in root.glob("*/backup") if path.is_dir() and not path.is_symlink()
                      and not path.parent.is_symlink()), key=lambda path: path.parent.name, reverse=True)
    summary["examined"] = len(backups)
    summary["retained"] = min(len(backups), RELEASE_BACKUPS_RETAINED)
    for path in backups[RELEASE_BACKUPS_RETAINED:]:
        if path.lstat().st_uid != uid:
            skip(summary, "owned_by_another_user")
        elif os.path.lexists(path / ".git") or not removal_permitted(path, path.parent, config):
            skip(summary, "protected_path")
        else:
            remove_candidate(summary, path, measure_tree(path, reader=reader), apply=apply, receipts=receipts)
    return summary


def rotate_logs(config, *, apply, receipts):
    """Rotate each oversized Homebrew service log by copy and truncate.

    The service keeps its open file, so the log is copied to NAME.1.gz and then emptied in place; the previous
    NAME.1.gz becomes NAME.2.gz and an older one is dropped. Lines written between the copy and the truncation
    are lost, which is the accepted cost of not restarting the service.
    """
    root = config.homebrew_logs
    summary = new_summary("homebrew_log_rotation", root, threshold_bytes=LOG_ROTATION_THRESHOLD_BYTES,
                          archives_retained=LOG_ROTATION_ARCHIVES)
    if root.is_symlink() or not root.is_dir():
        summary["status"] = "root_absent"
        return summary
    for path in sorted(root.glob("*.log")):
        summary["examined"] += 1
        details = path.lstat()
        if not stat.S_ISREG(details.st_mode) or details.st_size <= LOG_ROTATION_THRESHOLD_BYTES:
            summary["retained"] += 1
            continue
        if apply:
            try:
                pending = path.with_name(path.name + ".1.gz.pending")
                with open(path, "rb") as source, gzip.open(pending, "wb", compresslevel=6) as target:
                    shutil.copyfileobj(source, target, 1024 * 1024)
                for number in range(LOG_ROTATION_ARCHIVES, 1, -1):
                    older = path.with_name(f"{path.name}.{number - 1}.gz")
                    if older.exists():
                        os.replace(older, path.with_name(f"{path.name}.{number}.gz"))
                os.replace(pending, path.with_name(path.name + ".1.gz"))
                os.truncate(path, 0)
            except OSError as error:
                summary["errors"].append(f"{path}: {type(error).__name__}: {error}"[:300])
                continue
            receipts.record(rule=summary["rule"], path=str(path), rotated_bytes=details.st_size)
        summary["removed"] += 1
        summary["removed_allocated_bytes"] += details.st_blocks * 512
        summary["removed_private_bytes"] += details.st_blocks * 512
        summary["removed_paths"].append(str(path))
    return summary


def apply_retention(config, *, apply, now, run=subprocess.run, reader=None, uid=None):
    receipts = Receipts(config.state / "receipts", now)
    open_paths = read_open_paths(os.getuid() if uid is None else uid, run)
    operations = [(rule.name, partial(apply_age_rule, rule, config, apply=apply, now=now, open_paths=open_paths,
                                      receipts=receipts, reader=reader, uid=uid, run=run))
                  for rule in age_rules(config)]
    operations.append(("canvas_browser_release_backups",
                       partial(retain_release_backups, config, apply=apply, receipts=receipts, reader=reader, uid=uid)))
    operations.append(("homebrew_log_rotation", partial(rotate_logs, config, apply=apply, receipts=receipts)))
    rules = []
    for name, operation in operations:
        try:
            rules.append(operation())
        except Exception as error:  # noqa: BLE001 - one failing rule must not stop the others or the measurement
            rules.append({"rule": name, "status": "failed", "failure": f"{type(error).__name__}: {error}"[:300],
                          "errors": [], "removed": 0, "removed_private_bytes": 0})
    return {"mode": "apply" if apply else "dry_run",
            "open_file_listing": "available" if open_paths is not None else "unavailable",
            "removed": sum(rule.get("removed", 0) for rule in rules),
            "removed_private_bytes": sum(rule.get("removed_private_bytes", 0) for rule in rules),
            "receipts": str(receipts.path) if apply else None, "rules": rules}


def prune_package_cache(config, state, *, apply, now, run=subprocess.run):
    """Once a week, let uv drop cache entries nothing refers to. uv waits for its own running processes."""
    status = {"last_pruned_at": state.get("package_cache_pruned_at"), "prune": "not_due"}
    last = parse_iso(status["last_pruned_at"])
    if last is not None and now - last < PACKAGE_CACHE_PRUNE_INTERVAL_DAYS * DAY:
        return status
    if not apply:
        status["prune"] = "dry_run"
        return status
    try:
        result = run(["uv", "cache", "prune"], capture_output=True, text=True, timeout=PACKAGE_CACHE_PRUNE_SECONDS,
                     env=command_environment())
    except subprocess.TimeoutExpired:
        status["prune"] = "cache_in_use"           # tried again on the next daily run
        return status
    except OSError:
        status["prune"] = "client_absent"
        return status
    if result.returncode != 0:
        status["prune"], status["detail"] = "failed", (result.stderr or "").strip()[-300:]
        return status
    status["prune"], status["detail"] = "completed", (result.stderr or "").strip()[-300:]
    state["package_cache_pruned_at"] = status["last_pruned_at"] = iso(now)
    return status


# ---------------------------------------------------------------------------------------------------------
# Docker
# ---------------------------------------------------------------------------------------------------------

def read_docker_disk_file(config, run=subprocess.run):
    """(allocated bytes, apparent bytes) of Docker's disk file, or None.

    The read runs in a child process with a short limit, so a macOS privacy prompt can never hold the job. The
    path is under ~/Library/Containers; ~/Library/Group Containers/group.com.docker is never touched.
    """
    path = config.docker_disk_file
    if "Group Containers" in path.parts:
        raise ValueError("Docker's disk file is never read from a Group Containers directory.")
    program = "import os, sys; details = os.stat(sys.argv[1]); print(details.st_blocks * 512, details.st_size)"
    try:
        result = run([config.interpreter, "-I", "-c", program, str(path)], capture_output=True, text=True, timeout=5)
        allocated, apparent = (int(value) for value in result.stdout.split())
        return (allocated, apparent) if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def docker_command(arguments, run, timeout):
    return run(["docker", *arguments], capture_output=True, text=True, timeout=timeout, env=command_environment())


def maintain_docker(config, state, *, apply, now, run=subprocess.run):
    """Report Docker's disk use and prune dangling images and old build cache when the daemon already runs.

    The daemon is only asked whether it is alive. Docker Desktop is never started, and nothing a container,
    a tagged image or a volume needs is removed.
    """
    status = {"disk_file": str(config.docker_disk_file), "disk_file_bytes": None, "disk_file_apparent_bytes": None,
              "disk_file_limit_bytes": DOCKER_DISK_FILE_LIMIT_BYTES, "disk_file_over_limit": False,
              "daemon": "not_running", "usage": [], "last_prune_at": state.get("docker_last_prune_at"),
              "prune": "daemon_not_running"}
    sizes = read_docker_disk_file(config, run)
    if sizes:
        status["disk_file_bytes"], status["disk_file_apparent_bytes"] = sizes
        status["disk_file_over_limit"] = sizes[0] > DOCKER_DISK_FILE_LIMIT_BYTES
    try:
        version = docker_command(["version", "--format", "{{.Server.Version}}"], run, 8)
    except FileNotFoundError:
        status["daemon"] = status["prune"] = "client_not_installed"
        return status
    except (OSError, subprocess.SubprocessError):
        return status
    if version.returncode != 0 or not version.stdout.strip():
        return status
    status["daemon"], status["server_version"] = "running", version.stdout.strip()
    try:
        usage = docker_command(["system", "df", "--format", "{{json .}}"], run, 60)
        for line in usage.stdout.splitlines():
            row = json.loads(line)
            status["usage"].append({"type": row.get("Type"), "count": row.get("TotalCount"), "active": row.get("Active"),
                                    "size": row.get("Size"), "reclaimable": row.get("Reclaimable")})
    except (OSError, subprocess.SubprocessError, ValueError):
        status["usage"] = []
    last = parse_iso(state.get("docker_last_prune_at"))
    if last is not None and now - last < DOCKER_PRUNE_INTERVAL_DAYS * DAY:
        status["prune"] = "not_due"
    elif not apply:
        status["prune"] = "due"
    else:
        results = []
        for arguments in (["builder", "prune", "-f", "--filter", "until=" + DOCKER_BUILD_CACHE_AGE],
                          ["image", "prune", "-f"]):
            try:
                result = docker_command(arguments, run, 900)
                reclaimed = [line for line in result.stdout.splitlines() if "reclaimed" in line.lower()]
                results.append({"command": "docker " + " ".join(arguments), "exit_status": result.returncode,
                                "result": (reclaimed[-1] if reclaimed else result.stderr.strip()[-200:])})
            except (OSError, subprocess.SubprocessError) as error:
                results.append({"command": "docker " + " ".join(arguments), "exit_status": None,
                                "result": type(error).__name__})
        status["prune_results"] = results
        if all(result["exit_status"] == 0 for result in results):
            status["prune"], status["last_prune_at"] = "completed", iso(now)
            state["docker_last_prune_at"] = iso(now)
        else:
            status["prune"] = "failed"
    return status


# ---------------------------------------------------------------------------------------------------------
# Session log archival
# ---------------------------------------------------------------------------------------------------------

def digest_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def clone_file(source, destination):
    """Copy by APFS clone, which takes no space; fall back to an ordinary copy elsewhere."""
    try:
        clonefile = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True).clonefile
        if clonefile(os.fsencode(source), os.fsencode(destination), 0) == 0:
            return
    except (OSError, AttributeError, TypeError):
        pass
    shutil.copy2(source, destination)


def regular_files(directory):
    """Regular files below a directory. Links are neither followed nor returned."""
    found, pending = [], [directory]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)
                    elif entry.is_file(follow_symlinks=False):
                        found.append(entry.path)
        except OSError:
            continue
    return found


def session_units(prefix, root):
    """Yield (session identifier, [files]) for every session below one log root.

    A Claude Code session is PROJECT/<id>.jsonl together with PROJECT/<id>/ (subagents and tool results). A
    project's memory directory and any other file are not session logs and are never yielded. A Codex session
    is one rollout file.
    """
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        return
    if prefix == "claude/projects":
        for project in sorted(path for path in root.iterdir() if path.is_dir() and not path.is_symlink()):
            units = {}
            for entry in os.scandir(project):
                if entry.is_file(follow_symlinks=False) and entry.name.endswith(".jsonl") \
                        and UUID_PATTERN.fullmatch(entry.name[:-6]):
                    units.setdefault(entry.name[:-6], []).append(entry.path)
                elif entry.is_dir(follow_symlinks=False) and UUID_PATTERN.fullmatch(entry.name):
                    units.setdefault(entry.name, []).extend(regular_files(entry.path))
            yield from sorted(units.items())
    else:
        for path in sorted(regular_files(root)):
            name = os.path.basename(path)
            identifiers = UUID_PATTERN.findall(name)
            if name.startswith("rollout-") and name.endswith((".jsonl", ".jsonl.zst")) and identifiers:
                yield identifiers[-1], [path]


def open_thread_identifiers(config):
    """Identifiers of conversations that are not archived in Ribbon Field, whose logs must stay resumable.

    Returns (identifiers, "available" or "unavailable"). While the database is unreadable nothing is archived,
    because an open conversation cannot be told from a closed one.
    """
    try:
        connection = sqlite3.connect(f"file:{config.coordination_database}?mode=ro", uri=True, timeout=10)
        try:
            identifiers = {row[0] for row in connection.execute(
                "SELECT thread_id FROM work_threads WHERE COALESCE(attention, '') != 'archived'")}
            identifiers |= {row[0] for row in connection.execute(
                "SELECT c.native_id FROM claude_sessions c JOIN work_threads w ON w.thread_id = c.thread_id "
                "WHERE COALESCE(w.attention, '') != 'archived' AND COALESCE(c.native_id, '') != ''")}
        finally:
            connection.close()
        return identifiers, "available"
    except sqlite3.Error:
        return set(), "unavailable"


def select_session_logs(config, now):
    """Files of sessions in which nothing was modified for 14 days, as (archive member, source path, size)."""
    cutoff = now - LOG_ARCHIVE_AGE_DAYS * DAY
    protected, protection = open_thread_identifiers(config)
    selected, retained_open = [], 0
    for prefix, root in config.session_log_roots.items():
        for identifier, files in session_units(prefix, root):
            try:
                details = [os.lstat(path) for path in files]
            except OSError:
                continue
            if not files or max(item.st_mtime for item in details) >= cutoff:
                continue
            if identifier in protected:
                retained_open += 1
                continue
            for path, item in zip(files, details):
                selected.append((prefix + "/" + os.path.relpath(path, root), path, item.st_size))
    return selected, {"open_thread_protection": protection, "sessions_retained_for_open_threads": retained_open}


def aws_identity(run=subprocess.run):
    """The account the AWS CLI is signed in to, or None when its credentials are missing or expired."""
    try:
        result = run(["aws", "sts", "get-caller-identity", "--output", "json"], capture_output=True, text=True,
                     timeout=45, env=command_environment())
        return json.loads(result.stdout).get("Account") if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return None


def verified_archive_record(directory):
    """The archive record of a staging directory when its remote copy was downloaded and verified; else None."""
    record = read_json(Path(directory) / "ARCHIVE.json")
    if (isinstance(record, dict) and record.get("verification") == ARCHIVE_VERIFICATION
            and record.get("status") in VERIFIED_ARCHIVE_STATES and record.get("version_id")
            and isinstance(record.get("entries"), dict)):
        return record
    return None


def remove_archived_sources(config, record, receipts):
    """Remove each source file whose bytes still equal the verified archive member; keep any that changed."""
    outcome = {"removed": 0, "removed_bytes": 0, "already_absent": 0, "retained_changed": 0, "errors": []}
    emptied = set()
    for member, entry in sorted(record["entries"].items()):
        if entry.get("type") != "file":
            continue
        prefix = next((prefix for prefix in config.session_log_roots if member.startswith(prefix + "/")), None)
        if prefix is None:
            outcome["errors"].append(f"{member}: outside the session log roots")
            continue
        root = config.session_log_roots[prefix]
        source = root / member[len(prefix) + 1:]
        if ".." in source.parts or not is_within(os.path.normpath(source), root) or source == root:
            outcome["errors"].append(f"{member}: outside the session log roots")
            continue
        try:
            if not os.path.lexists(source):
                outcome["already_absent"] += 1
                continue
            details = os.lstat(source)
            if (not stat.S_ISREG(details.st_mode) or details.st_size != entry["size"]
                    or digest_file(source) != entry["sha256"]):
                outcome["retained_changed"] += 1
                continue
            os.unlink(source)
        except OSError as error:
            outcome["errors"].append(f"{source}: {type(error).__name__}: {error}"[:300])
            continue
        receipts.record(rule="session_log_archival", path=str(source), bytes=entry["size"], sha256=entry["sha256"],
                        archive=f"s3://{record['bucket']}/{record['object_key']}", version_id=record["version_id"])
        outcome["removed"] += 1
        outcome["removed_bytes"] += entry["size"]
        parent = source.parent
        while parent != root and is_within(parent, root):
            # A Claude Code project directory holds memory and settings and stays; a session's own directory
            # and a Codex date directory go once they are empty.
            if prefix != "claude/projects" or any(UUID_PATTERN.fullmatch(part) for part in parent.relative_to(root).parts):
                emptied.add(parent)
            parent = parent.parent
    for directory in sorted(emptied, key=lambda path: len(path.parts), reverse=True):
        try:
            directory.rmdir()                      # fails, as intended, when anything remains inside
        except OSError:
            pass
    return outcome


def complete_archive(config, staging, record, receipts, now):
    """After verification: remove the sources, keep the receipts, discard the staging directory."""
    outcome = remove_archived_sources(config, record, receipts)
    destination = config.state / "archives" / staging.name
    destination.mkdir(parents=True, exist_ok=True)
    for name in ARCHIVE_RECORD_NAMES:
        if (staging / name).exists():
            shutil.copy2(staging / name, destination / name)
    restore = (f"{config.interpreter} {config.archive_tool} restore {destination} "
               f"--destination {destination}-restored")
    receipt = {"label": staging.name, "completed_at": iso(now), "bucket": record["bucket"],
               "object_key": record["object_key"], "version_id": record["version_id"],
               "archive_sha256": record["archive_sha256"], "archive_bytes": record["archive_bytes"],
               "source_bytes": record["source_bytes"], "verification": record["verification"],
               "files": sum(1 for entry in record["entries"].values() if entry.get("type") == "file"),
               "member_layout": {prefix: str(root) for prefix, root in config.session_log_roots.items()},
               "restore_command": restore, "source_removal": outcome}
    write_json(destination / "RECEIPT.json", receipt)
    shutil.rmtree(staging)
    return receipt


def archive_label(config, now):
    """YYYY-MM for the first archive of a month, then YYYY-MM-02 and so on."""
    month = datetime.fromtimestamp(now).strftime("%Y-%m")
    label, number = month, 1
    while (config.state / "archives" / label).exists() or (config.state / "staging" / label).exists():
        number += 1
        label = f"{month}-{number:02d}"
    return label


def archive_session_logs(config, state, *, apply, forced, now, run=subprocess.run):
    """Each week, archive session logs older than 14 days to S3 and remove them locally after verification.

    A source file is removed only when archive_directory.py downloaded the exact recorded S3 version, verified
    every member against its SHA-256, and the source's bytes still hash to that member's SHA-256. Missing AWS
    credentials end the step cleanly with nothing removed; the next daily run tries again.
    """
    status = {"status": "not_due", "last_archived_at": state.get("log_archive_last_at"), "age_days": LOG_ARCHIVE_AGE_DAYS,
              "interval_days": LOG_ARCHIVE_INTERVAL_DAYS, "archives": str(config.state / "archives")}
    receipts = Receipts(config.state / "receipts", now)
    staging_root = config.state / "staging"
    if apply and staging_root.is_dir():
        # A run that stopped after verification finishes here; one that stopped before it is discarded,
        # because its sources are still in place.
        for staging in sorted(path for path in staging_root.iterdir() if path.is_dir()):
            record = verified_archive_record(staging)
            if record:
                status["resumed"] = complete_archive(config, staging, record, receipts, now)
                state["log_archive_last_at"] = status["last_archived_at"] = iso(now)
            else:
                shutil.rmtree(staging)
    last = parse_iso(state.get("log_archive_last_at"))
    due = forced or last is None or now - last >= LOG_ARCHIVE_INTERVAL_DAYS * DAY
    if last is not None:
        status["next_due_at"] = iso(last + LOG_ARCHIVE_INTERVAL_DAYS * DAY)
    if not due:
        return status
    selected, protection = select_session_logs(config, now)
    status.update(protection, candidate_files=len(selected), candidate_bytes=sum(size for _, _, size in selected))
    if not apply:
        status["status"] = "dry_run"
        return status
    if protection["open_thread_protection"] != "available":
        status["status"] = "open_conversations_unavailable"
        return status
    if not selected:
        status["status"] = "no_candidates"
        state["log_archive_last_at"] = status["last_archived_at"] = iso(now)
        state.pop("log_archive_blocked_since", None)
        return status
    if not config.usage_ledger.is_file() or config.usage_ledger.stat().st_size == 0:
        # Cockpit's dashboard keeps its history only through this ledger; without it the raw logs are the history.
        status["status"] = "usage_ledger_unavailable"
        return status
    if aws_identity(run) != ARCHIVE_BUCKET_ACCOUNT:
        status["status"] = "aws_credentials_unavailable"
        status["blocked_since"] = state.setdefault("log_archive_blocked_since", iso(now))
        return status
    label = archive_label(config, now)
    staging = staging_root / label
    snapshot = datetime.fromtimestamp(now, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    try:
        for member, source, _ in selected:
            target = staging / member
            target.parent.mkdir(parents=True, exist_ok=True)
            clone_file(source, target)
        log = config.state / "logs" / f"archive-{label}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "ab") as output:
            result = run([config.interpreter, str(config.archive_tool), "archive", str(staging),
                          "--snapshot", snapshot, "--remove-local"], stdout=output, stderr=output,
                         timeout=6 * 3600, env=command_environment())
        record = verified_archive_record(staging)
        if result.returncode != 0 or record is None:
            raise RuntimeError(f"archive_directory.py exited {result.returncode} without a verified archive; see {log}")
    except Exception as error:  # noqa: BLE001 - every failure leaves the sources in place and is reported
        shutil.rmtree(staging, ignore_errors=True)
        archive_state = config.archive_state or config.home / ".local/state/walle-archives"
        shutil.rmtree(archive_state / snapshot, ignore_errors=True)     # the sources remain, so its staged copy can go
        status["status"], status["error"] = "failed", f"{type(error).__name__}: {error}"[:400]
        return status
    status["archive"] = complete_archive(config, staging, record, receipts, now)
    status["status"] = "archived"
    state["log_archive_last_at"] = status["last_archived_at"] = iso(now)
    status["next_due_at"] = iso(now + LOG_ARCHIVE_INTERVAL_DAYS * DAY)
    state.pop("log_archive_blocked_since", None)
    return status


# ---------------------------------------------------------------------------------------------------------
# Measurement and projection
# ---------------------------------------------------------------------------------------------------------

def consumer_paths(config):
    """Directories measured individually: the children of the directories where data accumulates, and whole trees.

    The list is discovered at run time so a new application or cache appears without configuration.
    """
    home = config.home
    parents = [home, home / ".local", home / ".local/state", home / ".local/share", home / ".cache", home / "Library",
               home / "Library/Caches", home / "Library/Application Support", config.projects, config.projects / "apps"]
    expanded = {os.path.abspath(parent) for parent in parents}
    consumers = []
    for parent in parents:
        try:
            with os.scandir(parent) as entries:
                names = sorted(entry.name for entry in entries)
        except OSError:
            continue
        for name in names:
            path = os.path.join(parent, name)
            if privacy_protected(path, home) or os.path.abspath(path) in expanded:
                continue
            if os.path.isdir(path) and not os.path.islink(path):
                consumers.append(path)
    for path in (*config.applications, config.shared_temporary, config.user_temporary.parent):
        if os.path.isdir(path) and not os.path.islink(path) and not is_within(path, home) \
                and not is_within(path, config.projects):
            consumers.append(os.fspath(path))
    return list(dict.fromkeys(consumers))


def measure_consumers(config, *, seconds=MEASUREMENT_SECONDS, reader=None, clock=time.monotonic, shared_extents=None):
    reader, deadline, consumers = reader or PrivateSizeReader(), clock() + seconds, []
    for path in consumer_paths(config):
        if clock() >= deadline:
            consumers.append({"path": path, "allocated_bytes": 0, "private_bytes": 0, "unknown_bytes": 0, "files": 0,
                              "partial": True})
            continue
        measurement = measure_tree(path, reader=reader, deadline=deadline, clock=clock, shared_extents=shared_extents,
                                   excluded=lambda directory: privacy_protected(directory, config.home))
        consumers.append({"path": path, "allocated_bytes": measurement.allocated_bytes,
                          "private_bytes": measurement.private_bytes, "unknown_bytes": measurement.unknown_bytes,
                          "files": measurement.files, "partial": measurement.partial})
    return consumers


def read_history(config, now):
    """Earlier daily records inside the growth window, oldest first."""
    records = []
    for path in sorted((config.state / "history").glob("*.json")):
        record = read_json(path)
        measured = parse_iso(record.get("measured_at")) if isinstance(record, dict) else None
        if measured is not None and 0 < now - measured <= GROWTH_WINDOW_DAYS * DAY:
            records.append({**record, "measured_epoch": measured})
    return sorted(records, key=lambda record: record["measured_epoch"])


def project_growth(history, now, total_bytes, free_bytes):
    """Daily accumulation of used space and the days until the container is full, from the recorded history.

    The rate is the growth over every interval between consecutive records, divided by the length of those
    intervals. An interval in which used space fell is a reclamation (a cleanup, an archival, an uninstall) and
    is left out, so one cleanup inside the window never hides the rate at which data accumulates. Occasional
    large days stay in, because they are how this disk actually filled.
    """
    points = [(record["measured_epoch"], record["container"]["total_bytes"] - record["container"]["free_bytes"])
              for record in history
              if isinstance(record.get("container"), dict)
              and all(type(record["container"].get(name)) is int for name in ("total_bytes", "free_bytes"))]
    points.append((now, total_bytes - free_bytes))
    span = points[-1][0] - points[0][0]
    projection = {"method": "mean_accumulation_excluding_reclamation", "observations": len(points),
                  "span_days": round(span / DAY, 2), "intervals_counted": 0, "intervals_excluded": 0,
                  "net_daily_change_bytes": None, "daily_growth_bytes": None, "days_until_full": None,
                  "days_until_build_floor": None}
    if span < GROWTH_MINIMUM_SPAN_SECONDS:
        return projection
    projection["net_daily_change_bytes"] = round((points[-1][1] - points[0][1]) / span * DAY)
    grown = seconds = 0
    for (earlier_at, earlier_used), (later_at, later_used) in zip(points, points[1:]):
        if later_used < earlier_used:
            projection["intervals_excluded"] += 1
        elif later_at > earlier_at:
            projection["intervals_counted"] += 1
            grown += later_used - earlier_used
            seconds += later_at - earlier_at
    daily = grown / seconds * DAY if seconds else 0
    projection["daily_growth_bytes"] = round(daily)
    if daily > 0:
        projection["days_until_full"] = round(free_bytes / daily, 1)
        projection["days_until_build_floor"] = round(max(0, free_bytes - BUILD_FLOOR_BYTES) / daily, 1)
    return projection


def find_top_growers(history, now, consumers, unmeasured=None, whole_trees=()):
    """Consumers whose unshared size grew since the newest record at least 20 hours old, fastest first.

    `unmeasured` is the part of the Data volume outside every measured file. It competes as one more entry, so
    growth this job cannot see is reported instead of missing.
    """
    baseline = next((record for record in reversed(history)
                     if GROWTH_MINIMUM_SPAN_SECONDS <= now - record["measured_epoch"] <= BASELINE_MAXIMUM_AGE_DAYS * DAY
                     and isinstance(record.get("consumers"), list)), None)
    if baseline is None:
        return [], None
    earlier = {item["path"]: item for item in baseline["consumers"] if isinstance(item, dict) and "path" in item}
    elapsed_days = (now - baseline["measured_epoch"]) / DAY
    growers = []
    for consumer in consumers:
        original = earlier.get(consumer["path"])
        # A truncated walk covers part of a tree, so its difference from another walk is not growth. A consumer
        # that did not exist at the baseline grew from zero.
        if consumer["partial"] or (original is not None and original.get("partial")):
            continue
        if original is None and consumer["path"] in whole_trees:
            continue                               # an existing tree this job started to measure, not a new one
        delta = consumer["private_bytes"] - (original["private_bytes"] if original else 0)
        if delta > 0:
            growers.append({"path": consumer["path"], "bytes_per_day": round(delta / elapsed_days),
                            "private_bytes": consumer["private_bytes"], "allocated_bytes": consumer["allocated_bytes"],
                            "new": original is None})
    before = baseline.get("unmeasured_data_bytes")
    if unmeasured is not None and before is not None and unmeasured > before:
        growers.append({"path": UNMEASURED_DATA, "bytes_per_day": round((unmeasured - before) / elapsed_days),
                        "private_bytes": unmeasured, "allocated_bytes": unmeasured, "new": False})
    growers.sort(key=lambda item: (-item["bytes_per_day"], item["path"]))
    return growers[:TOP_GROWER_COUNT], baseline.get("measured_at")


def prune_history(config, now):
    for path in (config.state / "history").glob("*.json"):
        try:
            if now - path.stat().st_mtime > HISTORY_RETAINED_DAYS * DAY:
                path.unlink()
        except OSError:
            continue


# ---------------------------------------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------------------------------------

def maintain(config, *, apply, archive_logs=False, now=None, run=subprocess.run, measurement_seconds=MEASUREMENT_SECONDS):
    """Run every step once and return the record. A failing step is reported in `errors` and the rest still run."""
    now = time.time() if now is None else now
    started = time.monotonic()
    state = read_json(config.state / "state.json", {})
    state = state if isinstance(state, dict) else {}
    record = {"schema_version": SCHEMA_VERSION, "measured_at": iso(now), "mode": "apply" if apply else "dry_run",
              "errors": [], "warnings": []}

    def step(name, operation, fallback):
        try:
            return operation()
        except Exception as error:  # noqa: BLE001 - the record must be written even when one step fails
            record["errors"].append(f"{name}: {type(error).__name__}: {error}"[:400])
            return fallback

    record["retention"] = step("retention", lambda: apply_retention(config, apply=apply, now=now, run=run),
                               {"mode": record["mode"], "rules": [], "removed": 0, "removed_private_bytes": 0})
    for rule in record["retention"]["rules"]:
        # A rule that failed outright is an error; one entry that could not be removed is a warning.
        if rule.get("status") == "failed":
            record["errors"].append(f"retention {rule['rule']}: {rule.get('failure')}")
        record["warnings"].extend(f"retention {rule.get('rule')}: {error}" for error in rule.get("errors", []))
    record["docker"] = step("docker", lambda: maintain_docker(config, state, apply=apply, now=now, run=run), {})
    record["docker_raw_bytes"] = record["docker"].get("disk_file_bytes")
    record["log_archival"] = step("log_archival", lambda: archive_session_logs(
        config, state, apply=apply, forced=archive_logs, now=now, run=run), {"status": "failed"})
    if record["log_archival"].get("status") == "failed" and "error" in record["log_archival"]:
        record["errors"].append("log_archival: " + record["log_archival"]["error"])
    record["package_cache"] = step("package_cache", lambda: prune_package_cache(
        config, state, apply=apply, now=now, run=run), {})
    if record["package_cache"].get("prune") == "failed":
        record["warnings"].append("package_cache: " + record["package_cache"]["detail"])
    if apply:
        write_json(config.state / "state.json", state)

    # Measured last, so the record describes the disk after this run's removals.
    shared_extents = {}
    consumers = step("measurement", lambda: measure_consumers(config, seconds=measurement_seconds,
                                                              shared_extents=shared_extents), []) if apply else []
    if record["docker_raw_bytes"] is not None:
        consumers.append({"path": str(config.docker_disk_file), "allocated_bytes": record["docker_raw_bytes"],
                          "private_bytes": record["docker_raw_bytes"], "unknown_bytes": 0, "files": 1, "partial": False})
    total, free, source = container_space("/", run)
    record["container"] = {"total_bytes": total, "free_bytes": free, "used_bytes": total - free, "source": source}
    record["container_total_bytes"], record["container_free_bytes"] = total, free
    record["consumers"] = sorted(consumers, key=lambda item: (-item["private_bytes"], item["path"]))
    # Used space no consumer accounts for: privacy-protected data, the system, and loose files. A preview does
    # not walk the consumers, so it has no such figure.
    record["measured_private_bytes"] = sum(item["private_bytes"] for item in consumers) if apply else None
    record["unattributed_bytes"] = max(0, total - free - record["measured_private_bytes"]) if apply else None
    record["volumes"] = container_volumes("/", run)
    record["shared_bytes"] = sum(shared_extents.values()) if apply else None
    # What the Data volume holds beyond every measured file, with cloned blocks counted once.
    data = record["volumes"].get("Data")
    record["unmeasured_data_bytes"] = None if data is None or not apply else max(
        0, data - record["measured_private_bytes"] - record["shared_bytes"])
    history = read_history(config, now)
    record["growth"] = project_growth(history, now, total, free)
    for name in ("daily_growth_bytes", "days_until_full", "days_until_build_floor"):
        record[name] = record["growth"][name]
    record["top_growers"], record["top_growers_since"] = find_top_growers(
        history, now, consumers, record["unmeasured_data_bytes"], tuple(map(str, config.applications)))
    record["duration_seconds"] = round(time.monotonic() - started, 1)
    return record


def write_record(config, record, now):
    write_json(config.state / "history" / (datetime.fromtimestamp(now).strftime("%Y-%m-%d") + ".json"), record)
    write_json(config.state / "latest.json", record)
    prune_history(config, now)


def summary_line(record):
    growth = record.get("daily_growth_bytes")
    return (f"{record['measured_at']} mode={record['mode']} free={record['container']['free_bytes'] / GIB:.1f}GiB "
            f"growth={'unknown' if growth is None else f'{growth / GIB:+.2f}GiB/day'} "
            f"days_until_full={record.get('days_until_full')} "
            f"removed={record['retention'].get('removed', 0)} "
            f"freed={record['retention'].get('removed_private_bytes', 0) / GIB:.2f}GiB "
            f"docker={record['docker'].get('daemon')} log_archival={record['log_archival'].get('status')} "
            f"errors={len(record['errors'])} warnings={len(record['warnings'])} "
            f"seconds={record.get('duration_seconds')}")


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Preview every step and change nothing (the default).")
    mode.add_argument("--apply", action="store_true", help="Apply retention, archive when due, measure and record.")
    parser.add_argument("--archive-logs", action="store_true",
                        help="Archive session logs older than 14 days now, without waiting for the weekly interval.")
    options = parser.parse_args(arguments)
    if sys.version_info < (3, 12):
        parser.error("Run with /Users/walle/.pyenv/versions/3.12.7/bin/python3.")
    config, now = Configuration.default(), time.time()
    if not options.apply:
        record = maintain(config, apply=False, archive_logs=options.archive_logs, now=now)
        json.dump(record, sys.stdout, indent=2, sort_keys=True)
        sys.stdout.write("\n")
        return 0
    config.state.mkdir(parents=True, exist_ok=True)
    with open(config.state / "run.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Another disk-capacity run is in progress.", file=sys.stderr)
            return 75
        record = maintain(config, apply=True, archive_logs=options.archive_logs, now=now)
        write_record(config, record, now)
    print(summary_line(record), flush=True)
    for kind in ("errors", "warnings"):
        for message in record[kind]:
            print(f"{kind[:-1]}: {message}", file=sys.stderr, flush=True)
    return 1 if record["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
