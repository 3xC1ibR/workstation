#!/usr/bin/env python3
"""Capture desktop and phone screenshots of the personal application directory in light and dark themes."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess

CHROME_CANDIDATES = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "google-chrome",
    "chromium",
]


def find_chrome() -> str:
    for candidate in [os.environ.get("CHROME")] + CHROME_CANDIDATES:
        if candidate and (Path(candidate).exists() or shutil.which(candidate)):
            return candidate
    raise SystemExit("Chrome or Chromium not found.")


def capture_url(chrome: str, url: str, output: Path, width: int, height: int, theme: str) -> None:
    scheme = "1" if theme == "light" else "0"
    subprocess.run(
        [
            chrome,
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            f"--blink-settings=preferredColorScheme={scheme}",
            f"--window-size={width},{height}",
            "--virtual-time-budget=2500",
            f"--screenshot={output}",
            url,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=60,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("url", help="URL to capture (for example http://127.0.0.1:8768/).")
    parser.add_argument("--out", required=True, help="Output directory for PNG screenshots.")
    args = parser.parse_args()

    chrome = find_chrome()
    out_dir = Path(args.out).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    # Desktop captures (1280x960)
    for theme in ("light", "dark"):
        capture_url(chrome, args.url, out_dir / f"desktop-{theme}.png", 1280, 960, theme)

    # Phone captures (390x844)
    for theme in ("light", "dark"):
        capture_url(chrome, args.url, out_dir / f"phone-{theme}.png", 390, 844, theme)

    print(f"Captured screenshots to {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
