"""Household device access with recoverable, single-device timed pauses."""
import argparse
import datetime as dt
import functools
import json
import os
import plistlib
import re
import subprocess
import sys
import time
from pathlib import Path

from zoneinfo import ZoneInfo

from router_access import AccessError, FocusError, INFRASTRUCTURE, MAC, SESSION_LOCK, SHARED_STATE, change_rule, lock, parse_policy, read_access_table, read_attached_policies, read_policy, save

STATE = Path.home() / ".local/state/nighthawk-access"
PENDING = STATE / "pending"
DEVICES = STATE / "devices.json"
JOB = "local.nighthawk-access.restore"
INSTALLED = Path.home() / ".agents/skills/nighthawk-access/scripts/nighthawk_access.py"
TAILSCALE = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
ALIASES = ("ipad", "fone")


def read_json(path):
    return json.loads(path.read_text())


def audit(operation, alias, **fields):
    with lock(STATE / "log.lock"):
        log = STATE / "operations.jsonl"
        if log.exists() and log.stat().st_size >= 524288:
            log.replace(log.with_suffix(".previous.jsonl"))
        with log.open("a") as stream:
            print(json.dumps(dict(time=dt.datetime.now(dt.timezone.utc).isoformat(),
                                  operation=operation, device=alias, **fields)), file=stream, flush=True)
            os.fsync(stream.fileno())


def device_for(alias):
    entry = read_json(DEVICES)[alias]
    if not MAC.fullmatch(entry["mac"]) or entry["mac"] in INFRASTRUCTURE.values():
        raise AccessError("invalid-device-registration")
    return entry


def identify(alias, device, policy):
    if not policy["connected"] or str(policy["name"]).casefold() != device["name"].casefold():
        return False
    result = subprocess.run([TAILSCALE, "ping", "--c", "4", "--timeout=2s", device["peer"]],
                            capture_output=True, text=True, timeout=15)
    direct = r"\bvia " + re.escape(policy["ip"]) + r":\d+ in "
    if not re.search(direct, result.stdout):
        return False
    devices = read_json(DEVICES)
    devices[alias]["verified"] = True
    save(DEVICES, devices)
    return True


@functools.cache
def boot_id():
    return subprocess.check_output(["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"], text=True).strip()


def due(entry):
    return (time.time() >= entry["until"] or time.time() < entry["created"] or
            boot_id() != entry["boot"] or time.monotonic() >= entry["monotonic_until"])


def install_recovery():
    PENDING.mkdir(parents=True, mode=0o700, exist_ok=True)
    domain = f"gui/{os.getuid()}"
    plist = Path.home() / "Library/LaunchAgents" / (JOB + ".plist")
    definition = {"Label": JOB, "ProgramArguments": ["/usr/bin/caffeinate", "-i", sys.executable,
                  "-B", str(INSTALLED), "recover"], "QueueDirectories": [str(PENDING)],
                  "ThrottleInterval": 30, "ProcessType": "Background"}
    if not INSTALLED.is_file():
        raise AccessError("install-shared-skill-before-pausing")
    if not plist.exists():
        plist.parent.mkdir(parents=True, exist_ok=True)
        with plist.open("xb") as stream:
            plistlib.dump(definition, stream)
    if plistlib.loads(plist.read_bytes()) != definition:
        raise AccessError("existing-recovery-job-definition-differs")
    result = subprocess.run(["/bin/launchctl", "print", domain + "/" + JOB], capture_output=True)
    if result.returncode:
        subprocess.run(["/bin/launchctl", "bootstrap", domain, str(plist)], check=True, capture_output=True)
    subprocess.run(["/bin/launchctl", "print", domain + "/" + JOB], check=True, capture_output=True)


def apply_and_verify(device, rule):
    try:
        change_rule(device, rule)
    except Exception as error:
        # A transport error can arrive after the router accepted the request.
        audit("write-response", device["name"], rule=rule, diagnostic=type(error).__name__)
        if rule == "Allow":
            raise AccessError("restore-write-unacknowledged") from error
    expected = {"Block": "Blocked", "Allow": "Allowed"}[rule]
    for _ in range(2):
        policy = read_policy(device["mac"])
        if policy["rule"] == expected and (rule == "Allow" or policy["enabled"]):
            return policy
    raise AccessError("router-did-not-confirm-" + rule.lower())


def pause(alias, minutes):
    device = device_for(alias)
    if minutes < 1:
        raise AccessError("positive-duration-required")
    policy = read_policy(device["mac"])
    if (not policy["enabled"] or not policy["connected"] or policy["rule"] != "Allowed"
            or policy["name"].casefold() != device["name"].casefold() or policy["ip"] in INFRASTRUCTURE):
        raise AccessError("expected-device-must-be-attached-and-allowed-with-access-control-on")
    if not device["verified"] and not identify(alias, device, policy):
        raise AccessError("home-network-identity-unverified")
    path = PENDING / (alias + ".json")
    if path.exists() or (SHARED_STATE / "pending.json").exists():
        raise AccessError("existing-pause-or-recovery")
    install_recovery()
    now = time.time()
    duration = 60 * minutes
    try:
        expiry = dt.datetime.fromtimestamp(now + duration, dt.timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError) as error:
        raise AccessError("duration-outside-supported-range") from error
    entry = dict(mac=device["mac"], name=device["name"], created=now, until=now + duration,
                 monotonic_until=time.monotonic() + duration, boot=boot_id())
    save(path, entry)
    try:
        observed = apply_and_verify(device, "Block")
        if due(entry):
            raise AccessError("deadline-passed-during-verification")
        audit("pause", alias, rule=observed["rule"], until=entry["until"])
    except BaseException:
        # Uncertain writes must become eligible for immediate restoration.
        entry["until"] = 0
        save(path, entry)
        raise
    return dict(device=alias, rule=observed["rule"], restore_at_utc=expiry)


def restore(alias):
    path = PENDING / (alias + ".json")
    if not path.exists():
        return dict(device=alias, result="no-skill-owned-pause")
    entry = read_json(path)
    if entry["mac"] in INFRASTRUCTURE.values() or not MAC.fullmatch(entry["mac"]):
        raise AccessError("invalid-recovery-record")
    entry["until"] = 0
    save(path, entry)
    policy = apply_and_verify(entry, "Allow")
    audit("restore", alias, rule=policy["rule"], master_enabled=policy["enabled"])
    path.unlink()
    return dict(device=alias, rule=policy["rule"], verified=True)


def recover():
    retry_at = {}
    while True:
        pending = [alias for alias in ALIASES if (PENDING / (alias + ".json")).exists()]
        if not pending:
            return
        for alias in pending:
            if time.monotonic() < retry_at.get(alias, 0):
                continue
            path = PENDING / (alias + ".json")
            try:
                if path.exists() and due(read_json(path)):
                    with lock(SESSION_LOCK, timeout=180):
                        if path.exists() and due(read_json(path)):
                            restore(alias)
            except FileNotFoundError:
                if path.exists():
                    raise
            except Exception as error:
                audit("recovery", alias, diagnostic=type(error).__name__)
                retry_at[alias] = time.monotonic() + 30
        time.sleep(2)


def summary(if_configured=False):
    if not DEVICES.is_file():
        if if_configured:
            return {"status": "unconfigured"}
        raise AccessError("unconfigured-device-registrations")
    registered = read_json(DEVICES)
    entries = {alias: device_for(alias) for alias in ALIASES if alias in registered}
    if not entries:
        if if_configured:
            return {"status": "unconfigured"}
        raise AccessError("unconfigured-device-registrations")
    # The attached-device list settles which devices are connected. The HTML access
    # list adds only the rule of a disconnected device, and the router often refuses
    # it or stops answering for up to 16 seconds while every other reader waits for
    # the session lock. It is read here only when the attached-device list fails.
    table_html = None
    try:
        master_enabled, attached = read_attached_policies()
    except AccessError:
        master_enabled, attached = None, {}
        table_html = read_access_table()
    devices = {}
    for alias, entry in entries.items():
        normalized = entry["mac"].upper()
        if normalized in attached:
            policy = attached[normalized]
            master_enabled = policy["enabled"]
        elif table_html is not None:
            policy = parse_policy(table_html, normalized)
            master_enabled = policy["enabled"]
        else:
            offline_rule = "Blocked" if (PENDING / (alias + ".json")).exists() else (
                "Allowed" if master_enabled is False else "Unknown"
            )
            policy = {"enabled": master_enabled, "connected": False, "rule": offline_rule}
        devices[alias] = {
            "connected": policy["connected"],
            "rule": policy["rule"],
            "home_identity_verified": bool(entry.get("verified")),
        }
    return {
        "status": "ok",
        "sampled_ct": dt.datetime.now(ZoneInfo("America/Chicago")).strftime("%Y-%m-%d %H:%M:%S CT"),
        "access_control_enabled": master_enabled,
        "devices": devices,
        "interpretation_note": (
            "Home Wi-Fi router attachment only ('fone' is the user's iPhone; 'ipad' is the user's iPad). "
            "Connected means associated with home Wi-Fi, not actively in hand; disconnected on 'fone' can mean "
            "away from home or Wi-Fi turned off while on cellular."
        ),
    }


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("status", "identify", "pause", "restore"):
        cmd = commands.add_parser(action)
        cmd.add_argument("device", choices=ALIASES)
        if action == "pause":
            cmd.add_argument("--minutes", type=int, required=True)
    summary_cmd = commands.add_parser("summary")
    summary_cmd.add_argument("--if-configured", action="store_true")
    commands.add_parser("install-recovery")
    commands.add_parser("recover", help="launchd recovery worker")
    args = parser.parse_args()
    alias = getattr(args, "device", None)
    try:
        if args.action == "recover":
            recover()
            return 0
        lock_timeout = 15 if args.action == "summary" else 180
        with lock(SESSION_LOCK, timeout=lock_timeout):
            if args.action == "install-recovery":
                install_recovery()
                result = {"recovery_job_loaded": True}
            elif args.action == "summary":
                result = summary(if_configured=args.if_configured)
            elif args.action == "pause":
                result = pause(alias, args.minutes)
            elif args.action == "restore":
                result = restore(alias)
            else:
                device = device_for(alias)
                policy = read_policy(device["mac"])
                matched_now = identify(alias, device, policy) if args.action == "identify" else None
                result = dict(device=alias, mac=device["mac"], **policy, tailnet_peer=device["peer"],
                              home_identity_verified=bool(device["verified"] or matched_now))
                if args.action == "identify":
                    result["direct_peer_match_now"] = matched_now
        print(json.dumps(result, indent=2))
        return 0
    except Exception as error:
        message = str(error) if isinstance(error, (AccessError, FocusError)) else type(error).__name__
        audit(args.action, alias, diagnostic=message)
        print(json.dumps({"operation":args.action, "device":alias, "error":message}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
