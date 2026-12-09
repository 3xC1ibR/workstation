"""Test-wide safety: no test may load, unload or start a real LaunchAgent.

The Operations view drives launchctl through an injectable runner. Every test
must inject a fake runner; this guard replaces the real command and detached
launchers so a missing injection fails loudly instead of touching launchd.
"""
from __future__ import annotations

from pathlib import Path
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
