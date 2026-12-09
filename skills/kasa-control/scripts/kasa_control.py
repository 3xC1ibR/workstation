"""Supply local credentials to the dependency-locked upstream Kasa command."""

from __future__ import annotations

import argparse
import getpass
import importlib.metadata
import json
import os
from pathlib import Path
import stat
import sys
import tempfile


def state_directory() -> Path:
    configured = os.environ.get("KASA_CONTROL_STATE_DIRECTORY")
    return Path(configured).expanduser() if configured else Path.home() / ".local/state/kasa-control"


def credentials_path() -> Path:
    return state_directory() / "credentials.json"


def load_credentials() -> dict[str, str] | None:
    path = credentials_path()
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with os.fdopen(descriptor) as handle:
        details = os.fstat(handle.fileno())
        if not stat.S_ISREG(details.st_mode) or details.st_uid != os.getuid() or details.st_mode & 0o077:
            raise ValueError("Credential file must be a regular file owned by this user with mode 600.")
        try:
            data = json.load(handle)
        except (ValueError, UnicodeError):
            raise ValueError("Credential file is invalid; run configure again.") from None
    if not isinstance(data, dict) or any(not isinstance(data.get(key), str) or not data[key] for key in ("username", "password")):
        raise ValueError("Credential file is incomplete; run configure again.")
    return {key: data[key] for key in ("username", "password")}


def save_credentials(username: str, password: str) -> None:
    directory = state_directory()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.chmod(0o700)
    descriptor, temporary_path = tempfile.mkstemp(prefix=".credentials-", dir=directory)
    try:
        with os.fdopen(descriptor, "w") as handle:
            json.dump({"username": username, "password": password}, handle)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, credentials_path())
    finally:
        Path(temporary_path).unlink(missing_ok=True)


def command_environment() -> dict[str, str]:
    environment = dict(os.environ)
    username = environment.get("KASA_USERNAME")
    password = environment.get("KASA_PASSWORD")
    if bool(username) != bool(password):
        raise ValueError("Set both KASA_USERNAME and KASA_PASSWORD, or neither to use saved credentials.")
    if not username:
        credentials = load_credentials()
        if credentials:
            environment["KASA_USERNAME"] = credentials["username"]
            environment["KASA_PASSWORD"] = credentials["password"]
    return environment


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("configure", help="Enter TP-Link credentials privately in your Terminal.")
    commands.add_parser("doctor", help="Check the installation without displaying secrets.")
    recorder = commands.add_parser("record", add_help=False, help="Record plug measurements without changing power.")
    recorder.add_argument("arguments", nargs=argparse.REMAINDER)
    if len(sys.argv) > 1 and sys.argv[1] == "record":
        from power_recorder import main as record_main
        return record_main(sys.argv[2:])
    upstream = commands.add_parser("run", add_help=False, help="Run the upstream kasa command with local credentials.")
    upstream.add_argument("arguments", nargs=argparse.REMAINDER)
    # Preserve upstream options, including --help, exactly as supplied.
    if len(sys.argv) > 1 and sys.argv[1] == "run":
        environment = command_environment()
        os.execve(sys.executable, [sys.executable, "-m", "kasa.cli", *sys.argv[2:]], environment)
    arguments = parser.parse_args()
    if arguments.command == "configure":
        if not sys.stdin.isatty():
            raise ValueError("Run configure in your own interactive Terminal; credentials are not accepted as arguments.")
        username = input("TP-Link account email: ").strip()
        password = getpass.getpass("TP-Link account password (hidden): ")
        if not username or not password:
            raise ValueError("An account email and password are both required.")
        save_credentials(username, password)
        print("Credentials saved with owner-only permissions. Use run discover list to verify device access.")
    elif arguments.command == "doctor":
        environment = command_environment()
        print(json.dumps({
            "python_kasa_version": importlib.metadata.version("python-kasa"),
            "credentials_configured": bool(environment.get("KASA_USERNAME") and environment.get("KASA_PASSWORD")),
            "credentials_file_present": credentials_path().exists(),
        }, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError) as error:
        print(f"kasa-control: {error}", file=sys.stderr)
        raise SystemExit(2) from None
