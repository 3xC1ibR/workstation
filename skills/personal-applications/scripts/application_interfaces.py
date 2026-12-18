"""Read versioned, non-executable personal application interface declarations."""

from pathlib import Path
import json
import re
import shutil


def required_text(section, key):
    value = section.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing or invalid {key}")
    return value


def repository_file(directory, relative):
    if not isinstance(relative, str) or Path(relative).is_absolute():
        raise ValueError("Expected a relative repository file")
    path = (directory / relative).resolve()
    if not path.is_relative_to(directory.resolve()) or not path.is_file():
        raise ValueError(f"Missing repository file or invalid path: {relative}")
    return path


def read_interfaces(directory, *, installed=False):
    path = repository_file(directory, "interfaces.json")
    if path.stat().st_size > 128 * 1024:
        raise ValueError("interfaces.json exceeds 128 KiB")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or type(manifest.get("version")) is not int or manifest["version"] != 1:
        raise ValueError("Expected interfaces.json version 1")
    if required_text(manifest, "owner") != directory.name:
        raise ValueError("owner must match the application directory")
    required_text(manifest, "standalone")
    for key in ("components", "actions", "agent", "history"):
        if not isinstance(manifest.get(key), dict):
            raise ValueError(f"Missing {key} declaration")
    components = manifest["components"]
    required_text(components, "module")
    required_text(components, "example")
    elements = components.get("elements")
    if not isinstance(elements, list) or not elements or not all(
        isinstance(element, str) and element.strip() for element in elements
    ):
        raise ValueError("List the reusable components in components.elements")
    actions = manifest["actions"]
    for key in ("state", "submit"):
        required_text(actions, key)
    operations = actions.get("operations")
    if not isinstance(operations, dict) or not operations:
        raise ValueError("Declare actions.operations")
    for name, spec in operations.items():
        if not name.strip() or not isinstance(spec, dict):
            raise ValueError("Each operation needs a name and description")
        required_text(spec, "description")
    agent = manifest["agent"]
    command = required_text(agent, "command")
    if not re.fullmatch("[a-z0-9][a-z0-9._-]*", command):
        raise ValueError("agent.command must name an executable without arguments")
    skill = repository_file(directory, required_text(agent, "skill"))
    if skill.name != "SKILL.md" or not skill.read_text(encoding="utf-8").startswith("---"):
        raise ValueError("Expected a skill entrypoint with frontmatter")
    if installed:
        link = Path.home() / ".agents/skills" / skill.parent.name
        if not link.is_symlink() or link.resolve() != skill.parent:
            raise ValueError(f"Install {skill.parent.name} as a skill symlink")
        if not shutil.which(command):
            raise ValueError(f"Install {command} on PATH")
    history = manifest["history"]
    required_text(history, "read")
    required_text(history, "cursor")
    for key in ("maxDays", "maxEvents"):
        if type(history.get(key)) is not int or history[key] <= 0:
            raise ValueError(f"history.{key} must be a positive integer")
    tests = manifest.get("verification")
    if not isinstance(tests, list) or not tests:
        raise ValueError("List interface test files in verification")
    for test in tests:
        repository_file(directory, test)
    return manifest


def check_interfaces(report, directory, *, installed=False):
    try:
        manifest = read_interfaces(directory, installed=installed)
    except (ValueError, OSError, RuntimeError, RecursionError) as error:
        report.add("interfaces", "FAIL", str(error))
        return
    report.add("interfaces", "PASS", f"v1 declarations, {len(manifest['components']['elements'])} components, "
               f"{len(manifest['actions']['operations'])} actions, agent and history"
               + ("; skill and command installed" if installed else "") + "; behavior tests separate")
