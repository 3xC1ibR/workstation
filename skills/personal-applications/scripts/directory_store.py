#!/usr/bin/env python3
"""Storage, publishing, state persistence, and automatic discovery for the personal application directory."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import html
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import quote, unquote, urljoin, urlsplit

from directory_icons import (
    CONVENTIONAL_ICON_FILES,
    ICON_FETCH_TIMEOUT_SECONDS,
    MAX_ICON_BYTES,
    choose_icon_href,
    decode_data_uri,
    extract_icon_links,
    sniff_image_type,
)

IDENTIFIER_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
TITLE_PATTERN = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
EXCLUDED_DIRECTORY_NAMES = frozenset({".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", ".DS_Store"})
MAX_STATE_BYTES = 256 * 1024
MAX_SITE_FILES = 2000
MAX_SITE_BYTES = 128 * 1024 * 1024
PROBE_CACHE_SECONDS = 15.0
# A failed read of the Tailscale serve configuration is retried this soon, while the last good routes stay listed.
SERVE_CONFIG_RETRY_SECONDS = 2.0
# Loopback connect allowance. A refused connection returns at once; only a busy or stalled listener waits this long.
PROBE_CONNECT_TIMEOUT_SECONDS = 1.0
# A service that answered before stays listed as running through failed probes for this long, so a restart or one
# slow answer never moves it off the shelf. Only a service that stays unreachable this long is shown as offline.
OFFLINE_GRACE_SECONDS = 60.0
ICON_CACHE_SECONDS = 3600.0
ICON_FAILURE_CACHE_SECONDS = 300.0
TAILSCALE_CANDIDATES = (
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
    "tailscale",
)


# Local marks also cover archived pages and routes whose icons require JavaScript.
# Index files once so an incoming application ID can never be used as a path.
APPLICATION_ICONS = {
    path.stem.replace("tailnet--", "tailnet:", 1): path.read_bytes()
    for path in (Path(__file__).resolve().parents[1] / "assets" / "icons").glob("*.svg")
}
# iOS ignores SVG for Home Screen icons, so each local mark ships a 180x180 PNG rendered by
# scripts/render_application_icon_rasters.swift; it backs the injected apple-touch-icon.
APPLICATION_ICON_RASTERS = {
    path.stem.replace("tailnet--", "tailnet:", 1): path.read_bytes()
    for path in (Path(__file__).resolve().parents[1] / "assets" / "icons").glob("*.png")
}


class DirectoryError(ValueError):
    """Domain error for invalid application identifiers, paths, or operations."""


def local_today_iso() -> str:
    return datetime.now().astimezone().date().isoformat()


def validate_expiry_date(value: str | None) -> str | None:
    """Return a YYYY-MM-DD expiry date, "" to clear the date, or None to keep the earlier one."""
    if value is None:
        return None
    cleaned = value.strip()
    if cleaned.lower() in ("", "none"):
        return ""
    try:
        return datetime.strptime(cleaned, "%Y-%m-%d").date().isoformat()
    except ValueError as error:
        raise DirectoryError(f"Expiry date must be YYYY-MM-DD or 'none': {value}") from error


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def default_state_home() -> Path:
    override = os.environ.get("PERSONAL_APPLICATIONS_HOME")
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / ".local" / "state" / "personal-applications").resolve()


def validate_identifier(value: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER_PATTERN.fullmatch(value):
        raise DirectoryError(
            "Application identifier must contain 1 to 63 lowercase ASCII letters, digits, or hyphens, starting with a letter or digit."
        )
    return value


def slugify_identifier(value: str, fallback: str = "application") -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")
    cleaned = cleaned[:63].rstrip("-")
    if not cleaned or not IDENTIFIER_PATTERN.fullmatch(cleaned):
        return fallback
    return cleaned


def atomic_write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    encoded = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
    temporary.write_bytes(encoded)
    os.replace(temporary, path)


def read_json_or_default(path: Path, default: object):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def clean_html_title(raw_title: str) -> str:
    text = html.unescape(re.sub(r"\s+", " ", raw_title or "")).strip()
    # Collapse trivial duplicate titles such as "Research reader · Research reader".
    for separator in (" · ", " | ", " — ", " - "):
        parts = text.split(separator)
        if len(parts) == 2 and parts[0].strip().lower() == parts[1].strip().lower():
            text = parts[0].strip()
    return text[:140]


def humanize_path_label(path: str) -> str:
    trimmed = path.strip("/")
    if not trimmed:
        return "Application"
    return " ".join(segment.capitalize() for segment in re.split(r"[-_/]+", trimmed) if segment)


def find_tailscale_binary() -> str | None:
    override = os.environ.get("TAILSCALE_CLI")
    if override:
        return override if (Path(override).exists() or shutil.which(override)) else None
    for candidate in TAILSCALE_CANDIDATES:
        if Path(candidate).exists():
            return candidate
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
    return None


def read_tailscale_serve_config() -> dict | None:
    """The serve configuration, {} when Tailscale serves nothing, or None when it could not be read.

    None is a failed read (a timeout, a non-zero exit, unparseable output), never an empty configuration:
    the directory keeps listing the routes it last read rather than dropping every discovered service.
    """
    binary = find_tailscale_binary()
    if not binary:
        return {}
    env = dict(os.environ)
    # macOS Tailscale.app inspects TAILSCALE_BE_CLI / SHLVL to distinguish CLI invocations from GUI launches.
    env["TAILSCALE_BE_CLI"] = "1"
    try:
        completed = subprocess.run(
            [binary, "serve", "status", "--json"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
            env=env,
        )
        if completed.returncode != 0 or not completed.stdout.strip():
            return None
        parsed = json.loads(completed.stdout)
        return parsed if isinstance(parsed, dict) else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def parse_loopback_target(proxy_url: str) -> tuple[str, int, str] | None:
    if not isinstance(proxy_url, str) or not proxy_url:
        return None
    parts = urlsplit(proxy_url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return parts.hostname, port, parts.path or "/"


def probe_http_target(proxy_url: str, *, fetch_title: bool = True) -> dict:
    parsed = parse_loopback_target(proxy_url)
    if not parsed:
        return {"reachable": False, "title": None, "status_code": None, "icons": []}
    host, port, _ = parsed
    reachable = False
    try:
        with socket.create_connection((host, port), timeout=PROBE_CONNECT_TIMEOUT_SECONDS):
            reachable = True
    except OSError:
        return {"reachable": False, "title": None, "status_code": None, "icons": []}

    if not fetch_title:
        return {"reachable": reachable, "title": None, "status_code": None, "icons": []}

    title = None
    status_code = None
    icons: list[dict] = []
    try:
        request = urllib.request.Request(proxy_url, headers={"User-Agent": "personal-applications-directory/1"})
        with urllib.request.urlopen(request, timeout=0.45) as response:
            status_code = getattr(response, "status", 200)
            content_type = response.headers.get("Content-Type", "")
            if "html" in content_type.lower() or not content_type:
                chunk = response.read(32768).decode("utf-8", "ignore")
                match = TITLE_PATTERN.search(chunk)
                if match:
                    candidate = clean_html_title(match.group(1))
                    if candidate:
                        title = candidate
                icons = extract_icon_links(chunk)
    except urllib.error.HTTPError as error:
        status_code = error.code
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        pass

    return {"reachable": reachable, "title": title, "status_code": status_code, "icons": icons}


class DirectoryStore:
    """Manages hosted sites, registered services, user preferences, state KV, and live discovery."""

    def __init__(
        self,
        root: Path | str | None = None,
        *,
        tailscale_reader=read_tailscale_serve_config,
        probe_fn=probe_http_target,
        self_port: int | None = None,
        self_public_port: int | None = None,
    ) -> None:
        self.root = Path(root).expanduser().resolve() if root else default_state_home()
        self.tailscale_reader = tailscale_reader
        self.probe_fn = probe_fn
        self.self_port = self_port
        self.self_public_port = self_public_port
        self._lock = threading.RLock()
        self._probe_cache: dict[str, tuple[float, dict]] = {}
        # Probe target -> (last time it answered, time it first failed since then or None).
        self._reachability: dict[str, tuple[float | None, float | None]] = {}
        # The last serve configuration that was read successfully, kept across failed reads and restarts.
        self._tailscale_cache: tuple[float, dict] = (0.0, self._load_serve_memory())
        self._tailscale_read_ok = False
        # Application identifier -> icon source (absolute URL, data URI, or "site:<id>/<path>").
        self._icon_sources: dict[str, str] = {}
        # Remote icon source -> (fetched_at, bytes or None, content type or None).
        self._icon_cache: dict[str, tuple[float, bytes | None, str | None]] = {}
        # Hosted identifier -> (index.html mtime, icon source or None).
        self._hosted_icon_cache: dict[str, tuple[int, str | None]] = {}
        # Last successfully discovered page title and icon source per application, persisted so a
        # slow probe or a service restart never degrades labels and icons to path-derived fallbacks.
        self._discovery_memory: dict[str, dict] = self._load_discovery_memory()
        self._discovery_dirty = False
        for application_id, remembered in self._discovery_memory.items():
            if remembered.get("icon_source"):
                self._icon_sources[application_id] = remembered["icon_source"]

    @property
    def registry_path(self) -> Path:
        return self.root / "registry.json"

    @property
    def sites_dir(self) -> Path:
        return self.root / "sites"

    @property
    def state_dir(self) -> Path:
        return self.root / "state"

    @property
    def service_dir(self) -> Path:
        return self.root / "service"

    def _load_registry(self) -> dict:
        raw = read_json_or_default(self.registry_path, None)
        if not isinstance(raw, dict):
            return {"version": 1, "applications": {}, "preferences": {}}
        applications = raw.get("applications") if isinstance(raw.get("applications"), dict) else {}
        preferences = raw.get("preferences") if isinstance(raw.get("preferences"), dict) else {}
        return {"version": 1, "applications": dict(applications), "preferences": dict(preferences)}

    def _save_registry(self, data: dict) -> None:
        atomic_write_json(self.registry_path, data)

    @contextmanager
    def _registry_transaction(self):
        """Serialize registry read-modify-write cycles across threads and processes.

        The service records opens and preferences while the command line registers and publishes, each in its own
        process. Without one lock across processes, a write based on an older read silently drops a new entry.
        """
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            with open(self.root / ".registry.lock", "a+b") as lock_file:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    @property
    def serve_memory_path(self) -> Path:
        return self.root / "service" / "serve-configuration.json"

    def _load_serve_memory(self) -> dict:
        raw = read_json_or_default(self.serve_memory_path, {})
        return raw if isinstance(raw, dict) else {}

    @property
    def discovery_memory_path(self) -> Path:
        return self.root / "discovery.json"

    def _load_discovery_memory(self) -> dict[str, dict]:
        raw = read_json_or_default(self.discovery_memory_path, {})
        if not isinstance(raw, dict):
            return {}
        return {
            str(key): {field: str(value[field]) for field in ("title", "icon_source") if isinstance(value.get(field), str) and value[field]}
            for key, value in raw.items()
            if isinstance(value, dict)
        }

    def _remember_discovery(self, application_id: str, field: str, value: str) -> None:
        with self._lock:
            remembered = self._discovery_memory.setdefault(application_id, {})
            if remembered.get(field) != value:
                remembered[field] = value
                self._discovery_dirty = True

    def _discovered_title(self, application_id: str, probed_title: str | None) -> str | None:
        """Return the probed page title, remembering it, or the last title that was successfully probed."""
        if probed_title:
            self._remember_discovery(application_id, "title", probed_title)
            return probed_title
        with self._lock:
            return (self._discovery_memory.get(application_id) or {}).get("title")

    def _persist_discovery_memory(self) -> None:
        with self._lock:
            if not self._discovery_dirty:
                return
            snapshot = {key: dict(value) for key, value in self._discovery_memory.items()}
            self._discovery_dirty = False
        try:
            atomic_write_json(self.discovery_memory_path, snapshot)
        except OSError:
            with self._lock:
                self._discovery_dirty = True

    def saved_public_url(self) -> str | None:
        config = read_json_or_default(self.service_dir / "configuration.json", {})
        if isinstance(config, dict):
            value = config.get("public_url")
            if isinstance(value, str) and value.startswith("https://"):
                return value.rstrip("/")
        return None

    def save_public_url(self, public_url: str) -> None:
        atomic_write_json(self.service_dir / "configuration.json", {"public_url": public_url.rstrip("/")})

    def invalidate_cache(self) -> None:
        with self._lock:
            self._probe_cache.clear()
            # Expire the serve configuration without forgetting it: a failed reread keeps the last good routes.
            self._tailscale_cache = (0.0, self._tailscale_cache[1])

    def _get_tailscale_config(self, *, fresh: bool = False) -> dict:
        now = time.monotonic()
        with self._lock:
            cached_at, cached_value = self._tailscale_cache
            lifetime = PROBE_CACHE_SECONDS if self._tailscale_read_ok else SERVE_CONFIG_RETRY_SECONDS
            if not fresh and cached_at and (now - cached_at) < lifetime:
                return cached_value
        try:
            loaded = self.tailscale_reader()
        except Exception:                                   # a reader failure is a failed read, never "no routes"
            loaded = None
        with self._lock:
            if isinstance(loaded, dict):
                changed = loaded != self._tailscale_cache[1]
                self._tailscale_cache, self._tailscale_read_ok = (time.monotonic(), loaded), True
            else:
                changed = False
                if self._tailscale_read_ok or not self._tailscale_cache[0]:
                    print("personal-applications: Tailscale serve configuration could not be read; "
                          "keeping the last routes read", file=sys.stderr, flush=True)
                self._tailscale_cache, self._tailscale_read_ok = (time.monotonic(), self._tailscale_cache[1]), False
            value = self._tailscale_cache[1]
        if changed:
            try:
                atomic_write_json(self.serve_memory_path, value)
            except OSError:
                pass
        return value

    def _effective_probe(self, target: str, outcome: dict, now: float) -> dict:
        """Apply the offline grace period: a failed probe of a service that answered recently still reads as running."""
        if outcome.get("reachable"):
            return outcome
        with self._lock:
            last_reachable, failing_since = self._reachability.get(target, (None, None))
        if last_reachable is None or failing_since is None or (now - failing_since) >= OFFLINE_GRACE_SECONDS:
            return outcome
        return {**outcome, "reachable": True, "unconfirmed": True}

    def _record_probe(self, target: str, outcome: dict, at: float) -> None:
        with self._lock:
            last_reachable, failing_since = self._reachability.get(target, (None, None))
            if outcome.get("reachable"):
                self._reachability[target] = (at, None)
            else:
                self._reachability[target] = (last_reachable, failing_since if failing_since is not None else at)

    def _probe_many(self, targets: list[str], *, fresh: bool = False) -> dict[str, dict]:
        now = time.monotonic()
        resolved: dict[str, dict] = {}
        missing: list[str] = []
        with self._lock:
            for target in targets:
                cached = self._probe_cache.get(target)
                if not fresh and cached and (now - cached[0]) < PROBE_CACHE_SECONDS:
                    resolved[target] = cached[1]
                else:
                    missing.append(target)
        if missing:
            unique_missing = list(dict.fromkeys(missing))
            with ThreadPoolExecutor(max_workers=min(8, len(unique_missing))) as pool:
                futures = {target: pool.submit(self.probe_fn, target) for target in unique_missing}
                for target, future in futures.items():
                    try:
                        outcome = future.result()
                    except Exception:
                        outcome = {"reachable": False, "title": None, "status_code": None}
                    resolved[target] = outcome
                    probed_at = time.monotonic()
                    self._record_probe(target, outcome, probed_at)
                    with self._lock:
                        self._probe_cache[target] = (probed_at, outcome)
        now = time.monotonic()
        return {target: self._effective_probe(target, outcome, now) for target, outcome in resolved.items()}

    def publish_static(
        self,
        identifier: str,
        source_path: Path | str,
        *,
        title: str | None = None,
        summary: str = "",
        category: str = "utility",
        pin: bool = False,
        thread_id: str | None = None,
        expires_on: str | None = None,
    ) -> dict:
        identifier = validate_identifier(identifier)
        expires_on = validate_expiry_date(expires_on)
        source = Path(source_path).expanduser().resolve()
        if not source.exists():
            raise DirectoryError(f"Source path does not exist: {source}")

        self.sites_dir.mkdir(parents=True, exist_ok=True)
        staging = self.sites_dir / f".{identifier}.{os.getpid()}.{threading.get_ident()}.staging"
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(parents=True, exist_ok=True)

        file_count = 0
        total_bytes = 0
        extracted_title = None

        try:
            if source.is_file():
                if source.suffix.lower() not in (".html", ".htm"):
                    raise DirectoryError("A single-file publication must be an .html or .htm file.")
                size = source.stat().st_size
                if size > MAX_SITE_BYTES:
                    raise DirectoryError("Published file exceeds the 128 MB size limit.")
                destination = staging / "index.html"
                shutil.copy2(source, destination)
                file_count = 1
                total_bytes = size
            elif source.is_dir():
                if not (source / "index.html").is_file():
                    raise DirectoryError(f"Directory publication requires an index.html at its root: {source}")
                for current_root, dirnames, filenames in os.walk(source):
                    dirnames[:] = [name for name in dirnames if name not in EXCLUDED_DIRECTORY_NAMES]
                    rel_root = Path(current_root).relative_to(source)
                    target_dir = staging / rel_root
                    target_dir.mkdir(parents=True, exist_ok=True)
                    for filename in filenames:
                        if filename in EXCLUDED_DIRECTORY_NAMES:
                            continue
                        src_file = Path(current_root) / filename
                        if src_file.is_symlink():
                            resolved_src = src_file.resolve()
                            if not resolved_src.is_file():
                                continue
                            src_file = resolved_src
                        file_count += 1
                        if file_count > MAX_SITE_FILES:
                            raise DirectoryError(f"Published directory exceeds {MAX_SITE_FILES} files.")
                        size = src_file.stat().st_size
                        total_bytes += size
                        if total_bytes > MAX_SITE_BYTES:
                            raise DirectoryError("Published directory exceeds the 128 MB size limit.")
                        shutil.copy2(src_file, target_dir / filename)
            else:
                raise DirectoryError(f"Unsupported source path: {source}")

            index_text = (staging / "index.html").read_text(encoding="utf-8", errors="ignore")[:32768]
            match = TITLE_PATTERN.search(index_text)
            if match:
                extracted_title = clean_html_title(match.group(1))

            target_dir = self.sites_dir / identifier
            backup_dir = self.sites_dir / f".{identifier}.{os.getpid()}.previous"
            if backup_dir.exists():
                shutil.rmtree(backup_dir)
            if target_dir.exists():
                os.replace(target_dir, backup_dir)
            try:
                os.replace(staging, target_dir)
            except OSError:
                if backup_dir.exists() and not target_dir.exists():
                    os.replace(backup_dir, target_dir)
                raise
            finally:
                if backup_dir.exists():
                    shutil.rmtree(backup_dir, ignore_errors=True)
        except Exception:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            raise

        now = utc_now_iso()
        with self._registry_transaction():
            registry = self._load_registry()
            existing = registry["applications"].get(identifier, {})
            resolved_title = (title or "").strip() or existing.get("title") or extracted_title or humanize_path_label(identifier)
            resolved_summary = summary.strip() if summary else str(existing.get("summary") or "")
            entry = {
                "id": identifier,
                "kind": "hosted_static",
                "title": resolved_title,
                "summary": resolved_summary,
                "category": (category or existing.get("category") or "utility").strip().lower(),
                "created_at": existing.get("created_at") or now,
                "updated_at": now,
                "file_count": file_count,
                "total_bytes": total_bytes,
                "thread_id": thread_id or existing.get("thread_id"),
                "source_path": str(source),
            }
            resolved_expiry = existing.get("expires_on") if expires_on is None else expires_on
            if resolved_expiry:
                entry["expires_on"] = resolved_expiry
            registry["applications"][identifier] = entry
            if pin:
                prefs = dict(registry["preferences"].get(identifier, {}))
                prefs["pinned"] = True
                prefs["archived"] = False
                registry["preferences"][identifier] = prefs
            self._save_registry(registry)

        return entry

    def register_service(
        self,
        identifier: str,
        *,
        url: str | None = None,
        port: int | None = None,
        proxy: bool = False,
        path_prefix: str = "",
        title: str | None = None,
        summary: str = "",
        category: str = "utility",
        pin: bool = False,
        thread_id: str | None = None,
        repository: str | None = None,
    ) -> dict:
        identifier = validate_identifier(identifier)
        if not url and port is None:
            raise DirectoryError("Provide either --url or --port when registering a service.")
        if port is not None and not (1 <= int(port) <= 65535):
            raise DirectoryError("Port must be between 1 and 65535.")
        if url:
            parsed = urlsplit(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise DirectoryError("URL must be a complete http:// or https:// address.")
        normalized_prefix = ""
        if path_prefix:
            normalized_prefix = "/" + path_prefix.strip("/")

        now = utc_now_iso()
        with self._registry_transaction():
            registry = self._load_registry()
            existing = registry["applications"].get(identifier, {})
            kind = "proxied_service" if (proxy and port is not None) else "registered_service"
            upstream = f"http://127.0.0.1:{int(port)}{normalized_prefix}" if port is not None else None
            resolved_title = (title or "").strip() or existing.get("title") or humanize_path_label(identifier)
            resolved_summary = summary.strip() if summary else str(existing.get("summary") or "")
            entry = {
                "id": identifier,
                "kind": kind,
                "title": resolved_title,
                "summary": resolved_summary,
                "category": (category or existing.get("category") or "utility").strip().lower(),
                "url": url,
                "upstream": upstream,
                "port": int(port) if port is not None else None,
                "path_prefix": normalized_prefix,
                "created_at": existing.get("created_at") or now,
                "updated_at": now,
                "thread_id": thread_id or existing.get("thread_id"),
                "repository": repository or existing.get("repository"),
            }
            registry["applications"][identifier] = entry
            if pin:
                prefs = dict(registry["preferences"].get(identifier, {}))
                prefs["pinned"] = True
                prefs["archived"] = False
                registry["preferences"][identifier] = prefs
            self._save_registry(registry)

        self.invalidate_cache()
        return entry

    def remove_application(self, identifier: str) -> bool:
        identifier = validate_identifier(identifier)
        removed = False
        with self._registry_transaction():
            registry = self._load_registry()
            if identifier in registry["applications"]:
                registry["applications"].pop(identifier)
                removed = True
            registry["preferences"].pop(identifier, None)
            if removed:
                self._save_registry(registry)
        site_dir = self.sites_dir / identifier
        if site_dir.exists():
            shutil.rmtree(site_dir, ignore_errors=True)
            removed = True
        return removed

    def get_registered_application(self, identifier: str) -> dict | None:
        if not IDENTIFIER_PATTERN.fullmatch(identifier or ""):
            return None
        with self._registry_transaction():
            registry = self._load_registry()
            entry = registry["applications"].get(identifier)
            return dict(entry) if isinstance(entry, dict) else None

    def set_pinned(self, application_id: str, pinned: bool) -> dict:
        if not isinstance(application_id, str) or not application_id.strip():
            raise DirectoryError("Application identifier is required.")
        with self._registry_transaction():
            registry = self._load_registry()
            prefs = dict(registry["preferences"].get(application_id, {}))
            prefs["pinned"] = bool(pinned)
            if pinned:
                prefs["archived"] = False
                prefs["archive_changed_at"] = utc_now_iso()
            registry["preferences"][application_id] = prefs
            self._save_registry(registry)
            return prefs

    def set_archived(self, application_id: str, archived: bool) -> dict:
        if not isinstance(application_id, str) or not application_id.strip():
            raise DirectoryError("Application identifier is required.")
        with self._registry_transaction():
            registry = self._load_registry()
            prefs = dict(registry["preferences"].get(application_id, {}))
            prefs["archived"] = bool(archived)
            prefs["archive_changed_at"] = utc_now_iso()
            if archived:
                prefs["pinned"] = False
            registry["preferences"][application_id] = prefs
            self._save_registry(registry)
            return prefs

    def rename_application(self, application_id: str, *, title: str | None = None, summary: str | None = None) -> dict:
        if not isinstance(application_id, str) or not application_id.strip():
            raise DirectoryError("Application identifier is required.")
        with self._registry_transaction():
            registry = self._load_registry()
            prefs = dict(registry["preferences"].get(application_id, {}))
            if title is not None:
                cleaned_title = title.strip()[:140]
                if cleaned_title:
                    prefs["custom_title"] = cleaned_title
                else:
                    prefs.pop("custom_title", None)
            if summary is not None:
                cleaned_summary = summary.strip()[:300]
                if cleaned_summary:
                    prefs["custom_summary"] = cleaned_summary
                else:
                    prefs.pop("custom_summary", None)
            registry["preferences"][application_id] = prefs
            self._save_registry(registry)
            return prefs

    def record_open(self, application_id: str) -> dict:
        if not isinstance(application_id, str) or not application_id.strip():
            raise DirectoryError("Application identifier is required.")
        now = utc_now_iso()
        with self._registry_transaction():
            registry = self._load_registry()
            prefs = dict(registry["preferences"].get(application_id, {}))
            prefs["last_opened_at"] = now
            prefs["open_count"] = int(prefs.get("open_count") or 0) + 1
            registry["preferences"][application_id] = prefs
            self._save_registry(registry)
            return prefs

    def read_application_state(self, identifier: str) -> dict:
        identifier = validate_identifier(identifier)
        state_file = self.state_dir / f"{identifier}.json"
        if not state_file.is_file():
            return {"state": None, "saved_at": None, "revision": 0}
        record = read_json_or_default(state_file, None)
        if not isinstance(record, dict):
            return {"state": None, "saved_at": None, "revision": 0}
        return {
            "state": record.get("state"),
            "saved_at": record.get("saved_at"),
            "revision": int(record.get("revision") or 0),
        }

    def write_application_state(self, identifier: str, state: object) -> dict:
        identifier = validate_identifier(identifier)
        encoded = json.dumps(state, ensure_ascii=False).encode("utf-8")
        if len(encoded) > MAX_STATE_BYTES:
            raise DirectoryError(f"Application state exceeds {MAX_STATE_BYTES} bytes.")
        state_file = self.state_dir / f"{identifier}.json"
        with self._lock:
            existing = self.read_application_state(identifier)
            record = {
                "state": state,
                "saved_at": utc_now_iso(),
                "revision": int(existing.get("revision") or 0) + 1,
            }
            atomic_write_json(state_file, record)
            return record

    def resolve_site_file(self, identifier: str, relative_path: str) -> Path | None:
        if not IDENTIFIER_PATTERN.fullmatch(identifier or ""):
            return None
        site_root = (self.sites_dir / identifier).resolve()
        if not site_root.is_dir():
            return None
        cleaned = relative_path.lstrip("/")
        if not cleaned:
            cleaned = "index.html"
        candidate = (site_root / cleaned).resolve()
        try:
            candidate.relative_to(site_root)
        except ValueError:
            return None
        if candidate.is_dir():
            candidate = candidate / "index.html"
        return candidate if candidate.is_file() else None

    def _discover_tailscale_routes(self, *, fresh: bool = False) -> list[dict]:
        return self._routes(self._get_tailscale_config(fresh=fresh))

    def _routes(self, serve: dict) -> list[dict]:
        web = serve.get("Web") if isinstance(serve.get("Web"), dict) else {}
        routes: list[dict] = []

        for host_port, section in web.items():
            if not isinstance(section, dict):
                continue
            handlers = section.get("Handlers")
            if not isinstance(handlers, dict):
                continue
            hostname, _, port_str = host_port.rpartition(":")
            if not hostname:
                hostname, port_str = host_port, "443"
            try:
                https_port = int(port_str)
            except ValueError:
                https_port = 443

            if self.self_public_port and https_port == self.self_public_port:
                continue

            origin = f"https://{hostname}" if https_port == 443 else f"https://{hostname}:{https_port}"
            for route_path, handler in handlers.items():
                if not isinstance(handler, dict):
                    continue
                proxy_target = handler.get("Proxy")
                if not isinstance(proxy_target, str) or not proxy_target:
                    continue
                parsed_target = parse_loopback_target(proxy_target)
                if self.self_port and parsed_target and parsed_target[1] == self.self_port:
                    continue

                normalized_route = "/" + route_path.strip("/") if route_path.strip("/") else "/"
                # Always include a trailing slash so relative asset/API paths (e.g. ./style.css) resolve inside the mount.
                full_url = f"{origin}/" if normalized_route == "/" else f"{origin}{normalized_route}/"

                if https_port == 443:
                    suffix = normalized_route.lstrip("/")
                    canonical_id = f"tailnet:{suffix}" if suffix else "tailnet:root"
                    path_display = normalized_route
                    fallback_title = humanize_path_label(normalized_route) if suffix else hostname.split(".")[0]
                else:
                    suffix = normalized_route.lstrip("/")
                    canonical_id = f"tailnet:port-{https_port}" + (f"-{suffix}" if suffix else "")
                    path_display = f":{https_port}{normalized_route if normalized_route != '/' else ''}"
                    fallback_title = f"Port {https_port}" + (f" ({humanize_path_label(suffix)})" if suffix else "")

                routes.append(
                    {
                        "id": canonical_id,
                        "source": "tailnet_service",
                        "source_label": "Tailnet service",
                        "title": fallback_title,
                        "summary": "",
                        "category": "service",
                        "url": full_url,
                        "direct_url": full_url,
                        "upstream": proxy_target,
                        "path_display": path_display,
                        "https_port": https_port,
                    }
                )

        return routes

    @staticmethod
    def _unregistered_routes(registered_apps: dict[str, dict], routes: list[dict]) -> list[dict]:
        """The Tailscale routes that no registered application already represents."""
        urls: set[str] = set()
        upstreams: set[str] = set()
        for entry in registered_apps.values():
            kind = entry.get("kind", "hosted_static")
            if kind == "hosted_static":
                continue
            upstream = entry.get("upstream") or ""
            upstreams.add(upstream.rstrip("/"))
            if kind != "proxied_service":
                urls.add((entry.get("url") or upstream).rstrip("/"))
        return [route for route in routes if route["url"].rstrip("/") not in urls
                and route["upstream"].rstrip("/") not in upstreams]

    def successor(self, identifier: str) -> str | None:
        """The registered application that now serves a Tailscale route's former identifier.

        Registering an application removes its route from the catalog. Pins, widgets and saved links keep the old one.
        """
        if not identifier.startswith("tailnet:"):
            return None
        with self._lock:
            registered_apps = self._load_registry()["applications"]
            remembered = self._tailscale_cache[1]
        for read_routes in (lambda: self._routes(remembered), lambda: self._discover_tailscale_routes(fresh=True)):
            route = next((route for route in read_routes() if route["id"] == identifier), None)
            if route:
                return next((name for name, entry in registered_apps.items()
                             if entry.get("kind") == "proxied_service"
                             and (entry.get("upstream") or "").rstrip("/") == route["upstream"].rstrip("/")), None)
        return None

    def unknown_applications(self, identifiers: set[str]) -> set[str]:
        """The given identifiers that the catalog does not contain, found without contacting any application.

        The routes last read from Tailscale usually suffice; Tailscale is read only when one is still missing.
        """
        with self._lock:
            registered_apps = self._load_registry()["applications"]
            remembered = self._tailscale_cache[1]
        unknown = identifiers - registered_apps.keys()
        for read_routes in (lambda: self._routes(remembered), lambda: self._discover_tailscale_routes(fresh=True)):
            if not unknown:
                break
            unknown = unknown - {route["id"] for route in self._unregistered_routes(registered_apps, read_routes())}
        return unknown

    def catalog(self, *, base_origin: str = "", fresh: bool = False) -> dict:
        with self._lock:
            registry = self._load_registry()

        registered_apps: dict[str, dict] = registry["applications"]
        preferences: dict[str, dict] = registry["preferences"]

        tailscale_routes = self._discover_tailscale_routes(fresh=fresh)

        # Collect all loopback upstreams to probe concurrently.
        upstreams: list[str] = []
        for route in tailscale_routes:
            if route.get("upstream"):
                upstreams.append(route["upstream"])
        for entry in registered_apps.values():
            if entry.get("upstream"):
                upstreams.append(entry["upstream"])
            elif entry.get("kind") not in ("hosted_static", "proxied_service") and entry.get("url"):
                upstreams.append(entry["url"])
        probes = self._probe_many(upstreams, fresh=fresh)

        items: list[dict] = []

        # 1. Explicitly published / registered applications.
        for identifier, entry in registered_apps.items():
            kind = entry.get("kind", "hosted_static")

            if kind == "hosted_static":
                site_exists = (self.sites_dir / identifier / "index.html").is_file()
                direct_url = f"{base_origin}/applications/{identifier}/"
                launch_url = f"{base_origin}/open/{identifier}"
                item = {
                    "id": identifier,
                    "source": "hosted",
                    "source_label": "Hosted",
                    "title": entry.get("title") or humanize_path_label(identifier),
                    "summary": entry.get("summary") or "",
                    "category": entry.get("category") or "utility",
                    "url": launch_url,
                    "direct_url": direct_url,
                    "path_display": f"/applications/{identifier}/",
                    "availability": "hosted" if site_exists else "offline",
                    "updated_at": entry.get("updated_at") or entry.get("created_at") or "",
                    "managed": True,
                }
                if entry.get("expires_on"):
                    item["expires_on"] = entry["expires_on"]
                self._attach_icon(item, self._hosted_icon_source(identifier), base_origin=base_origin, sticky=False)
            elif kind == "proxied_service":
                upstream = entry.get("upstream") or ""
                probe = probes.get(upstream, {"reachable": False, "title": None})
                direct_url = f"{base_origin}/proxy/{identifier}/"
                launch_url = f"{base_origin}/open/{identifier}"
                item = {
                    "id": identifier,
                    "source": "hosted",
                    "source_label": "Proxied service",
                    "title": entry.get("title") or self._discovered_title(identifier, probe.get("title")) or humanize_path_label(identifier),
                    "summary": entry.get("summary") or "",
                    "category": entry.get("category") or "service",
                    "url": launch_url,
                    "direct_url": direct_url,
                    "path_display": f"/proxy/{identifier}/",
                    "availability": "running" if probe.get("reachable") else "offline",
                    "updated_at": entry.get("updated_at") or entry.get("created_at") or "",
                    "managed": True,
                }
                upstream_base = upstream if upstream.endswith("/") else f"{upstream}/"
                self._attach_icon(item, self._remote_icon_source(upstream_base, probe), base_origin=base_origin)
            else:
                upstream = entry.get("upstream") or ""
                probe = probes.get(upstream, {"reachable": True, "title": None}) if upstream else {"reachable": True, "title": None}
                target_url = entry.get("url") or upstream
                parsed_url = urlsplit(target_url)
                item = {
                    "id": identifier,
                    "source": "tailnet_service",
                    "source_label": "Registered service",
                    "title": entry.get("title") or self._discovered_title(identifier, probe.get("title")) or humanize_path_label(identifier),
                    "summary": entry.get("summary") or "",
                    "category": entry.get("category") or "service",
                    "url": target_url,
                    "direct_url": target_url,
                    "path_display": parsed_url.path or parsed_url.netloc,
                    "availability": "running" if probe.get("reachable") else "offline",
                    "updated_at": entry.get("updated_at") or entry.get("created_at") or "",
                    "managed": True,
                }
                icon_probe = probe if upstream else probes.get(target_url)
                self._attach_icon(item, self._remote_icon_source(target_url, icon_probe), base_origin=base_origin)
            items.append(self._apply_preferences(item, preferences.get(identifier, {})))

        # 2. Auto-discovered Tailscale serve routes (deduplicated against registered services).
        for route in self._unregistered_routes(registered_apps, tailscale_routes):
            probe = probes.get(route["upstream"], {"reachable": False, "title": None})
            discovered_title = self._discovered_title(route["id"], probe.get("title")) or route["title"]
            item = {
                "id": route["id"],
                "source": "tailnet_service",
                "source_label": "Tailnet service",
                "title": discovered_title,
                "summary": route.get("summary") or "",
                "category": route.get("category") or "service",
                "url": route["url"],
                "direct_url": route["direct_url"],
                "path_display": route["path_display"],
                "availability": "running" if probe.get("reachable") else "offline",
                "updated_at": "",
                "managed": False,
            }
            self._attach_icon(item, self._remote_icon_source(route["url"], probe), base_origin=base_origin)
            items.append(self._apply_preferences(item, preferences.get(route["id"], {})))

        # Bucket and sort for the shelf hierarchy.
        pinned: list[dict] = []
        active: list[dict] = []
        inactive: list[dict] = []

        for item in items:
            # A pinned application keeps its place in the dock while offline; only archiving takes it out.
            if item["archived"] or (item["availability"] == "offline" and not item["pinned"]):
                inactive.append(item)
            elif item["pinned"]:
                pinned.append(item)
            else:
                active.append(item)

        def sort_by_activity_then_title(entries: list[dict]) -> None:
            entries.sort(key=lambda entry: entry.get("title", "").lower())
            entries.sort(
                key=lambda entry: (
                    entry.get("last_opened_at") or "",
                    int(entry.get("open_count") or 0),
                    entry.get("updated_at") or "",
                ),
                reverse=True,
            )

        sort_by_activity_then_title(pinned)
        sort_by_activity_then_title(active)
        self._persist_discovery_memory()
        inactive.sort(key=lambda entry: (0 if entry["archived"] else 1, entry.get("title", "").lower()))

        return {
            "generated_at": utc_now_iso(),
            "public_url": self.saved_public_url(),
            "counts": {
                "pinned": len(pinned),
                "active": len(active),
                "inactive": len(inactive),
                "total_visible": len(pinned) + len(active),
            },
            "pinned": pinned,
            "active": active,
            "inactive": inactive,
        }

    def _hosted_icon_source(self, identifier: str) -> str | None:
        """Resolve a hosted site's declared icon, else a conventional icon file at its root."""
        site_root = self.sites_dir / identifier
        index = site_root / "index.html"
        try:
            index_mtime = index.stat().st_mtime_ns
        except OSError:
            return None
        with self._lock:
            cached = self._hosted_icon_cache.get(identifier)
            if cached and cached[0] == index_mtime:
                return cached[1]

        source: str | None = None
        try:
            index_text = index.read_text(encoding="utf-8", errors="ignore")[:65536]
        except OSError:
            index_text = ""
        href = choose_icon_href(extract_icon_links(index_text))
        if href:
            prefix = f"/applications/{identifier}/"
            resolved = urlsplit(urljoin(prefix, href))
            if href.lower().startswith("data:"):
                source = href
            elif resolved.scheme in ("http", "https"):
                source = urljoin(prefix, href)
            elif resolved.path.startswith(prefix):
                relative = unquote(resolved.path[len(prefix):])
                if relative and self.resolve_site_file(identifier, relative):
                    source = f"site:{identifier}/{relative}"
        if source is None:
            for filename in CONVENTIONAL_ICON_FILES:
                if (site_root / filename).is_file():
                    source = f"site:{identifier}/{filename}"
                    break

        with self._lock:
            self._hosted_icon_cache[identifier] = (index_mtime, source)
        return source

    @staticmethod
    def _remote_icon_source(base_url: str, probe: dict | None) -> str | None:
        if not probe or not base_url:
            return None
        href = choose_icon_href(probe.get("icons") or [])
        if not href:
            return None
        if href.lower().startswith("data:"):
            return href
        resolved = urljoin(base_url, href)
        return resolved if urlsplit(resolved).scheme in ("http", "https") else None

    def _icon_version(self, source: str) -> str:
        fingerprint = "palette-2:" + source
        if source.startswith("site:"):
            identifier, _, relative = source[len("site:"):].partition("/")
            resolved = self.resolve_site_file(identifier, relative)
            if resolved:
                try:
                    fingerprint = f"{source}@{resolved.stat().st_mtime_ns}"
                except OSError:
                    pass
        return hashlib.sha1(fingerprint.encode("utf-8")).hexdigest()[:12]

    def _attach_icon(self, item: dict, source: str | None, *, base_origin: str = "", sticky: bool = True) -> None:
        """Set item["icon_url"]; remote sources stay sticky so a slow probe never makes an icon flicker away."""
        identifier = item["id"]
        if identifier in APPLICATION_ICONS:
            version = hashlib.sha256(APPLICATION_ICONS[identifier]).hexdigest()[:12]
            item["icon_url"] = f"{base_origin}/api/icons/{quote(identifier, safe='')}?v={version}"
            return
        with self._lock:
            if source:
                self._icon_sources[item["id"]] = source
            elif sticky:
                source = self._icon_sources.get(item["id"])
            else:
                self._icon_sources.pop(item["id"], None)
        if source and sticky:
            self._remember_discovery(item["id"], "icon_source", source)
        if source:
            item["icon_url"] = f"{base_origin}/api/icons/{quote(item['id'], safe='')}?v={self._icon_version(source)}"
        else:
            item["icon_url"] = None

    def _load_icon_source(self, source: str) -> bytes | None:
        if source.lower().startswith("data:"):
            return decode_data_uri(source)
        if source.startswith("site:"):
            identifier, _, relative = source[len("site:"):].partition("/")
            resolved = self.resolve_site_file(identifier, relative) if relative else None
            if resolved is None:
                return None
            try:
                if resolved.stat().st_size > MAX_ICON_BYTES:
                    return None
                return resolved.read_bytes()
            except OSError:
                return None
        request = urllib.request.Request(
            source,
            headers={"User-Agent": "personal-applications-directory/1", "Accept": "image/*"},
        )
        try:
            with urllib.request.urlopen(request, timeout=ICON_FETCH_TIMEOUT_SECONDS) as response:
                data = response.read(MAX_ICON_BYTES + 1)
        except (urllib.error.URLError, OSError, TimeoutError, ValueError):
            return None
        return data if len(data) <= MAX_ICON_BYTES else None

    def icon_bytes(self, application_id: str) -> tuple[bytes, str] | None:
        """Return validated icon bytes and sniffed content type for an application, or None."""
        if application_id in APPLICATION_ICONS:
            return APPLICATION_ICONS[application_id], "image/svg+xml"
        with self._lock:
            source = self._icon_sources.get(application_id)
        if source is None:
            self.catalog()
            with self._lock:
                source = self._icon_sources.get(application_id)
        if not source:
            return None

        cacheable = not source.startswith("site:")
        if cacheable:
            now = time.monotonic()
            with self._lock:
                cached = self._icon_cache.get(source)
            if cached:
                fetched_at, cached_bytes, cached_type = cached
                lifetime = ICON_CACHE_SECONDS if cached_bytes else ICON_FAILURE_CACHE_SECONDS
                if now - fetched_at < lifetime:
                    return (cached_bytes, cached_type) if cached_bytes and cached_type else None

        data = self._load_icon_source(source)
        content_type = sniff_image_type(data) if data else None
        if cacheable:
            with self._lock:
                self._icon_cache[source] = (time.monotonic(), data if content_type else None, content_type)
        if not data or not content_type:
            return None
        return data, content_type

    @staticmethod
    def _apply_preferences(item: dict, prefs: dict) -> dict:
        merged = dict(item)
        if prefs.get("custom_title"):
            merged["original_title"] = merged["title"]
            merged["title"] = prefs["custom_title"]
        if prefs.get("custom_summary"):
            merged["summary"] = prefs["custom_summary"]
        merged["pinned"] = bool(prefs.get("pinned", False))
        merged["archived"] = bool(prefs.get("archived", False))
        expires_on = merged.get("expires_on")
        if expires_on and not merged["archived"] and local_today_iso() > expires_on:
            # The user keeps an expired application by unarchiving or pinning it after the expiry date.
            restored_after_expiry = str(prefs.get("archive_changed_at") or "") > expires_on
            if not restored_after_expiry:
                merged["archived"] = True
                merged["pinned"] = False
                merged["expired"] = True
        merged["last_opened_at"] = prefs.get("last_opened_at")
        merged["open_count"] = int(prefs.get("open_count") or 0)
        return merged
