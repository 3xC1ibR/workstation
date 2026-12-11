#!/usr/bin/env python3
"""Configure macOS Spotlight Search Privacy exclusions for code, agent state, and caches."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import sys
from typing import Iterable, Protocol

CF_STRING_ENCODING_UTF8 = 0x08000100

HOME_STATIC_DIRECTORIES: tuple[str, ...] = (
    # Developer workspace roots (when present under ~)
    "Code",
    "Projects",
    "repos",
    "src",
    "datasets",
    "go",
    "miniforge3",
    "node_modules",
    # Agent harnesses, transcripts, SQLite WALs, and runtime state
    ".agents",
    ".beads",
    ".canvas-browser",
    ".claude",
    ".codex",
    ".copilot",
    ".cursor",
    ".dspy_cache",
    ".gemini",
    ".kimi",
    ".kimi-code",
    ".local",
    ".modelscope",
    ".ollama",
    ".vscode",
    ".vscode-shared",
    # Compilers, language toolchains, virtual environments, and package/container caches
    ".bun",
    ".cache",
    ".cargo",
    ".colima",
    ".conda",
    ".docker",
    ".dolt",
    ".gradle",
    ".m2",
    ".npm",
    ".npm-global",
    ".pnpm-store",
    ".pyenv",
    ".rustup",
    ".semgrep",
    ".terraform.d",
    ".wdm",
    ".yarn",
    # macOS developer build outputs, caches, and logs (never ~/Library as a whole)
    "Library/Caches",
    "Library/Developer",
    "Library/Logs",
)

HOME_GLOB_PATTERNS: tuple[str, ...] = (
    ".ramble-*",
    "zellij-recovery-*",
)

OPT_STATIC_DIRECTORIES: tuple[str, ...] = (
    "projects",
    "homebrew",
)


class SpotlightBackend(Protocol):
    """Interface to macOS Metadata.framework Spotlight exclusion list."""

    def list_exclusions(self) -> list[str]: ...

    def set_exclusion(self, path: str, exclude: bool = True) -> int: ...


class CoreServicesSpotlightBackend:
    """Native ctypes binding to Metadata.framework _MDCopyExclusionList / _MDSetExclusion."""

    def __init__(self) -> None:
        self._cf = ctypes.CDLL(
            "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
        )
        self._md = ctypes.CDLL(
            "/System/Library/Frameworks/CoreServices.framework/Frameworks/Metadata.framework/Metadata"
        )

        self._cf.CFArrayGetCount.argtypes = [ctypes.c_void_p]
        self._cf.CFArrayGetCount.restype = ctypes.c_long
        self._cf.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
        self._cf.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
        self._cf.CFStringGetCString.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_long,
            ctypes.c_uint32,
        ]
        self._cf.CFStringGetCString.restype = ctypes.c_bool
        self._cf.CFStringCreateWithCString.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_uint32,
        ]
        self._cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        self._cf.CFRelease.argtypes = [ctypes.c_void_p]

        self._md._MDCopyExclusionList.argtypes = []
        self._md._MDCopyExclusionList.restype = ctypes.c_void_p
        self._md._MDSetExclusion.argtypes = [ctypes.c_void_p, ctypes.c_bool]
        self._md._MDSetExclusion.restype = ctypes.c_int32

    def list_exclusions(self) -> list[str]:
        array_ref = self._md._MDCopyExclusionList()
        if not array_ref:
            return []
        try:
            count = self._cf.CFArrayGetCount(array_ref)
            buffer = ctypes.create_string_buffer(4096)
            exclusions: list[str] = []
            for index in range(count):
                string_ref = self._cf.CFArrayGetValueAtIndex(array_ref, index)
                if self._cf.CFStringGetCString(
                    string_ref, buffer, len(buffer), CF_STRING_ENCODING_UTF8
                ):
                    exclusions.append(buffer.value.decode("utf-8"))
            return exclusions
        finally:
            self._cf.CFRelease(array_ref)

    def set_exclusion(self, path: str, exclude: bool = True) -> int:
        string_ref = self._cf.CFStringCreateWithCString(
            None, path.encode("utf-8"), CF_STRING_ENCODING_UTF8
        )
        if not string_ref:
            raise RuntimeError(f"Failed to allocate CFString for path: {path}")
        try:
            return int(self._md._MDSetExclusion(string_ref, bool(exclude)))
        finally:
            self._cf.CFRelease(string_ref)


def protected_paths(home: Path) -> set[Path]:
    """Paths that must never be excluded because launchers or user documents rely on them."""
    home_abs = Path(os.path.abspath(home))
    return {
        Path("/"),
        Path("/System"),
        Path("/System/Applications"),
        Path("/Applications"),
        Path("/Library"),
        Path("/Users"),
        home_abs,
        home_abs / "Applications",
        home_abs / "Desktop",
        home_abs / "Documents",
        home_abs / "Downloads",
        home_abs / "Pictures",
        home_abs / "Movies",
        home_abs / "Music",
        home_abs / "Public",
        home_abs / "writing",
        home_abs / "inbox",
        home_abs / "plex_media",
        home_abs / "Library",
        home_abs / "Library/Application Support",
        home_abs / "Library/Metadata",
        home_abs / "Library/PreferencePanes",
        home_abs / "Library/Services",
    }


def validate_candidate_path(candidate: Path, home: Path) -> None:
    """Refuse any path that equals or encloses a protected application or user-document tree."""
    normalized = Path(os.path.abspath(candidate))
    protected = protected_paths(home)
    for guarded in protected:
        if normalized == guarded:
            raise ValueError(f"Refusing to exclude protected path: {normalized}")
        if normalized in guarded.parents:
            raise ValueError(
                f"Refusing to exclude {normalized} because it encloses protected path {guarded}"
            )


def deduplicate_ancestors(paths: Iterable[Path]) -> list[Path]:
    """Drop redundant child paths when a parent directory is already in the target set."""
    ordered = sorted({Path(os.path.abspath(p)) for p in paths}, key=lambda p: (len(p.parts), str(p)))
    kept: list[Path] = []
    for candidate in ordered:
        if any(ancestor in candidate.parents for ancestor in kept):
            continue
        kept.append(candidate)
    return sorted(kept, key=str)


def discover_target_directories(
    home: Path | None = None,
    opt_root: Path | None = None,
) -> tuple[list[Path], list[Path]]:
    """Return (existing_directories, missing_configured_paths) for Spotlight exclusion."""
    home_dir = Path(os.path.abspath(home or Path.home()))
    opt_dir = Path(os.path.abspath(opt_root or Path("/opt")))

    configured: list[Path] = [opt_dir / rel for rel in OPT_STATIC_DIRECTORIES]
    configured.extend(home_dir / rel for rel in HOME_STATIC_DIRECTORIES)

    for pattern in HOME_GLOB_PATTERNS:
        for match in sorted(home_dir.glob(pattern)):
            configured.append(match)

    existing: list[Path] = []
    missing: list[Path] = []
    for candidate in configured:
        validate_candidate_path(candidate, home_dir)
        if candidate.is_symlink():
            continue
        if candidate.is_dir():
            existing.append(Path(os.path.abspath(candidate)))
        else:
            missing.append(Path(os.path.abspath(candidate)))

    return deduplicate_ancestors(existing), sorted(set(missing), key=str)


def configure_exclusions(
    *,
    apply: bool = False,
    home: Path | None = None,
    opt_root: Path | None = None,
    backend: SpotlightBackend | None = None,
    extra_paths: Iterable[Path] = (),
) -> dict[str, object]:
    """Inspect or apply macOS Spotlight Search Privacy exclusions."""
    home_dir = Path(os.path.abspath(home or Path.home()))
    spotlight = backend or CoreServicesSpotlightBackend()
    existing_targets, _ = discover_target_directories(home=home_dir, opt_root=opt_root)

    for extra in extra_paths:
        extra_abs = Path(os.path.abspath(extra))
        validate_candidate_path(extra_abs, home_dir)
        if not extra_abs.is_dir() or extra_abs.is_symlink():
            raise ValueError(f"Extra path must be an existing non-symlink directory: {extra_abs}")
        existing_targets.append(extra_abs)

    targets = [str(p) for p in deduplicate_ancestors(existing_targets)]
    before = sorted(set(spotlight.list_exclusions()))
    before_set = set(before)

    already_excluded = [p for p in targets if p in before_set]
    to_exclude = [p for p in targets if p not in before_set]
    added: list[str] = []
    errors: list[dict[str, object]] = []

    if apply:
        for path in to_exclude:
            status = spotlight.set_exclusion(path, True)
            if status != 0:
                errors.append({"path": path, "os_status": status})
            else:
                added.append(path)
        after = sorted(set(spotlight.list_exclusions()))
        after_set = set(after)
        unverified = [p for p in targets if p not in after_set]
        for missing_path in unverified:
            if not any(err["path"] == missing_path for err in errors):
                errors.append({"path": missing_path, "error": "not_present_after_apply"})
    else:
        after = before

    after_set = set(after)
    missing_exclusions = [p for p in targets if p not in after_set]

    return {
        "mode": "apply" if apply else "dry-run",
        "target_count": len(targets),
        "already_excluded_count": len(already_excluded),
        "added_count": len(added),
        "missing_exclusion_count": len(missing_exclusions),
        "already_excluded": already_excluded,
        "to_exclude": to_exclude,
        "added": added,
        "missing_exclusions": missing_exclusions,
        "active_exclusions": after,
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview missing Spotlight exclusions and change nothing (default).",
    )
    mode.add_argument(
        "--apply",
        action="store_true",
        help="Register all discovered code, agent-state, and cache directories in Spotlight Search Privacy.",
    )
    mode.add_argument(
        "--verify",
        action="store_true",
        help="Exit 0 if all discovered target directories are excluded in Spotlight, else exit 1.",
    )
    parser.add_argument(
        "--path",
        action="append",
        default=[],
        help="Additional existing directory to include in this run (repeatable).",
    )
    options = parser.parse_args(argv)

    result = configure_exclusions(
        apply=bool(options.apply),
        extra_paths=[Path(p) for p in options.path],
    )
    json.dump(result, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")

    if result["errors"]:
        return 1
    if options.verify and result["missing_exclusion_count"] != 0:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
