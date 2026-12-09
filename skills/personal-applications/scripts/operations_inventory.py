#!/usr/bin/env python3
"""Accounting inventory for the Operations view: applications, published pages and LaunchAgents.

One inventory request reads live state: the directory registry and catalog
(with fresh reachability probes), every LaunchAgent and its launchd state, and
the listening sockets that connect a running job to the application it serves.
The definition-of-done check is slower (it asks GitHub about each repository),
so it has its own request; concurrent requests share one run.
"""
from __future__ import annotations

import os
from pathlib import Path
import threading
import time
from typing import Callable

from directory_store import DirectoryStore, parse_loopback_target, utc_now_iso
from launch_agents import APPLICATIONS_ROOT, STATE_ROOT, LaunchAgentManager, repository_root

JOB_STATES = ("failed", "running", "scheduled", "idle", "stopped")
ListenerReader = Callable[[], list[dict]]
ParentReader = Callable[[], dict[int, int]]


def read_listeners() -> list[dict]:
    from application_check import MachineState
    return MachineState._listeners()


def read_process_parents() -> dict[int, int]:
    from application_check import MachineState
    return MachineState._process_parents()


def run_compliance_check() -> list[dict]:
    from application_check import check_applications, report_dictionary
    return [report_dictionary(report) for report in check_applications(every=True)]


def application_kind(item: dict, entry: dict | None) -> str:
    """service, static or artifact (a static page with an expiry date)."""
    kind = (entry or {}).get("kind")
    if kind == "hosted_static" or (entry is None and item.get("source") == "hosted"):
        return "artifact" if item.get("expires_on") else "static"
    return "service"


def application_health(item: dict) -> str:
    availability = item.get("availability")
    if availability == "hosted":
        return "hosted"
    if availability == "running":
        return "reachable"
    return "unreachable"


class ComplianceMonitor:
    """Runs the definition-of-done check on request; concurrent callers share one run."""

    def __init__(self, checker: Callable[[], list[dict]] | None = None) -> None:
        self.checker = checker or run_compliance_check
        self._lock = threading.Lock()
        self._running: threading.Event | None = None
        self._result: dict | None = None

    def run(self) -> dict:
        with self._lock:
            pending = self._running
            if pending is None:
                pending = self._running = threading.Event()
                owner = True
            else:
                owner = False
        if not owner:
            pending.wait()
            return self._result or {"generated_at": utc_now_iso(), "duration_ms": 0, "reports": [],
                                    "error": "The check did not complete."}
        started = time.monotonic()
        try:
            reports = self.checker()
            result = {"generated_at": utc_now_iso(), "duration_ms": int((time.monotonic() - started) * 1000),
                      "reports": reports}
        except Exception as error:  # The view reports the failure instead of hanging.
            result = {"generated_at": utc_now_iso(), "duration_ms": int((time.monotonic() - started) * 1000),
                      "reports": [], "error": f"The check could not run: {error}"}
        with self._lock:
            self._result = result
            self._running = None
        pending.set()
        return result


class OperationsInventory:
    def __init__(
        self,
        store: DirectoryStore,
        *,
        launch_agents: LaunchAgentManager | None = None,
        compliance: ComplianceMonitor | None = None,
        listener_reader: ListenerReader | None = None,
        parent_reader: ParentReader | None = None,
        applications_root: Path = APPLICATIONS_ROOT,
    ) -> None:
        self.store = store
        self.launch_agents = launch_agents or LaunchAgentManager()
        self.compliance = compliance or ComplianceMonitor()
        self.listener_reader = listener_reader or read_listeners
        self.parent_reader = parent_reader or read_process_parents
        self.applications_root = Path(applications_root)

    def application_directories(self) -> list[Path]:
        if not self.applications_root.is_dir():
            return []
        return [path for path in sorted(self.applications_root.iterdir())
                if path.is_dir() and not path.name.startswith(".")]

    def source_repository(self, path: Path) -> str | None:
        """The application repository a published page was built from, when it came from one."""
        try:
            name = path.relative_to(STATE_ROOT).parts[0]
        except (ValueError, IndexError):
            name = None
        if name and (self.applications_root / name).is_dir():
            return str(self.applications_root / name)
        root = repository_root(path)
        return str(root) if root is not None and (root / ".git").exists() else None

    def job_ports(self, jobs: list[dict]) -> dict[int, str]:
        """Listening port -> label of the job whose process (or a descendant) holds it."""
        job_by_pid = {job["pid"]: job["label"] for job in jobs if job.get("pid")}
        if not job_by_pid:
            return {}
        parents = self.parent_reader()
        owners: dict[int, str] = {}
        for record in self.listener_reader():
            pid, seen = record.get("pid"), set()
            while pid and pid not in seen:
                if pid in job_by_pid:
                    owners.setdefault(int(record["port"]), job_by_pid[pid])
                    break
                seen.add(pid)
                pid = parents.get(pid, 0)
        return owners

    def build(self) -> dict:
        jobs = self.launch_agents.inventory()
        catalog = self.store.catalog(base_origin="", fresh=True)
        registry = self.store._load_registry()["applications"]
        routes = self.store._discover_tailscale_routes()
        route_by_id = {route["id"]: route for route in routes}
        route_by_url = {route["url"].rstrip("/"): route for route in routes}
        port_owner = self.job_ports(jobs)
        job_by_label = {job["label"]: job for job in jobs}
        for job in jobs:
            job["ports"] = sorted(port for port, label in port_owner.items() if label == job["label"])
            job["application_ids"] = []
        directories = {str(path) for path in self.application_directories()}

        applications: list[dict] = []
        for item in catalog["pinned"] + catalog["active"] + catalog["inactive"]:
            entry = registry.get(item["id"])
            route = route_by_id.get(item["id"]) or route_by_url.get(str((entry or {}).get("url") or "").rstrip("/"))
            upstream = (entry or {}).get("upstream") or (route or {}).get("upstream") or ""
            target = parse_loopback_target(upstream) if upstream else None
            port = target[1] if target else None
            job_label = port_owner.get(port) if port else None
            repository = (entry or {}).get("repository")
            source_path = (entry or {}).get("source_path") or ""
            if not repository and source_path:
                repository = self.source_repository(Path(source_path))
            if not repository and job_label:
                repository = job_by_label[job_label].get("project_path")
            if not repository and str(self.applications_root / item["id"]) in directories:
                repository = str(self.applications_root / item["id"])
            if job_label:
                job_by_label[job_label]["application_ids"].append(item["id"])
            applications.append({
                "id": item["id"],
                "title": item.get("title") or item["id"],
                "summary": item.get("summary") or "",
                "kind": application_kind(item, entry),
                "source_label": item.get("source_label") or "",
                "health": application_health(item),
                "url": item.get("url") or "",
                "direct_url": item.get("direct_url") or "",
                "icon_url": item.get("icon_url"),
                "pinned": bool(item.get("pinned")),
                "archived": bool(item.get("archived")),
                "expires_on": item.get("expires_on"),
                "expired": bool(item.get("expired")),
                "last_opened_at": item.get("last_opened_at"),
                "open_count": int(item.get("open_count") or 0),
                "updated_at": item.get("updated_at") or "",
                "port": port,
                "repository": repository,
                "source_path": source_path,
                "job_labels": [job_label] if job_label else [],
            })

        represented = {application["repository"] for application in applications if application["repository"]}
        for directory in sorted(directories - represented):
            labels = [job["label"] for job in jobs if job.get("project_path") == directory]
            applications.append({
                "id": Path(directory).name,
                "title": Path(directory).name,
                "summary": "",
                "kind": "local",
                "source_label": "No web interface",
                "health": "none",
                "url": "",
                "direct_url": "",
                "icon_url": None,
                "pinned": False,
                "archived": False,
                "expires_on": None,
                "expired": False,
                "last_opened_at": None,
                "open_count": 0,
                "updated_at": "",
                "port": None,
                "repository": directory,
                "source_path": "",
                "job_labels": labels,
            })
        for application in applications:
            # An application repository's other jobs (scheduled editors, collectors) belong to it too.
            if application["repository"] in directories:
                for job in jobs:
                    if job.get("project_path") == application["repository"] and job["label"] not in application["job_labels"]:
                        application["job_labels"].append(job["label"])

        job_counts = {state: 0 for state in JOB_STATES}
        for job in jobs:
            if job["ownership"] == "user":
                job_counts[job["state"]] = job_counts.get(job["state"], 0) + 1
        application_counts: dict[str, int] = {}
        for application in applications:
            application_counts[application["kind"]] = application_counts.get(application["kind"], 0) + 1
        return {
            "generated_at": utc_now_iso(),
            "uid": self.launch_agents.uid,
            "host": os.uname().nodename,
            "counts": {"jobs": job_counts, "applications": application_counts},
            "jobs": jobs,
            "applications": applications,
        }
