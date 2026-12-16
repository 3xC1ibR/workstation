"""Test-wide safety: no test may load, unload or start a real LaunchAgent.

The Operations view drives launchctl through an injectable runner. Every test
must inject a fake runner; this guard replaces the real command and detached
launchers so a missing injection fails loudly instead of touching launchd.
"""
from __future__ import annotations

from pathlib import Path
import os
import subprocess
import sys

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import launch_agents  # noqa: E402

MUTATING_VERBS = {"bootstrap", "bootout", "kickstart", "kill", "load", "unload", "enable", "disable", "start", "stop", "remove", "submit"}


@pytest.fixture(autouse=True)
def forbid_real_launchctl(monkeypatch):
    real_execute = launch_agents.execute_command

    def guarded_execute(arguments):
        if arguments and Path(arguments[0]).name == "launchctl" and len(arguments) > 1 and arguments[1] in MUTATING_VERBS:
            raise AssertionError(f"A test attempted to run a real launchctl mutation: {arguments}")
        return real_execute(arguments)

    def forbidden_detached(arguments):
        raise AssertionError(f"A test attempted to start a detached command: {arguments}")

    monkeypatch.setattr(launch_agents, "execute_command", guarded_execute)
    monkeypatch.setattr(launch_agents, "launch_detached", forbidden_detached)
    yield


@pytest.fixture(autouse=True)
def forbid_real_agent_coord(monkeypatch):
    """Fail the test even if a background worker catches the subprocess error."""
    original = subprocess.Popen
    attempts = []

    def guarded_process(args, *arguments, **options):
        command = args if isinstance(args, (str, bytes, os.PathLike)) else args[0]
        executable = os.fsdecode(options.get("executable") or command)
        if (Path(executable).name == "agent-coord"
                or executable == os.getenv("PERSONAL_APPLICATIONS_AGENT_COORD")):
            attempts.append(executable)
            raise AssertionError("Tests must inject a coordination runner or disable feedback dispatch.")
        return original(args, *arguments, **options)

    monkeypatch.setattr(subprocess, "Popen", guarded_process)
    yield
    assert not attempts, "A test attempted to run agent-coord."
