#!/usr/bin/env python3
"""Daily encrypted Restic backups, with online snapshots of native SQLite files."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import fnmatch
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time

STATE = Path.home() / ".local/state/agent-data-backups"
REPOSITORY = "s3:s3.us-east-1.amazonaws.com/walle-backups-392424878485-us-east-1/agent-data/walle"
PASSWORD_SERVICE = "com.rquinonez.agent-data-backup.password"
CREDENTIAL_SERVICE = "com.rquinonez.agent-data-backup.aws"
RECOVERY_SECRET = "walle-backups/agent-data-restic-password"
IAM_USER = "walle-agent-data-backup"
APPLICATIONS = Path("/opt/projects/apps")
APPLICATION_MANIFEST = "application.toml"
STATE_HOME_RELATIVE = ".local/state"
GLOB_CHARACTERS = "\\*?[]"
# Home-relative scratch trees that are excluded from SQLite staging and Restic.
# Each entry needs evidence that the tree holds no user data.
EPHEMERAL_PATTERNS = (
    # agent-coord's Antigravity provider creates one of these per ACP process with
    # tempfile.mkdtemp(prefix="process-") as TMPDIR/TMP/TEMP and removes it when the
    # process ends (agent_coord/antigravity.py). They hold pytest, Chromium and probe
    # scratch. Conversations, brain and skills live in providers/antigravity/profile.
    ".local/state/agent-coord/providers/antigravity/process-*",
)
# Every directory directly under ~/.local/state is backed up except these, so
# a new application, skill or service is covered without configuration.
# --audit-coverage reports any directory the last run neither saved nor excluded.
EXCLUDED_STATE_DIRECTORIES = {
    "agent-data-backups": "this backup's staging area and Restic cache; config.json and "
                          "configuration-backups are uploaded explicitly",
    ".agent-coord.runtime": "Agent Coord process lock files (owner.lock, schema.lock)",
    "claude": "Claude Code session lock files",
    "gh": "GitHub CLI update-check state",
    "pnpm": "pnpm update-check state",
}
# Rebuildable or transient subtrees, relative to ~/.local/state. Each entry
# needs evidence that the tree is regenerated from recorded source or is scratch.
STATE_EXCLUSIONS = (
    # Stoic iOS release records keep Xcode build products beside the source
    # tarballs, patches, logs and validation records of each release. The build
    # products (DerivedData, archives, app bundles, IPA exports and downloaded CI
    # artifact archives) are regenerated from that source; the records are kept.
    ("stoic/native-releases/*/derived-*", "Xcode DerivedData of a recorded Stoic release"),
    ("stoic/native-releases/**/*.xcarchive", "Xcode archive of a recorded Stoic release"),
    ("stoic/native-releases/**/*.xcarchive.zip", "CI copy of a Stoic release archive"),
    ("stoic/native-releases/**/*.ipa", "exported build of a recorded Stoic release"),
    ("stoic/native-releases/**/*.app", "app bundle of a recorded Stoic release"),
    ("stoic/releases/**/*.app", "app bundle of a recorded Stoic release"),
    # Status and Ribbon Field verification runs copy the Ribbon Field build under test
    # next to their screenshots and logs.
    ("agent-status/*/Ribbon Field.app", "copy of a Ribbon Field build under verification"),
    ("ribbon-notification-validation/**/*.app", "copy of a Ribbon Field build under verification"),
    # Voice Audition's tests/browser.mjs, tests/history.mjs and tests/crt_rounds.mjs create
    # fs.mkdtemp(<state>/verification-XXXXXX) (and version-verification-, crt-round-verification-)
    # homes and never remove them. Delete these entries when the tests clean up after themselves.
    ("voice-audition/verification-??????", "Voice Audition test home"),
    ("voice-audition/version-verification-??????", "Voice Audition test home"),
    ("voice-audition/crt-round-verification-??????", "Voice Audition test home"),
    # archive_directory.py stages contents.tar.zst here and removes it after the
    # S3 version is verified; restore-XXXXXXXX is its tempfile restore staging.
    ("walle-archives/**/contents.tar.zst", "archive payload staged for upload to the archive bucket"),
    ("walle-archives/restore-????????", "archive restore staging"),
    # Python virtual environments named venv (each holds pyvenv.cfg). A generic
    # **/venv would also match the standard library's lib/python3.*/venv module.
    ("kasa-control/venv", "Python virtual environment"),
    ("phomemo-printer/venv", "Python virtual environment"),
    ("netumscan-printer/venv", "Python virtual environment"),
    ("netumscan-printer/*/venv", "Python virtual environment"),
    ("mandarin-live-voice/preview/venv", "Python virtual environment"),
)
# Reinstallable dependency trees and bytecode caches in any state directory.
DEPENDENCY_PATTERNS = ("*/**/node_modules", "*/**/.venv", "*/**/__pycache__")
SQLITE_BUSY, SQLITE_LOCKED = 5, 6
# A database another process keeps locked (Chromium uses exclusive locking) is
# archived as a raw file instead of blocking every other source.
SQLITE_BUSY_LIMIT_SECONDS = 120
SQLITE_SNAPSHOT_LIMIT_SECONDS = 600
RESTIC_STATUS_INTERVAL_SECONDS = 300
RESTIC_WARNING_SAMPLE = 20
RESTIC_SOURCE_READ_WARNING = 3


class DatabaseBusyError(TimeoutError):
    """Another process held a lock on the source database for the whole wait."""


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def save_json(path, value):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n")
    temporary.chmod(0o600)
    temporary.replace(path)


def keychain(service, value=None):
    if value is None:
        result = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", service, "-w"],
                                capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError(f"Missing Keychain item {service}; run --configure after AWS login")
        return result.stdout.strip()
    result = subprocess.run(["/usr/bin/security", "add-generic-password", "-U", "-a", "walle", "-s", service,
                             "-w", value], capture_output=True)
    if result.returncode:
        raise RuntimeError(f"Could not save Keychain item {service}")


def configure():
    """Provision local credentials after Terraform has created the scoped IAM user."""
    import secrets
    aws = ["/usr/local/bin/aws", "--region", "us-east-1", "--no-cli-pager"]
    identity = json.loads(subprocess.check_output(aws + ["sts", "get-caller-identity"]))
    if identity["Account"] != "392424878485":
        raise RuntimeError("AWS login is for a different account")
    try:
        local_password = keychain(PASSWORD_SERVICE)
    except RuntimeError:
        local_password = None
    result = subprocess.run(aws + ["secretsmanager", "get-secret-value", "--secret-id", RECOVERY_SECRET],
                            capture_output=True, text=True)
    if result.returncode:
        if "ResourceNotFoundException" not in result.stderr:
            raise RuntimeError("Could not read the Restic recovery secret")
        password = local_password or secrets.token_urlsafe(48)
        # AWS CLI on macOS rejects /dev/stdin here. The temporary file is 0600,
        # outside Git, removed on exit, and keeps the password out of arguments.
        with tempfile.NamedTemporaryFile(mode="w", prefix="recovery-", suffix=".json", dir=STATE) as request:
            json.dump({"SecretId": RECOVERY_SECRET, "SecretString": password}, request)
            request.flush()
            subprocess.run(aws + ["secretsmanager", "put-secret-value", "--cli-input-json", "file://" + request.name],
                           check=True, capture_output=True)
    else:
        password = json.loads(result.stdout)["SecretString"]
        if local_password and password != local_password:
            raise RuntimeError("Local and recovery passwords differ; review before replacing either")
    keychain(PASSWORD_SERVICE, password)
    try:
        json.loads(keychain(CREDENTIAL_SERVICE))
    except RuntimeError:
        keys = json.loads(subprocess.check_output(aws + ["iam", "list-access-keys", "--user-name", IAM_USER]))
        if keys["AccessKeyMetadata"]:
            raise RuntimeError("Backup IAM user already has a key but its Keychain item is missing; review before rotating")
        key = json.loads(subprocess.check_output(aws + ["iam", "create-access-key", "--user-name", IAM_USER]))["AccessKey"]
        try:
            keychain(CREDENTIAL_SERVICE, json.dumps({"access_key_id": key["AccessKeyId"],
                                                   "secret_access_key": key["SecretAccessKey"]}))
        except Exception:
            subprocess.run(aws + ["iam", "delete-access-key", "--user-name", IAM_USER,
                                  "--access-key-id", key["AccessKeyId"]], check=True, capture_output=True)
            raise
    # Initialization checks the bucket itself. Use the current administrator
    # login here so the daily identity can keep prefix-restricted ListBucket.
    administrator = json.loads(subprocess.check_output(aws + ["configure", "export-credentials", "--format", "process"]))
    environment = os.environ.copy()
    environment.update(RESTIC_REPOSITORY=REPOSITORY, RESTIC_PASSWORD=password,
                       AWS_ACCESS_KEY_ID=administrator["AccessKeyId"],
                       AWS_SECRET_ACCESS_KEY=administrator["SecretAccessKey"], AWS_DEFAULT_REGION="us-east-1")
    environment.pop("RESTIC_PASSWORD_FILE", None)
    environment.pop("AWS_SESSION_TOKEN", None)
    if administrator.get("SessionToken"):
        environment["AWS_SESSION_TOKEN"] = administrator["SessionToken"]
    probe = subprocess.run(["/opt/homebrew/bin/restic", "cat", "config"], env=environment, capture_output=True)
    if probe.returncode == 10:
        subprocess.run(["/opt/homebrew/bin/restic", "init"], env=environment, check=True)
    elif probe.returncode:
        raise RuntimeError(f"Could not initialize the encrypted repository (exit {probe.returncode})")
    print("Backup password and scoped AWS credentials are in Keychain; recovery password is in Secrets Manager.")


def default_roots():
    home = Path.home()
    roots = [home / name for name in [".codex", ".claude", ".claude.json", ".kimi-code", ".gemini",
             ".config/muse", ".local/share/muse", ".local/state/agent-coord", ".local/share/ribbon-field-browser"]]
    roots.append(Path("/opt/projects/.agent-os"))
    for variable in ["CODEX_HOME", "CLAUDE_CONFIG_DIR", "KIMI_CODE_HOME", "CLAUDE_CODE_TMPDIR"]:
        if os.environ.get(variable):
            roots.append(Path(os.environ[variable]).expanduser().absolute())
    if os.environ.get("XDG_DATA_HOME"):
        roots.append(Path(os.environ["XDG_DATA_HOME"]) / "muse")
    if os.environ.get("AGENT_COORD_DB"):
        roots.append(Path(os.environ["AGENT_COORD_DB"]).absolute())
    roots += [Path("/private/tmp") / f"claude-{os.getuid()}",
              Path(tempfile.gettempdir()) / f"claude-{os.getuid()}"]
    return list(dict.fromkeys(roots))


def state_roots(state_home=None):
    """Every directory directly under ~/.local/state except EXCLUDED_STATE_DIRECTORIES."""
    state_home = Path(state_home) if state_home else Path.home() / STATE_HOME_RELATIVE
    if not state_home.is_dir():
        return []
    return [path for path in sorted(state_home.iterdir())
            if path.name not in EXCLUDED_STATE_DIRECTORIES and path.is_dir() and not path.is_symlink()]


def escape_glob(text):
    return "".join("\\" + char if char in GLOB_CHARACTERS else char for char in text)


class ExclusionPattern:
    """An absolute Restic exclude pattern: a literal directory followed by glob components.

    Restic excludes a matching directory with everything below it. matches()
    applies the same rule so SQLite staging skips exactly what Restic skips.
    """

    def __init__(self, base, pattern, reason):
        base = Path(base)
        if not base.is_absolute():
            raise ValueError(f"Exclusion base must be absolute: {base}")
        self.base, self.pattern, self.reason = base, pattern, reason
        self.prefix = str(base).rstrip("/") + "/"
        self.globs = tuple(pattern.split("/"))

    def restic(self):
        return escape_glob(str(self.base)) + "/" + self.pattern

    def matches(self, path):
        # A string prefix test rejects almost every path before any splitting;
        # this runs once per file in every source tree.
        text = os.fspath(path)
        if not text.startswith(self.prefix):
            return False
        return self._match_prefix(self.globs, text[len(self.prefix):].split("/"))

    @classmethod
    def _match_prefix(cls, globs, parts):
        if not globs:
            return True
        head, rest = globs[0], globs[1:]
        if head == "**":
            return any(cls._match_prefix(rest, parts[index:]) for index in range(len(parts) + 1))
        return bool(parts) and fnmatch.fnmatchcase(parts[0], head) and cls._match_prefix(rest, parts[1:])


def validate_relative_pattern(pattern):
    """Accept a relative glob whose first component names a literal subdirectory."""
    if not isinstance(pattern, str) or not pattern or pattern.startswith("/") or "\\" in pattern:
        raise ValueError(f"pattern must be a relative path without backslashes: {pattern!r}")
    components = pattern.split("/")
    if any(component in {"", ".", ".."} for component in components):
        raise ValueError(f"pattern has an empty, '.' or '..' component: {pattern!r}")
    if any(char in components[0] for char in "*?[]"):
        raise ValueError(f"pattern must start with a literal directory name: {pattern!r}")
    if "[!" in pattern:
        raise ValueError(f"use [^...] for negated classes: {pattern!r}")
    return pattern


def declared_application_exclusions(application, state_directory):
    """Read [backup] exclude from an application's application.toml.

    Returns (patterns, problem). A malformed declaration is ignored, so the
    affected data is backed up rather than silently dropped.
    """
    path = application / APPLICATION_MANIFEST
    if not path.is_file():
        return [], None
    try:
        import tomllib
        declaration = tomllib.loads(path.read_text()).get("backup", {})
        if not isinstance(declaration, dict):
            raise ValueError("[backup] must be a table")
        patterns = declaration.get("exclude", [])
        if not isinstance(patterns, list):
            raise ValueError("[backup] exclude must be a list of strings")
        reason = f"declared in {path}"
        return [ExclusionPattern(state_directory, validate_relative_pattern(item), reason) for item in patterns], None
    except (OSError, ValueError) as error:  # tomllib.TOMLDecodeError is a ValueError
        return [], f"Ignored backup exclusions in {path}: {error}"


def exclusion_patterns(applications=APPLICATIONS, home=None):
    """Return (patterns, problems) for scratch, rebuildable, dependency and application-declared exclusions."""
    home = Path(home) if home else Path.home()
    state_home = home / STATE_HOME_RELATIVE
    patterns = [ExclusionPattern(home, pattern, "ephemeral scratch") for pattern in EPHEMERAL_PATTERNS]
    patterns += [ExclusionPattern(state_home, validate_relative_pattern(pattern), reason)
                 for pattern, reason in STATE_EXCLUSIONS]
    patterns += [ExclusionPattern(state_home, pattern, "reinstallable dependencies") for pattern in DEPENDENCY_PATTERNS]
    problems = []
    for root in state_roots(state_home):
        declared, problem = declared_application_exclusions(applications / root.name, root)
        patterns += declared
        if problem:
            problems.append(problem)
    return patterns, problems


def audit_coverage(manifest, state_home=None):
    """Classify every directory under ~/.local/state against a backup manifest.

    A directory is saved when the manifest lists it or a parent as a source,
    excluded when EXCLUDED_STATE_DIRECTORIES names it, pending when it was
    created after the manifest's run started, and missed otherwise. A missed
    directory means the backup silently skipped data and is a failure.
    """
    state_home = Path(state_home) if state_home else Path.home() / STATE_HOME_RELATIVE
    sources = [Path(source) for source in manifest.get("sources", [])]
    started = datetime.fromisoformat(manifest["started_at"]).timestamp() if manifest.get("started_at") else None
    directories = {"saved": [], "excluded": {}, "pending": [], "missed": []}
    entries = sorted(state_home.iterdir()) if state_home.is_dir() else []
    for path in entries:
        if not path.is_dir() or path.is_symlink():
            continue
        if path.name in EXCLUDED_STATE_DIRECTORIES:
            directories["excluded"][path.name] = EXCLUDED_STATE_DIRECTORIES[path.name]
        elif any(path == source or path.is_relative_to(source) for source in sources):
            directories["saved"].append(path.name)
        elif started is not None and getattr(path.stat(), "st_birthtime", path.stat().st_ctime) > started:
            directories["pending"].append(path.name)
        else:
            directories["missed"].append(path.name)
    present = {path.name for path in entries}
    stale = sorted(name for name in EXCLUDED_STATE_DIRECTORIES if name not in present)
    return {"state_home": str(state_home), "manifest_started_at": manifest.get("started_at"),
            "directories": directories, "stale_exclusions": stale,
            "counts": {key: len(value) for key, value in directories.items()}}


def regular_files(roots, excluded=None):
    for root in roots:
        if excluded and excluded(root):
            continue
        if root.is_file() and not root.is_symlink():
            yield root
        elif root.is_dir() and not root.is_symlink():
            def handle_walk_error(error):
                # Application workers may finish and remove a scratch directory during traversal.
                if isinstance(error, FileNotFoundError) and Path(error.filename) != root:
                    return
                raise error
            for directory, directories, files in os.walk(root, onerror=handle_walk_error, followlinks=False):
                if excluded:
                    # Prune in place so excluded scratch trees are never traversed.
                    directories[:] = [name for name in directories if not excluded(os.path.join(directory, name))]
                for name in files:
                    if excluded and excluded(os.path.join(directory, name)):
                        continue
                    path = Path(directory) / name
                    try:
                        if stat.S_ISREG(path.lstat().st_mode):
                            yield path
                    except FileNotFoundError:
                        continue  # A concurrent process removed a temporary file.


def snapshot_database(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(destination.parent).free < source.stat().st_size + 512 * 1024 * 1024:
        raise RuntimeError(f"Insufficient disk space for SQLite staging: {source}")
    temporary = destination.with_name(destination.name + ".pending")
    for suffix in ["", "-wal", "-shm", "-journal"]:
        Path(str(temporary) + suffix).unlink(missing_ok=True)
    started = time.monotonic()
    busy_since = None
    def progress(status, remaining, total):
        nonlocal busy_since
        now = time.monotonic()
        if status in (SQLITE_BUSY, SQLITE_LOCKED):
            busy_since = busy_since or now
            if now - busy_since > SQLITE_BUSY_LIMIT_SECONDS:
                raise DatabaseBusyError(f"SQLite source stayed locked for {SQLITE_BUSY_LIMIT_SECONDS} seconds: {source}")
        else:
            busy_since = None
        if now - started > SQLITE_SNAPSHOT_LIMIT_SECONDS:
            raise TimeoutError(f"SQLite snapshot exceeded ten minutes: {source}")
    try:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=5)) as original:
            with closing(sqlite3.connect(temporary)) as target:
                original.backup(target, pages=-1, progress=progress)
                # The online backup API provides transaction consistency.
                # Read the resulting schema, but leave full B-tree audits to
                # restore verification rather than rereading gigabytes daily.
                target.execute("SELECT count(*) FROM sqlite_master").fetchone()
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def remove_staging(state):
    shutil.rmtree(state / "sqlite", ignore_errors=True)


def prepare(roots, state, patterns=()):
    roots = list(dict.fromkeys(roots))
    roots = [path for path in roots if not any(path != parent and path.is_relative_to(parent)
             and parent.is_dir() and not parent.is_symlink() for parent in roots)]
    if any(state.is_relative_to(path) for path in roots):
        raise RuntimeError("Backup staging must be outside every source directory")
    # A run stopped by SIGKILL, sleep or power loss cannot clean up after itself.
    remove_staging(state)
    (state / "sqlite").mkdir(parents=True, exist_ok=True)
    existing = [path for path in roots if path.exists()]
    manifest = {"started_at": timestamp(), "sources": [str(p) for p in existing],
                "missing_sources": [str(p) for p in roots if not p.exists()], "databases": [],
                "excluded_patterns": [{"pattern": p.restic(), "reason": p.reason} for p in patterns],
                "unsnapshotted_databases": [], "vanished_databases": []}
    excluded = (lambda path: any(pattern.matches(path) for pattern in patterns)) if patterns else None
    exclusions = set()
    for path in regular_files(existing, excluded):
        try:
            with path.open("rb") as source:
                header = source.read(16)
        except (FileNotFoundError, PermissionError):
            # Removed, or unreadable by this user; Restic reports the latter as a warning.
            continue
        if header != b"SQLite format 3\x00":
            continue
        destination = state / "sqlite" / path.relative_to(path.anchor)
        print(f"{timestamp()} SQLite snapshot: {path}", flush=True)
        try:
            snapshot_database(path, destination)
        except DatabaseBusyError as error:
            # Restic archives the raw file and its sidecars instead.
            print(f"{timestamp()} SQLite snapshot skipped: {error}", file=sys.stderr, flush=True)
            manifest["unsnapshotted_databases"].append({"source": str(path), "reason": str(error)})
            continue
        except (OSError, sqlite3.Error):
            if path.exists():
                raise
            # A worker removed its scratch database between discovery and snapshot.
            print(f"{timestamp()} SQLite source disappeared: {path}", file=sys.stderr, flush=True)
            manifest["vanished_databases"].append(str(path))
            continue
        manifest["databases"].append({"source": str(path), "snapshot": str(destination)})
        exclusions.update(str(path) + suffix for suffix in ["", "-wal", "-shm", "-journal"])
    # Literal paths are escaped for Restic's glob matcher. No broad DB exclusions.
    lines = [escape_glob(path) for path in sorted(exclusions)] + [pattern.restic() for pattern in patterns]
    (state / "exclusions.txt").write_text("\n".join(lines) + "\n")
    manifest["prepared_at"] = timestamp()
    save_json(state / "manifest.json", manifest)
    return existing, manifest


def restic_environment(config, state=STATE):
    environment = os.environ.copy()
    environment.update(RESTIC_REPOSITORY=config.get("repository", REPOSITORY),
                       RESTIC_CACHE_DIR=str(state / "cache"), AWS_DEFAULT_REGION="us-east-1",
                       AWS_EC2_METADATA_DISABLED="true")
    if config.get("password_file"):
        environment.pop("RESTIC_PASSWORD", None)
        environment["RESTIC_PASSWORD_FILE"] = config["password_file"]
    else:
        environment.pop("RESTIC_PASSWORD_FILE", None)
        environment["RESTIC_PASSWORD"] = keychain(PASSWORD_SERVICE)
    if environment["RESTIC_REPOSITORY"].startswith("s3:"):
        credentials = json.loads(keychain(CREDENTIAL_SERVICE))
        environment.update(AWS_ACCESS_KEY_ID=credentials["access_key_id"],
                           AWS_SECRET_ACCESS_KEY=credentials["secret_access_key"])
        for name in ["AWS_SESSION_TOKEN", "AWS_PROFILE", "AWS_DEFAULT_PROFILE"]:
            environment.pop(name, None)
    return environment


def describe_restic_error(record):
    item = record.get("item")
    message = (record.get("error") or {}).get("message") if isinstance(record.get("error"), dict) else None
    return item or message or json.dumps(record, sort_keys=True)


def run_restic_backup(arguments, environment, log=None, errors=None):
    """Run `restic backup --json`, logging summaries, errors and throttled progress.

    Exit 3 means Restic saved a snapshot but could not read some source files
    (for example a transcript removed during archival). That snapshot counts
    as completed only when Restic reported its ID; every other nonzero exit fails.
    """
    log, errors = log or sys.stdout, errors or sys.stderr
    summary, sample, warning_count, last_status = None, [], 0, None
    process = subprocess.Popen(arguments, env=environment, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, errors="replace")
    try:
        for line in process.stdout:
            line = line.rstrip("\n")
            try:
                record = json.loads(line)
            except ValueError:
                record = None
            if not isinstance(record, dict):
                if line:
                    print(line, file=log, flush=True)
                continue
            kind = record.get("message_type")
            if kind == "status":
                now = time.monotonic()
                if last_status is None or now - last_status >= RESTIC_STATUS_INTERVAL_SECONDS:
                    last_status = now
                    fields = {key: record[key] for key in ("percent_done", "files_done", "total_files",
                              "bytes_done", "total_bytes", "error_count") if key in record}
                    print(f"{timestamp()} Restic progress: {json.dumps(fields, sort_keys=True)}", file=log, flush=True)
            elif kind == "error":
                warning_count += 1
                if len(sample) < RESTIC_WARNING_SAMPLE:
                    sample.append(describe_restic_error(record))
                    print(line, file=errors, flush=True)
            elif kind == "summary":
                summary = record
                print(line, file=log, flush=True)
            elif kind == "verbose_status":
                continue
            else:
                print(line, file=errors if kind == "exit_error" else log, flush=True)
        returncode = process.wait()
    except BaseException:
        process.kill()
        process.wait()
        raise
    finally:
        process.stdout.close()
    snapshot_id = (summary or {}).get("snapshot_id") or None
    if warning_count > len(sample):
        print(f"{timestamp()} Restic reported {warning_count} errors; {len(sample)} shown above.", file=errors, flush=True)
    if returncode == 0 or (returncode == RESTIC_SOURCE_READ_WARNING and snapshot_id):
        return {"snapshot_id": snapshot_id, "exit_code": returncode,
                "warning_count": warning_count, "warning_sample": sample,
                "summary": {key: value for key, value in (summary or {}).items() if key != "message_type"}}
    detail = f" ({warning_count} errors; first: {sample[0]})" if sample else ""
    if returncode == RESTIC_SOURCE_READ_WARNING:
        raise RuntimeError(f"restic backup exited with status 3 without reporting a snapshot{detail}")
    raise RuntimeError(f"restic backup exited with status {returncode}{detail}")


def run(config, state, prepare_only=False):
    roots = [Path(p).expanduser().absolute() for p in config.get("sources", [])] or default_roots()
    # State directories are discovered at run time so new applications and services need no configuration.
    roots += [path for path in state_roots() if path not in roots]
    patterns, problems = exclusion_patterns()
    for problem in problems:
        print(f"{timestamp()} {problem}", file=sys.stderr, flush=True)
    environment = None if prepare_only else restic_environment(config, state)
    try:
        roots, manifest = prepare(roots, state, patterns)
        manifest["exclusion_problems"] = problems
        manifest["excluded_state_directories"] = dict(EXCLUDED_STATE_DIRECTORIES)
        manifest["missed_state_directories"] = audit_coverage(manifest)["directories"]["missed"]
        save_json(state / "manifest.json", manifest)
        if prepare_only:
            return manifest
        binary = config.get("restic", "/opt/homebrew/bin/restic")
        # Do not initialize on generic network/authentication failures. Exit 10 means no repository.
        probe = subprocess.run([binary, "cat", "config"], env=environment, capture_output=True)
        if probe.returncode == 10:
            subprocess.run([binary, "init"], env=environment, check=True)
        elif probe.returncode:
            raise RuntimeError(f"Restic repository could not be opened (exit {probe.returncode})")
        # By default Restic compares files only with a snapshot that already has every path given here, so
        # one new state directory made it read every file again. Select the parent by host and tag instead.
        arguments = [binary, "backup", "--json", "--host", "walle", "--tag", "agent-data",
                     "--group-by", "host,tags",
                     "--exclude-file", str(state / "exclusions.txt"), *map(str, roots),
                     str(state / "sqlite"), str(state / "manifest.json")]
        arguments += [str(path) for path in [state / "config.json", state / "configuration-backups"] if path.exists()]
        manifest["backup"] = run_restic_backup(arguments, environment)
        manifest["completed_at"] = timestamp()
        manifest["repository"] = environment["RESTIC_REPOSITORY"]
        return manifest
    finally:
        # Staged copies duplicate live databases; after an upload or a failure
        # they only consume disk. --prepare-only keeps them for inspection.
        if not prepare_only:
            remove_staging(state)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=STATE)
    parser.add_argument("--configure", action="store_true")
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--audit-coverage", action="store_true",
                        help="Compare ~/.local/state with the last manifest; exit 1 if a directory was missed")
    parser.add_argument("--restic", nargs=argparse.REMAINDER, help="Run a Restic inspection or restore command")
    args = parser.parse_args()
    if args.audit_coverage:
        # Read-only: runs without the lock so it works while a backup is in progress.
        manifest_path = args.state / "manifest.json"
        if not manifest_path.is_file():
            print(f"No backup manifest at {manifest_path}", file=sys.stderr)
            return 1
        report = audit_coverage(json.loads(manifest_path.read_text()))
        print(json.dumps(report, indent=2))
        return 1 if report["directories"]["missed"] else 0
    args.state.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (args.state / "run.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("A backup is already running.")
            return 0
        if args.configure:
            configure()
            return 0
        config_path = args.state / "config.json"
        config = json.loads(config_path.read_text()) if config_path.exists() else {}
        if args.restic:
            return subprocess.run([config.get("restic", "/opt/homebrew/bin/restic"), *args.restic],
                                  env=restic_environment(config, args.state)).returncode
        result = {"started_at": timestamp(), "status": "running"}
        save_json(args.state / "last-run.json", result)
        try:
            manifest = run(config, args.state, args.prepare_only)
            result.update(status="prepared" if args.prepare_only else "completed", finished_at=timestamp(),
                          databases=len(manifest["databases"]), sources=manifest["sources"])
            warnings = {}
            backup_result = manifest.get("backup") or {}
            if backup_result:
                result.update(snapshot_id=backup_result["snapshot_id"], restic_exit_code=backup_result["exit_code"])
            if backup_result.get("warning_count"):
                warnings["unreadable_source_files"] = {"count": backup_result["warning_count"],
                                                       "sample": backup_result["warning_sample"]}
            for key in ["unsnapshotted_databases", "vanished_databases", "exclusion_problems",
                        "missed_state_directories"]:
                if manifest.get(key):
                    warnings[key] = manifest[key]
            if warnings:
                result["warnings"] = warnings
                print(f"Backup {result['status']} with warnings: {', '.join(sorted(warnings))}", file=sys.stderr)
        except Exception as error:
            result.update(status="failed", finished_at=timestamp(), error=str(error))
            print(f"Backup failed: {error}", file=sys.stderr)
            return 1
        finally:
            save_json(args.state / "last-run.json", result)
        return 0


if __name__ == "__main__":
    sys.exit(main())
