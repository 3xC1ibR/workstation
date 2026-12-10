#!/usr/bin/env python3
"""Regression tests: listed applications never vanish on a transient discovery or health failure."""
from __future__ import annotations

import multiprocessing
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import directory_store
from directory_store import DirectoryStore, read_tailscale_serve_config

SERVE = {
    "Web": {
        "workstation.tailnet.ts.net:443": {
            "Handlers": {
                "/films": {"Proxy": "http://127.0.0.1:8815"},
                "/status": {"Proxy": "http://127.0.0.1:8766"},
            }
        }
    }
}
def RUNNING(url):
    return {"reachable": True, "title": None}


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def ids(catalog, *shelves):
    return {item["id"] for shelf in shelves for item in catalog[shelf]}


class ClockedTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "state"
        self.clock = Clock()
        patcher = mock.patch.object(directory_store.time, "monotonic", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def advance(self, seconds):
        self.clock.now += seconds


class ServeConfigurationFailureTests(ClockedTestCase):
    """The live failure: one failed `tailscale serve status` read hid every discovered service for 15 seconds."""

    def test_reader_reports_a_failed_read_as_none_not_as_an_empty_configuration(self):
        binary = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
        with mock.patch("directory_store.find_tailscale_binary", return_value=binary):
            for completed in (subprocess.CompletedProcess([], 1, stdout="", stderr="busy"),
                              subprocess.CompletedProcess([], 0, stdout="", stderr=""),
                              subprocess.CompletedProcess([], 0, stdout="not json", stderr="")):
                with mock.patch("directory_store.subprocess.run", return_value=completed):
                    self.assertIsNone(read_tailscale_serve_config())
            with mock.patch("directory_store.subprocess.run", side_effect=subprocess.TimeoutExpired("tailscale", 3)):
                self.assertIsNone(read_tailscale_serve_config())
            with mock.patch("directory_store.subprocess.run",
                            return_value=subprocess.CompletedProcess([], 0, stdout="{}", stderr="")):
                self.assertEqual(read_tailscale_serve_config(), {})

    def test_failed_reads_keep_the_last_routes_listed(self):
        reads = [SERVE, None, RuntimeError("tailscale stalled"), None]

        def reader():
            value = reads.pop(0) if reads else SERVE
            if isinstance(value, Exception):
                raise value
            return value

        store = DirectoryStore(self.root, tailscale_reader=reader, probe_fn=RUNNING)
        self.assertEqual(ids(store.catalog(), "active"), {"tailnet:films", "tailnet:status"})
        for _ in range(3):
            self.advance(directory_store.PROBE_CACHE_SECONDS + 1)
            self.assertEqual(ids(store.catalog(fresh=True), "active"), {"tailnet:films", "tailnet:status"})

    def test_a_failed_read_is_retried_soon_rather_than_cached_for_the_full_interval(self):
        calls = []

        def reader():
            calls.append(self.clock.now)
            return None if len(calls) == 2 else SERVE

        store = DirectoryStore(self.root, tailscale_reader=reader, probe_fn=RUNNING)
        store.catalog()
        self.advance(directory_store.PROBE_CACHE_SECONDS + 1)
        store.catalog()                             # this read fails
        self.advance(directory_store.SERVE_CONFIG_RETRY_SECONDS + 0.1)
        store.catalog()
        self.assertEqual(len(calls), 3)

    def test_an_empty_configuration_that_was_read_successfully_does_remove_routes(self):
        reads = [SERVE, {}]
        store = DirectoryStore(self.root, tailscale_reader=lambda: reads.pop(0) if reads else {}, probe_fn=RUNNING)
        self.assertEqual(len(store.catalog()["active"]), 2)
        self.advance(directory_store.PROBE_CACHE_SECONDS + 1)
        self.assertEqual(ids(store.catalog(), "pinned", "active", "inactive"), set())

    def test_routes_survive_a_service_restart_while_tailscale_cannot_be_read(self):
        DirectoryStore(self.root, tailscale_reader=lambda: SERVE, probe_fn=RUNNING).catalog()
        restarted = DirectoryStore(self.root, tailscale_reader=lambda: None, probe_fn=RUNNING)
        self.assertEqual(ids(restarted.catalog(), "active"), {"tailnet:films", "tailnet:status"})

    def test_invalidating_the_cache_does_not_forget_the_last_routes(self):
        reads = [SERVE]
        store = DirectoryStore(self.root, tailscale_reader=lambda: reads.pop(0) if reads else None, probe_fn=RUNNING)
        store.catalog()
        store.invalidate_cache()
        self.assertEqual(ids(store.catalog(), "active"), {"tailnet:films", "tailnet:status"})


class HealthProbeGraceTests(ClockedTestCase):
    """A service that answered before is not moved to the offline shelf by one failed or slow probe."""

    def setUp(self):
        super().setUp()
        self.reachable = {"http://127.0.0.1:8815": True, "http://127.0.0.1:8766": True}
        self.store = DirectoryStore(self.root, tailscale_reader=lambda: SERVE,
                                    probe_fn=lambda url: {"reachable": self.reachable[url], "title": None})

    def fail_films(self):
        self.reachable["http://127.0.0.1:8815"] = False

    def test_a_transient_probe_failure_keeps_the_application_on_its_shelf(self):
        self.assertIn("tailnet:films", ids(self.store.catalog(), "active"))
        self.fail_films()
        for _ in range(3):
            self.advance(directory_store.PROBE_CACHE_SECONDS + 1)
            catalog = self.store.catalog(fresh=True)
            self.assertIn("tailnet:films", ids(catalog, "active"))
            self.assertNotIn("tailnet:films", ids(catalog, "inactive"))
        self.reachable["http://127.0.0.1:8815"] = True
        self.advance(1)
        self.assertIn("tailnet:films", ids(self.store.catalog(fresh=True), "active"))

    def test_a_service_that_stays_down_past_the_grace_period_is_shown_offline(self):
        self.store.catalog()
        self.fail_films()
        self.advance(1)
        self.store.catalog(fresh=True)              # the first failure starts the grace period
        self.advance(directory_store.OFFLINE_GRACE_SECONDS + 1)
        catalog = self.store.catalog(fresh=True)
        self.assertIn("tailnet:films", ids(catalog, "inactive"))
        self.assertIn("tailnet:status", ids(catalog, "active"))

    def test_a_service_never_seen_running_is_offline_at_once(self):
        self.fail_films()
        self.assertIn("tailnet:films", ids(self.store.catalog(), "inactive"))

    def test_recovery_resets_the_grace_period(self):
        self.store.catalog()
        self.fail_films()
        self.advance(1)
        self.store.catalog(fresh=True)
        self.advance(directory_store.OFFLINE_GRACE_SECONDS - 5)
        self.reachable["http://127.0.0.1:8815"] = True
        self.store.catalog(fresh=True)
        self.fail_films()
        self.advance(10)
        self.store.catalog(fresh=True)
        self.advance(10)
        self.assertIn("tailnet:films", ids(self.store.catalog(fresh=True), "active"))

    def test_a_pinned_application_stays_in_the_dock_while_offline(self):
        self.store.set_pinned("tailnet:films", True)
        self.fail_films()
        self.advance(1)
        self.store.catalog(fresh=True)
        self.advance(directory_store.OFFLINE_GRACE_SECONDS + 1)
        catalog = self.store.catalog(fresh=True)
        pinned = {item["id"]: item for item in catalog["pinned"]}
        self.assertEqual(pinned["tailnet:films"]["availability"], "offline")
        self.assertNotIn("tailnet:films", ids(catalog, "inactive"))
        self.store.set_archived("tailnet:films", True)
        self.assertIn("tailnet:films", ids(self.store.catalog(), "inactive"))


def _record_opens(root: str, application_id: str, count: int) -> None:
    store = DirectoryStore(root, tailscale_reader=lambda: {})
    for _ in range(count):
        store.record_open(application_id)


def _register_services(root: str, prefix: str, count: int) -> None:
    store = DirectoryStore(root, tailscale_reader=lambda: {})
    for index in range(count):
        store.register_service(f"{prefix}-{index}", url="http://127.0.0.1:9", title=f"{prefix} {index}")


class RegistryConcurrencyTests(unittest.TestCase):
    """The service records opens while the command line registers: neither may drop the other's entries."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "state"
        self.addCleanup(self.tmp.cleanup)

    def test_concurrent_processes_never_lose_registrations_or_preferences(self):
        context = multiprocessing.get_context("spawn")
        workers = [context.Process(target=_record_opens, args=(str(self.root), "tailnet:films", 60)),
                   context.Process(target=_register_services, args=(str(self.root), "alpha", 30)),
                   context.Process(target=_register_services, args=(str(self.root), "beta", 30))]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(120)
            self.assertEqual(worker.exitcode, 0)
        registry = DirectoryStore(self.root, tailscale_reader=lambda: {})._load_registry()
        expected = {f"{prefix}-{index}" for prefix in ("alpha", "beta") for index in range(30)}
        self.assertEqual(set(registry["applications"]), expected)
        self.assertEqual(registry["preferences"]["tailnet:films"]["open_count"], 60)


if __name__ == "__main__":
    unittest.main()
