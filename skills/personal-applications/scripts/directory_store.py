#!/usr/bin/env python3
"""Storage, publishing, state persistence, and automatic discovery for the personal application directory."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import html
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

IDENTIFIER_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
TITLE_PATTERN = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
EXCLUDED_DIRECTORY_NAMES = frozenset({".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", ".DS_Store"})
MAX_STATE_BYTES = 256 * 1024
MAX_SITE_FILES = 2000
MAX_SITE_BYTES = 128 * 1024 * 1024
PROBE_CACHE_SECONDS = 15.0
TAILSCALE_CANDIDATES = (
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
    "tailscale",
)


class DirectoryError(ValueError):
    """Domain error for invalid application identifiers, paths, or operations."""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def default_state_home() -> Path:
    override = os.environ.get("PERSONAL_APPLICATIONS_HOME")
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / ".local" / "state" / "personal-applications").resolve()


def default_status_inbox() -> Path:
    override = os.environ.get("AGENT_STATUS_INBOX")
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / ".local" / "state" / "agent-status" / "inbox").resolve()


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


def read_tailscale_serve_config() -> dict:
    binary = find_tailscale_binary()
    if not binary:
        return {}
    try:
        completed = subprocess.run(
            [binary, "serve", "status", "--json"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if completed.returncode != 0 or not completed.stdout.strip():
            return {}
        parsed = json.loads(completed.stdout)
        return parsed if isinstance(parsed, dict) else {}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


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
        return {"reachable": False, "title": None, "status_code": None}
    host, port, _ = parsed
    reachable = False
    try:
        with socket.create_connection((host, port), timeout=0.25):
            reachable = True
    except OSError:
        return {"reachable": False, "title": None, "status_code": None}

    if not fetch_title:
        return {"reachable": reachable, "title": None, "status_code": None}

    title = None
    status_code = None
    try:
        request = urllib.request.Request(proxy_url, headers={"User-Agent": "personal-applications-directory/1"})
        with urllib.request.urlopen(request, timeout=0.45) as response:
            status_code = getattr(response, "status", 200)
            content_type = response.headers.get("Content-Type", "")
            if "html" in content_type.lower() or not content_type:
                chunk = response.read(16384).decode("utf-8", "ignore")
                match = TITLE_PATTERN.search(chunk)
                if match:
                    candidate = clean_html_title(match.group(1))
                    if candidate:
                        title = candidate
    except urllib.error.HTTPError as error:
        status_code = error.code
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        pass

    return {"reachable": reachable, "title": title, "status_code": status_code}


def read_status_public_url(status_inbox: Path) -> str | None:
    config = read_json_or_default(status_inbox / "viewer" / "configuration.json", {})
    if isinstance(config, dict):
        value = config.get("public_url")
        if isinstance(value, str) and value.startswith("https://"):
            return value.rstrip("/")
    return None


def discover_status_documents(status_inbox: Path, status_public_url: str | None) -> list[dict]:
    if not status_inbox.exists():
        return []

    base_url = status_public_url or "http://127.0.0.1:8766"
    results: list[dict] = []

    # 1. Deliveries with retained interactive HTML documents (latest version per series/key).
    deliveries_dir = status_inbox / "deliveries"
    latest_deliveries: dict[str, tuple[str, dict, Path]] = {}
    if deliveries_dir.is_dir():
        for entry in deliveries_dir.iterdir():
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            record = read_json_or_default(entry / "delivery.json", None)
            if not isinstance(record, dict):
                continue
            interactive = record.get("interactive")
            if not isinstance(interactive, dict) or interactive.get("kind") != "document":
                continue
            interactive_file = entry / "interactive.html"
            if not interactive_file.is_file():
                continue
            series_key = str(record.get("key") or record.get("series") or record.get("id") or entry.name)
            timestamp = str(record.get("received_at") or record.get("created_at") or "")
            existing = latest_deliveries.get(series_key)
            if existing is None or timestamp >= existing[0]:
                latest_deliveries[series_key] = (timestamp, record, interactive_file)

    for series_key, (timestamp, record, interactive_file) in latest_deliveries.items():
        item_id = str(record.get("id") or interactive_file.parent.name)
        canonical_id = f"status:delivery:{series_key}"
        results.append(
            {
                "id": canonical_id,
                "source": "status_document",
                "source_label": "Status delivery",
                "status_kind": "delivery",
                "status_item_id": item_id,
                "status_series_key": series_key,
                "interactive_path": str(interactive_file),
                "title": str(record.get("title") or series_key),
                "summary": str(record.get("summary") or "").strip(),
                "category": str(record.get("domain") or record.get("category") or "status").lower(),
                "url": f"{base_url}/deliveries/{item_id}",
                "direct_url": f"{base_url}/deliveries/{item_id}",
                "path_display": f"/status/deliveries/{item_id[:10]}",
                "availability": "available",
                "updated_at": timestamp,
                "thread_url": record.get("thread"),
                "promotable": True,
            }
        )

    # 2. Operation reports with retained interactive HTML documents (latest version per operation).
    reports_dir = status_inbox / "reports"
    latest_reports: dict[str, tuple[str, dict, Path]] = {}
    if reports_dir.is_dir():
        for entry in reports_dir.iterdir():
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            manifest = read_json_or_default(entry / "manifest.json", None)
            if not isinstance(manifest, dict):
                continue
            interactive = manifest.get("interactive")
            if not isinstance(interactive, dict) or interactive.get("kind") != "document":
                continue
            interactive_file = entry / "interactive.html"
            if not interactive_file.is_file():
                continue
            origin = manifest.get("origin") if isinstance(manifest.get("origin"), dict) else {}
            operation_key = str(
                origin.get("operation")
                or manifest.get("operation_id")
                or origin.get("agent")
                or manifest.get("id")
                or entry.name
            )
            timestamp = str(manifest.get("received_at") or manifest.get("generated_at") or "")
            existing = latest_reports.get(operation_key)
            if existing is None or timestamp >= existing[0]:
                latest_reports[operation_key] = (timestamp, manifest, interactive_file)

    for operation_key, (timestamp, manifest, interactive_file) in latest_reports.items():
        item_id = str(manifest.get("id") or interactive_file.parent.name)
        canonical_id = f"status:report:{operation_key}"
        results.append(
            {
                "id": canonical_id,
                "source": "status_document",
                "source_label": "Status report",
                "status_kind": "report",
                "status_item_id": item_id,
                "status_series_key": operation_key,
                "interactive_path": str(interactive_file),
                "title": str(manifest.get("title") or operation_key),
                "summary": str(manifest.get("summary") or "").strip(),
                "category": str(manifest.get("domain") or "status").lower(),
                "url": f"{base_url}/reports/{item_id}",
                "direct_url": f"{base_url}/reports/{item_id}",
                "path_display": f"/status/reports/{item_id[:10]}",
                "availability": "available",
                "updated_at": timestamp,
                "thread_url": None,
                "promotable": True,
            }
        )

    results.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
    return results


class DirectoryStore:
    """Manages hosted sites, registered services, user preferences, state KV, and live discovery."""

    def __init__(
        self,
        root: Path | str | None = None,
        *,
        status_inbox: Path | str | None = None,
        tailscale_reader=read_tailscale_serve_config,
        probe_fn=probe_http_target,
        self_port: int | None = None,
        self_public_port: int | None = None,
    ) -> None:
        self.root = Path(root).expanduser().resolve() if root else default_state_home()
        self.status_inbox = Path(status_inbox).expanduser().resolve() if status_inbox else default_status_inbox()
        self.tailscale_reader = tailscale_reader
        self.probe_fn = probe_fn
        self.self_port = self_port
        self.self_public_port = self_public_port
        self._lock = threading.RLock()
        self._probe_cache: dict[str, tuple[float, dict]] = {}
        self._tailscale_cache: tuple[float, dict] = (0.0, {})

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
            self._tailscale_cache = (0.0, {})

    def _get_tailscale_config(self, *, fresh: bool = False) -> dict:
        now = time.monotonic()
        with self._lock:
            cached_at, cached_value = self._tailscale_cache
            if not fresh and (now - cached_at) < PROBE_CACHE_SECONDS:
                return cached_value
        loaded = self.tailscale_reader()
        if not isinstance(loaded, dict):
            loaded = {}
        with self._lock:
            self._tailscale_cache = (time.monotonic(), loaded)
        return loaded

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
                    with self._lock:
                        self._probe_cache[target] = (time.monotonic(), outcome)
        return resolved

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
        promoted_from: str | None = None,
    ) -> dict:
        identifier = validate_identifier(identifier)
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
        with self._lock:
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
                "promoted_from": promoted_from or existing.get("promoted_from"),
            }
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
        with self._lock:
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

    def promote_status_item(
        self,
        status_item_reference: str,
        *,
        identifier: str | None = None,
        title: str | None = None,
        summary: str = "",
        pin: bool = True,
    ) -> dict:
        status_url = read_status_public_url(self.status_inbox)
        documents = discover_status_documents(self.status_inbox, status_url)
        match = None
        for document in documents:
            if status_item_reference in (
                document["id"],
                document["status_item_id"],
                document["status_series_key"],
            ):
                match = document
                break
        if match is None:
            raise DirectoryError(f"No interactive Status document matched '{status_item_reference}'.")

        chosen_id = validate_identifier(identifier) if identifier else slugify_identifier(match["status_series_key"], "status-app")
        return self.publish_static(
            chosen_id,
            Path(match["interactive_path"]),
            title=title or match["title"],
            summary=summary or match["summary"],
            category=match.get("category") or "utility",
            pin=pin,
            promoted_from=match["id"],
        )

    def remove_application(self, identifier: str) -> bool:
        identifier = validate_identifier(identifier)
        removed = False
        with self._lock:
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
        with self._lock:
            registry = self._load_registry()
            entry = registry["applications"].get(identifier)
            return dict(entry) if isinstance(entry, dict) else None

    def set_pinned(self, application_id: str, pinned: bool) -> dict:
        if not isinstance(application_id, str) or not application_id.strip():
            raise DirectoryError("Application identifier is required.")
        with self._lock:
            registry = self._load_registry()
            prefs = dict(registry["preferences"].get(application_id, {}))
            prefs["pinned"] = bool(pinned)
            if pinned:
                prefs["archived"] = False
            registry["preferences"][application_id] = prefs
            self._save_registry(registry)
            return prefs

    def set_archived(self, application_id: str, archived: bool) -> dict:
        if not isinstance(application_id, str) or not application_id.strip():
            raise DirectoryError("Application identifier is required.")
        with self._lock:
            registry = self._load_registry()
            prefs = dict(registry["preferences"].get(application_id, {}))
            prefs["archived"] = bool(archived)
            if archived:
                prefs["pinned"] = False
            registry["preferences"][application_id] = prefs
            self._save_registry(registry)
            return prefs

    def rename_application(self, application_id: str, *, title: str | None = None, summary: str | None = None) -> dict:
        if not isinstance(application_id, str) or not application_id.strip():
            raise DirectoryError("Application identifier is required.")
        with self._lock:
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
        with self._lock:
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

    def _discover_tailscale_routes(self, *, fresh: bool = False) -> tuple[list[dict], dict]:
        serve = self._get_tailscale_config(fresh=fresh)
        web = serve.get("Web") if isinstance(serve.get("Web"), dict) else {}
        routes: list[dict] = []
        workspace_links: dict[str, str | None] = {"ribbon_field_url": None, "status_url": None}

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
                full_url = origin if normalized_route == "/" else f"{origin}{normalized_route}"

                if https_port == 443 and normalized_route == "/":
                    workspace_links["ribbon_field_url"] = full_url
                    continue
                if https_port == 443 and normalized_route == "/status":
                    workspace_links["status_url"] = full_url
                    continue

                if https_port == 443:
                    canonical_id = f"tailnet:{normalized_route.lstrip('/')}"
                    path_display = normalized_route
                    fallback_title = humanize_path_label(normalized_route)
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
                        "promotable": False,
                    }
                )

        return routes, workspace_links

    def catalog(self, *, base_origin: str = "", fresh: bool = False) -> dict:
        with self._lock:
            registry = self._load_registry()

        registered_apps: dict[str, dict] = registry["applications"]
        preferences: dict[str, dict] = registry["preferences"]

        tailscale_routes, workspace_links = self._discover_tailscale_routes(fresh=fresh)
        status_public_url = read_status_public_url(self.status_inbox)
        if not workspace_links["status_url"] and status_public_url:
            workspace_links["status_url"] = status_public_url
        if not workspace_links["ribbon_field_url"] and status_public_url:
            parsed_status = urlsplit(status_public_url)
            if parsed_status.scheme and parsed_status.netloc:
                workspace_links["ribbon_field_url"] = f"{parsed_status.scheme}://{parsed_status.netloc}"

        # Collect all loopback upstreams to probe concurrently.
        upstreams: list[str] = []
        for route in tailscale_routes:
            if route.get("upstream"):
                upstreams.append(route["upstream"])
        for entry in registered_apps.values():
            if entry.get("upstream"):
                upstreams.append(entry["upstream"])
        probes = self._probe_many(upstreams, fresh=fresh)

        items: list[dict] = []
        registered_urls: set[str] = set()
        registered_upstreams: set[str] = set()
        promoted_sources: set[str] = set()

        # 1. Explicitly published / registered applications.
        for identifier, entry in registered_apps.items():
            kind = entry.get("kind", "hosted_static")
            if entry.get("promoted_from"):
                promoted_sources.add(entry["promoted_from"])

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
                    "promotable": False,
                    "managed": True,
                }
            elif kind == "proxied_service":
                upstream = entry.get("upstream") or ""
                probe = probes.get(upstream, {"reachable": False, "title": None})
                direct_url = f"{base_origin}/proxy/{identifier}/"
                launch_url = f"{base_origin}/open/{identifier}"
                if upstream:
                    registered_upstreams.add(upstream.rstrip("/"))
                item = {
                    "id": identifier,
                    "source": "hosted",
                    "source_label": "Proxied service",
                    "title": entry.get("title") or probe.get("title") or humanize_path_label(identifier),
                    "summary": entry.get("summary") or "",
                    "category": entry.get("category") or "service",
                    "url": launch_url,
                    "direct_url": direct_url,
                    "path_display": f"/proxy/{identifier}/",
                    "availability": "running" if probe.get("reachable") else "offline",
                    "updated_at": entry.get("updated_at") or entry.get("created_at") or "",
                    "promotable": False,
                    "managed": True,
                }
            else:
                upstream = entry.get("upstream") or ""
                probe = probes.get(upstream, {"reachable": True, "title": None}) if upstream else {"reachable": True, "title": None}
                target_url = entry.get("url") or upstream
                if target_url:
                    registered_urls.add(target_url.rstrip("/"))
                if upstream:
                    registered_upstreams.add(upstream.rstrip("/"))
                parsed_url = urlsplit(target_url)
                item = {
                    "id": identifier,
                    "source": "tailnet_service",
                    "source_label": "Registered service",
                    "title": entry.get("title") or probe.get("title") or humanize_path_label(identifier),
                    "summary": entry.get("summary") or "",
                    "category": entry.get("category") or "service",
                    "url": target_url,
                    "direct_url": target_url,
                    "path_display": parsed_url.path or parsed_url.netloc,
                    "availability": "running" if probe.get("reachable") else "offline",
                    "updated_at": entry.get("updated_at") or entry.get("created_at") or "",
                    "promotable": False,
                    "managed": True,
                }
            items.append(self._apply_preferences(item, preferences.get(identifier, {})))

        # 2. Auto-discovered Tailscale serve routes (deduplicated against registered services).
        for route in tailscale_routes:
            norm_url = route["url"].rstrip("/")
            norm_upstream = (route.get("upstream") or "").rstrip("/")
            if norm_url in registered_urls or (norm_upstream and norm_upstream in registered_upstreams):
                continue
            probe = probes.get(route["upstream"], {"reachable": False, "title": None})
            discovered_title = probe.get("title") or route["title"]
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
                "promotable": False,
                "managed": False,
            }
            items.append(self._apply_preferences(item, preferences.get(route["id"], {})))

        # 3. Auto-discovered Status interactive documents (skipping already-promoted items).
        for document in discover_status_documents(self.status_inbox, status_public_url):
            if document["id"] in promoted_sources:
                continue
            item = {
                "id": document["id"],
                "source": "status_document",
                "source_label": document["source_label"],
                "title": document["title"],
                "summary": document["summary"],
                "category": document["category"],
                "url": document["url"],
                "direct_url": document["direct_url"],
                "path_display": document["path_display"],
                "availability": "available",
                "updated_at": document["updated_at"],
                "promotable": True,
                "managed": False,
                "status_item_id": document["status_item_id"],
            }
            items.append(self._apply_preferences(item, preferences.get(document["id"], {})))

        # Bucket and sort for the shelf hierarchy.
        pinned: list[dict] = []
        active: list[dict] = []
        documents: list[dict] = []
        inactive: list[dict] = []

        for item in items:
            if item["archived"] or item["availability"] == "offline":
                inactive.append(item)
            elif item["pinned"]:
                pinned.append(item)
            elif item["source"] == "status_document":
                documents.append(item)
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
        documents.sort(key=lambda entry: entry.get("title", "").lower())
        documents.sort(
            key=lambda entry: (entry.get("last_opened_at") or "", entry.get("updated_at") or ""),
            reverse=True,
        )
        inactive.sort(key=lambda entry: (0 if entry["archived"] else 1, entry.get("title", "").lower()))

        return {
            "generated_at": utc_now_iso(),
            "public_url": self.saved_public_url(),
            "workspace_links": workspace_links,
            "counts": {
                "pinned": len(pinned),
                "active": len(active),
                "documents": len(documents),
                "inactive": len(inactive),
                "total_visible": len(pinned) + len(active) + len(documents),
            },
            "pinned": pinned,
            "active": active,
            "documents": documents,
            "inactive": inactive,
        }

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
        merged["last_opened_at"] = prefs.get("last_opened_at")
        merged["open_count"] = int(prefs.get("open_count") or 0)
        return merged
