"""Shared light names, room selection and verified changes for Govee lights."""

import argparse
import fcntl
import json
import logging.handlers
import os
import re
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from govee_lan import ControlError, connection

STATE = Path.home() / ".local" / "state" / "govee-control"
OPERATIONS = {"register", "discover", "status", "set"}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse errors may echo arbitrary input. Keep the ledger free of arguments.
        raise ControlError(
            "Invalid arguments. Run govee-control --help or the command with --help."
        )


def arguments(argv):
    parser = Parser(prog="govee-control", description=__doc__)
    commands = parser.add_subparsers(required=True, dest="operation")
    commands.add_parser("discover", help="Find Govee devices on this LAN without changing them")
    register = commands.add_parser("register", help="Save a confirmed light by device ID")
    register.add_argument("identifier", type=str.upper)
    register.add_argument("name")
    register.add_argument("--room")
    targets = "Registered light name, @room or all"
    status = commands.add_parser("status", help="Read state")
    status.add_argument("targets", nargs="*", help=targets)
    command = commands.add_parser("set", help="Apply and verify changes")
    command.add_argument("targets", nargs="+", help=targets)
    command.add_argument("--power", choices=("on", "off"))
    command.add_argument("--brightness", type=int, metavar="1-100")
    color = command.add_mutually_exclusive_group()
    color.add_argument("--kelvin", type=int, metavar="2000-9000")
    color.add_argument("--rgb", type=str.upper, metavar="RRGGBB")
    command.add_argument(
        "--dry-run", action="store_true", help="Check targets and show changes without sending them"
    )
    options = parser.parse_args(argv)
    if options.operation == "register":
        for label in (options.name, options.room):
            if label is not None and (
                label == "all" or not re.fullmatch(r"[a-z][a-z0-9-]{0,47}", label)
            ):
                raise ControlError(
                    "Use lowercase names with letters, digits and hyphens. 'all' is reserved."
                )
    if options.operation == "set":
        if options.brightness is not None and not 1 <= options.brightness <= 100:
            raise ControlError("Brightness must be between 1 and 100")
        if options.kelvin is not None and not 2000 <= options.kelvin <= 9000:
            raise ControlError("White temperature must be between 2000 and 9000 K")
        if options.rgb is not None and not re.fullmatch("[0-9A-F]{6}", options.rgb):
            raise ControlError("RGB requires six hexadecimal digits")
        options.changes = {
            key: value
            for key in ("power", "kelvin", "rgb", "brightness")
            if (value := getattr(options, key)) is not None
        }
        if not options.changes or (options.power == "off" and len(options.changes) > 1):
            raise ControlError("Specify settings for the light or request only --power off")
    return options


def read_registry():
    path = STATE / "lights.json"
    if not path.exists():
        return {}
    registry = json.loads(path.read_text())
    if (
        not isinstance(registry, dict)
        or any(
            not isinstance(light, dict)
            or not all(isinstance(light.get(key), str) for key in ("name", "model"))
            for light in registry.values()
        )
        or len({light["name"] for light in registry.values()}) != len(registry)
    ):
        raise ControlError("Invalid or ambiguous light registry")
    return registry


def read_state(network, identifier, model):
    state = network.status(identifier)
    if model == "H6076":
        # The lamps can return white and a temperature unrelated to the visible color.
        state.pop("rgb", None)
        state.pop("kelvin", None)
        state["color"] = "unknown"
    return state


def register(network, models, registry, options):
    identifier = options.identifier
    if identifier not in models:
        raise ControlError("Device ID did not answer discovery")
    for previous_id, light in registry.items():
        if light["name"] == options.name and previous_id != identifier:
            raise ControlError("This name is already assigned to another light")
    previous = registry.get(identifier, {})
    if previous.get("model", models[identifier]) != models[identifier]:
        raise ControlError("Model differs from registration")
    state = read_state(network, identifier, models[identifier])
    if "brightness" not in state:
        raise ControlError("This device did not report a light brightness")
    light = {"name": options.name, "model": models[identifier], "room": options.room}
    registry[identifier] = light
    temporary = STATE / "lights.json.tmp"
    temporary.write_text(json.dumps(registry, indent=2, sort_keys=True) + "\n")
    temporary.replace(STATE / "lights.json")
    return {"registered": light, "state": state}


def select(registry, targets):
    if not registry:
        raise ControlError("No registered lights. Run discover and register each confirmed light.")
    if "all" in targets and len(targets) != 1:
        raise ControlError("Use all on its own")
    selected = {}
    for target in targets or ["all"]:
        matches = {
            key: light
            for key, light in registry.items()
            if target == "all"
            or target == light["name"]
            or (target.startswith("@") and light.get("room") == target[1:])
        }
        if not matches:
            raise ControlError("Unknown light or room. Run discover to see registered names.")
        selected.update(matches)
    return selected


def send_changes(network, identifier, current, changes):
    for setting, value in changes.items():
        if current.get(setting) != value:
            network.change(identifier, setting, value)


def compare_state(model, state, changes):
    """Report whether a lamp's state shows the requested changes."""
    unverified = set(changes) & {"rgb", "kelvin"} if model == "H6076" else set()
    if any(state.get(key) != changes[key] for key in changes.keys() - unverified):
        return {"state": state, "verified": False, "error": "Reported state differs from request"}
    if unverified:
        return {
            "state": state,
            "verified": False,
            "unverified": sorted(unverified),
            "error": "Color command sent. H6076 color cannot be verified over LAN.",
        }
    return {"state": state, "verified": True}


def apply_changes(network, identifier, model, current, changes):
    send_changes(network, identifier, current, changes)
    for delay in (0.1, 0.35, 0.7):
        time.sleep(delay)
        report = compare_state(model, read_state(network, identifier, model), changes)
        if report["verified"] or report.get("unverified"):
            break
    return report


def diagnostic(error):
    if isinstance(error, ControlError):
        return str(error)
    if isinstance(error, OSError):
        return f"{type(error).__name__} (errno {error.errno})"
    trace = error.__traceback__
    while trace and trace.tb_next:
        trace = trace.tb_next
    if trace:
        location = Path(trace.tb_frame.f_code.co_filename).name
        return f"{type(error).__name__} at {location} line {trace.tb_lineno}"
    return type(error).__name__


def execute(network, options):
    registry = read_registry()
    models = network.discover()
    if options.operation == "discover":
        devices = [
            {
                "id": key,
                **registry.get(key, {}),
                "model": models.get(key, registry.get(key, {}).get("model")),
                "reachable": key in models,
            }
            for key in sorted(models.keys() | registry.keys())
        ]
        result = {"devices": devices, "responding": len(models)}
        if not models:
            result["error"] = (
                "No Govee replies. Check power, shared Wi-Fi and LAN Control for each device."
            )
        for device in devices:
            if device["reachable"]:
                try:
                    device["state"] = read_state(network, device["id"], device["model"])
                except (ControlError, OSError) as error:
                    device["error"] = diagnostic(error)
                    result["error"] = "Discovery succeeded but some status requests failed"
        return result
    if options.operation == "register":
        return register(network, models, registry, options)

    selected = select(registry, options.targets)
    results = {}
    writing = options.operation == "set"
    for identifier, light in selected.items():
        try:
            if identifier not in models:
                raise ControlError("No discovery response")
            if models[identifier] != light["model"]:
                raise ControlError("Device model changed")
            state = read_state(network, identifier, light["model"])
            results[light["name"]] = {"state": state}
            if writing and state["power"] == "off" and options.power is None:
                raise ControlError("Light is off. Include --power on to enable it.")
        except (ControlError, OSError) as error:
            results.setdefault(light["name"], {})["error"] = diagnostic(error)

    result = {"lights": results}
    if any("error" in entry for entry in results.values()):
        result["error"] = "Preflight failed. No changes sent." if writing else "Incomplete status"
        return result
    if not writing:
        return result
    result.update(requested=options.changes, dry_run=options.dry_run)
    if options.dry_run:
        return result
    for identifier, light in selected.items():
        name = light["name"]
        try:
            results[name] = apply_changes(
                network, identifier, light["model"], results[name]["state"], options.changes
            )
        except (ControlError, OSError) as error:
            results[name] = {"verified": False, "error": diagnostic(error)}
    if not all(entry["verified"] for entry in results.values()):
        result["error"] = "Some changes are unconfirmed. Check individual results before retrying."
    return result


def record_failure(operation, result):
    event = {
        "timestamp": datetime.now(UTC).isoformat(),
        "surface": "govee-control",
        "operation": operation,
        "error": result["error"],
        "discovery_failures": [
            {"model": device["model"], "error": device["error"]}
            for device in result.get("devices", [])
            if "error" in device
        ],
        "failures": {
            name: entry["error"]
            for name, entry in result.get("lights", {}).items()
            if "error" in entry
        },
    }
    handler = logging.handlers.RotatingFileHandler(
        STATE / "failures.jsonl", maxBytes=256_000, backupCount=2
    )
    try:
        handler.emit(logging.makeLogRecord({"msg": json.dumps(event)}))
    finally:
        handler.close()


def main(argv):
    os.umask(0o077)
    operation = argv[0] if argv and argv[0] in OPERATIONS else "arguments"
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (STATE / "controller.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            options = arguments(argv)
            with connection() as network:
                result = execute(network, options)
        except Exception as error:  # noqa: BLE001 - record unexpected CLI failures without raw input
            result = {"error": diagnostic(error)}
        if "error" in result:
            record_failure(operation, result)
    print(json.dumps(result, indent=2))
    return int("error" in result)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
