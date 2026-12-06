"""Install the shared, locked Python runtime for the workstation notification services."""

import os
from pathlib import Path
import shutil
import subprocess


def install_runtime():
    project = Path(__file__).resolve().parents[1]
    runtime = Path.home() / ".local/share/workstation/notification-runtime"
    uv = shutil.which("uv")
    if not uv:
        raise ValueError("Install uv before installing the notification services.")
    subprocess.run(
        [uv, "sync", "--locked", "--project", str(project), "--no-dev"],
        env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(runtime)},
        check=True,
    )
    return str(runtime / "bin/python")
