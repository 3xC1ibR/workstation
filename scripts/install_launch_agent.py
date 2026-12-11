#!/usr/bin/env python3
"""Install or reload one of this repository's LaunchAgents from launchd/<label>.plist.

    install_launch_agent.py com.rquinonez.disk-capacity            install and load
    install_launch_agent.py com.rquinonez.disk-capacity --start    also run it once now

The definition is copied to ~/Library/LaunchAgents, its log directories are created (launchd does not create
them), any loaded copy is unloaded, and the new one is loaded and confirmed.
"""
import argparse
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import time

DEFINITIONS = Path(__file__).resolve().parents[1] / "launchd"


def install(label, *, start=False, definitions=DEFINITIONS, agents=None, run=subprocess.run, uid=None):
    agents = Path(agents) if agents else Path.home() / "Library/LaunchAgents"
    uid = os.getuid() if uid is None else uid
    source = Path(definitions) / f"{label}.plist"
    if "/" in label or not source.is_file():
        raise ValueError(f"No LaunchAgent definition at {source}.")
    definition = plistlib.loads(source.read_bytes())
    if definition.get("Label") != label:
        raise ValueError(f"{source} declares the label {definition.get('Label')!r}, not {label!r}.")
    for name in ("StandardOutPath", "StandardErrorPath"):
        if definition.get(name):
            Path(definition[name]).parent.mkdir(parents=True, exist_ok=True)
    agents.mkdir(parents=True, exist_ok=True)
    destination = agents / source.name
    pending = destination.with_name(destination.name + ".pending")
    shutil.copyfile(source, pending)
    os.replace(pending, destination)
    domain, service = f"gui/{uid}", f"gui/{uid}/{label}"
    if run(["launchctl", "print", service], capture_output=True).returncode == 0:
        run(["launchctl", "bootout", service], capture_output=True)
    for _ in range(20):                          # bootout returns before the previous instance has fully left
        loaded = run(["launchctl", "bootstrap", domain, str(destination)], capture_output=True, text=True)
        if loaded.returncode == 0:
            break
        time.sleep(0.25)
    else:
        raise RuntimeError(f"launchctl could not load {label}: {loaded.stderr.strip()}")
    if run(["launchctl", "print", service], capture_output=True).returncode != 0:
        raise RuntimeError(f"{label} was loaded but launchd does not report it.")
    if start:
        run(["launchctl", "kickstart", service], check=True, capture_output=True)
    return destination


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("label", help="The LaunchAgent label, which is also the definition's file name.")
    parser.add_argument("--start", action="store_true", help="Run the job once after loading it.")
    options = parser.parse_args(arguments)
    try:
        destination = install(options.label, start=options.start)
    except (ValueError, RuntimeError, OSError, subprocess.CalledProcessError) as error:
        parser.error(str(error))
    print(f"Loaded {options.label} from {destination}" + (" and started it." if options.start else "."))
    return 0


if __name__ == "__main__":
    sys.exit(main())
