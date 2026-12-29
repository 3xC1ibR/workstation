"""Host-only forwarding authority, CLI discovery, and expiry without a live Tailscale dependency."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from delivery_store import publish
from ribbon_field_asks import AskReader, AskReopenError
from status_server import make_server, read_peer_policy, read_tailscale_self_addresses, TailscaleAddressCache

HOST = "machine.example.ts.net"
ORIGIN = "https://" + HOST
SELF_IPS = ("192.0.2.19", "2001:db8::1")


class TailscaleDiscoveryTests(unittest.TestCase):
    def test_private_policy(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "peer_policy.json"
            self.assertFalse(read_peer_policy(path)[0])
            for labels in ["phone", [None], ["*"], ["a.b"], ["phone"]]:
                path.write_text(json.dumps(dict(trusted_peers=labels, feedback_origin=ORIGIN + ":8447")))
                self.assertEqual(read_peer_policy(path)[0], {"phone"} if labels == ["phone"] else set())

    def result(self, **changes):
        value = {"BackendState": "Running", "Self": {"TailscaleIPs": list(SELF_IPS)}}
        return subprocess.CompletedProcess([], 0, json.dumps({**value, **changes}), "")

    def test_path_discovery_and_both_application_locations(self):
        with patch("status_server.shutil.which", return_value="/test/tailscale"), \
             patch("status_server.Path.home", return_value=Path("/test/home")), \
             patch("status_server.subprocess.run", side_effect=[FileNotFoundError(), FileNotFoundError(), self.result()]) as run:
            self.assertEqual(read_tailscale_self_addresses(), frozenset(map(ipaddress.ip_address, SELF_IPS)))
        self.assertEqual([call.args[0] for call in run.call_args_list], [
            ["/test/tailscale", "status", "--json"],
            ["/Applications/Tailscale.app/Contents/MacOS/Tailscale", "status", "--json"],
            ["/test/home/Applications/Tailscale.app/Contents/MacOS/Tailscale", "status", "--json"],
        ])
        for call in run.call_args_list:
            self.assertEqual(call.kwargs["env"], {**os.environ, "TAILSCALE_BE_CLI": "1"})
            self.assertEqual(call.kwargs["timeout"], 6)
            self.assertTrue(call.kwargs["check"])

    def test_inactive_malformed_and_unavailable_discovery_grant_no_authority(self):
        cases = [self.result(BackendState="Stopped"), self.result(BackendState="Starting"),
                 self.result(Self={}), self.result(Self={"TailscaleIPs": [SELF_IPS[0], "invalid"]}),
                 self.result(Self={"TailscaleIPs": SELF_IPS[0]}), self.result(Self={"TailscaleIPs": [100]}),
                 subprocess.CompletedProcess([], 0, "invalid json", ""),
                 subprocess.TimeoutExpired("tailscale", 3), FileNotFoundError(),
                 subprocess.CalledProcessError(1, "tailscale")]
        for result in cases:
            with self.subTest(result=result), patch("status_server.shutil.which", return_value=None), \
                 patch("status_server.subprocess.run", **({"side_effect": result} if isinstance(result, Exception) else {"return_value": result})):
                self.assertEqual(read_tailscale_self_addresses(), frozenset())

    def test_named_personal_client_peers_qualify_while_server_and_foreign_peers_do_not(self):
        self_node = {"TailscaleIPs": list(SELF_IPS), "DNSName": "machine.example.ts.net.", "UserID": 42}
        peers = {
            "iphone": {"HostName": "localhost", "DNSName": "client-b.example.ts.net.", "UserID": 42, "TailscaleIPs": ["192.0.2.18", "2001:db8::2"]},
            "ipad": {"HostName": "localhost", "DNSName": "client-a.example.ts.net.", "UserID": 42, "TailscaleIPs": ["192.0.2.11"]},
            "palma": {"HostName": "Reader", "DNSName": "client-c.example.ts.net.", "UserID": 42, "TailscaleIPs": ["192.0.2.12"]},
            "second_mac": {"HostName": "Laptop", "DNSName": "client-d.example.ts.net.", "UserID": 42, "TailscaleIPs": ["192.0.2.10"]},
            "foreign_tailnet": {"HostName": "localhost", "DNSName": "client-b.other-tailnet.ts.net.", "UserID": 42, "TailscaleIPs": ["192.0.2.20"]},
            "other_user": {"HostName": "localhost", "DNSName": "client-b.example.ts.net.", "UserID": 43, "TailscaleIPs": ["192.0.2.21"]},
            "sharee": {"HostName": "localhost", "DNSName": "client-b.example.ts.net.", "UserID": 42, "ShareeNode": True, "TailscaleIPs": ["192.0.2.22"]},
            "printer": {"HostName": "printer", "DNSName": "printer.example.ts.net.", "UserID": 42, "TailscaleIPs": ["192.0.2.15"]},
            "server-c": {"HostName": "server-c", "DNSName": "server-c.example.ts.net.", "UserID": 42, "TailscaleIPs": ["192.0.2.14"]},
            "vm": {"HostName": "server-a", "DNSName": "server-a.example.ts.net.", "UserID": 42, "TailscaleIPs": ["192.0.2.17"]},
            "server-b": {"HostName": "server-b", "DNSName": "server-b.example.ts.net.", "UserID": 42, "TailscaleIPs": ["192.0.2.16"]},
        }
        with patch("status_server.shutil.which", return_value="/test/tailscale"), \
             patch("status_server.subprocess.run", return_value=self.result(Self=self_node, Peer=peers)):
            self.assertEqual(read_tailscale_self_addresses(set()), frozenset(map(ipaddress.ip_address, SELF_IPS)))
            allowed = read_tailscale_self_addresses({"client-a", "client-b", "client-c", "client-d"})
        expected = frozenset(map(ipaddress.ip_address, (*SELF_IPS, "192.0.2.18", "2001:db8::2", "192.0.2.11", "192.0.2.12", "192.0.2.10")))
        self.assertEqual(allowed, expected)

    def test_cache_normalizes_serializes_and_keeps_good_addresses_through_failures(self):
        now, calls, values = [0], [], [list(SELF_IPS)]
        def read():
            calls.append(True)
            value = values[0]
            if isinstance(value, Exception):
                raise value
            return value
        cache = TailscaleAddressCache(read, ttl=10, clock=lambda: now[0], retry=2, retain=100)
        with ThreadPoolExecutor(max_workers=4) as workers:
            results = list(workers.map(lambda _: cache.current(), range(12)))
        both = frozenset(map(ipaddress.ip_address, SELF_IPS))
        self.assertTrue(all(result == both for result in results))
        self.assertEqual(len(calls), 1)
        # A failed or empty read (the live failure: a timed-out command) keeps the last good addresses and retries soon.
        for failure in (OSError("Unavailable"), []):
            values[0], now[0] = failure, now[0] + 10
            self.assertEqual(cache.current(), both)
        reads = len(calls)
        now[0] += 1
        self.assertEqual(cache.current(), both)
        self.assertEqual(len(calls), reads)                  # within the retry interval, no new read
        now[0] += 1
        values[0] = [SELF_IPS[0]]
        self.assertEqual(cache.current(), frozenset([ipaddress.ip_address(SELF_IPS[0])]))
        # Retention is bounded: once the last good read is older than `retain`, failures grant nothing.
        values[0] = OSError("Unavailable")
        now[0] += 101
        self.assertEqual(cache.current(), frozenset())
        for ttl in (0, -1, 61, float("inf"), float("nan")):
            with self.subTest(ttl=ttl), self.assertRaises(ValueError):
                TailscaleAddressCache(read, ttl=ttl)

    def test_cache_that_never_read_successfully_grants_nothing(self):
        cache = TailscaleAddressCache(lambda: [], ttl=10, clock=lambda: 0)
        self.assertEqual(cache.current(), frozenset())
        cache = TailscaleAddressCache(lambda: (_ for _ in ()).throw(OSError("Unavailable")), ttl=10, clock=lambda: 0)
        self.assertEqual(cache.current(), frozenset())

    def test_background_refresh_never_blocks_a_request(self):
        now, release, started = [0], threading.Event(), threading.Event()
        def read():
            if now[0]:
                started.set()
                release.wait(5)                              # a slow Tailscale command
            return list(SELF_IPS)
        cache = TailscaleAddressCache(read, ttl=10, clock=lambda: now[0], background=True)
        both = frozenset(map(ipaddress.ip_address, SELF_IPS))
        self.assertEqual(cache.current(), both)
        now[0] = 10
        began = time.monotonic()
        self.assertEqual(cache.current(), both)
        self.assertLess(time.monotonic() - began, 0.5)
        self.assertTrue(started.wait(2))
        release.set()

    def test_first_request_after_a_quiet_night_reads_the_addresses_before_answering(self):
        # A page asks once and keeps the answer, so a temporary "not trusted" broke Approve until it was reloaded.
        now, both = [0], frozenset(map(ipaddress.ip_address, SELF_IPS))
        cache = TailscaleAddressCache(lambda: list(SELF_IPS), ttl=10, clock=lambda: now[0], retain=100, background=True)
        self.assertEqual(cache.current(), both)
        now[0] = 5000
        self.assertEqual(cache.current(), both)
        warming = TailscaleAddressCache(lambda: list(SELF_IPS), ttl=10, clock=lambda: now[0], background=True)
        warming.refreshing = True                            # a page that loads while the service starts
        self.assertEqual(warming.current(), both)


class LocalForwardingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root, self.forwarded, self.reads, self.now = Path(directory.name), [], [], [0]
        self.addresses = list(SELF_IPS)
        self.identifier = publish({"title": "Forwarding verification", "summary": "Test delivery."},
                                  workspace="/project", thread_id="publisher", root=self.root)
        self.ask = {"id": 7, "session_id": "publisher", "title": "Approve verification", "kind": "approval"}
        self.history = []
        self.reopen_failure = None
        self.server = make_server(self.root, 0, public_url=ORIGIN + "/status", tailscale_ip_reader=self.read_addresses,
                                  tailscale_ip_ttl=5, tailscale_ip_clock=lambda: self.now[0],
                                  ask_reader=AskReader(lambda: {"available": True, "reason": None, "asks": [self.ask], "history": list(self.history)}),
                                  ask_resolver=lambda *args, **kwargs: self.forward("resolution", args, kwargs),
                                  ask_reopener=self.reopen,
                                  ask_replier=lambda *args: self.forward("reply", args),
                                  message_sender=lambda *args: self.forward("message", args))
        worker = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.token = self.request("/api/config", remote=False)[1]["token"]

    def read_addresses(self):
        self.reads.append(True)
        return self.addresses

    def forward(self, *args):
        self.forwarded.append(args)
        return {"queued": True}

    def reopen(self, ask_id):
        if self.reopen_failure:
            raise self.reopen_failure
        self.history[:] = [ask for ask in self.history if ask["id"] != ask_id]
        self.forward("reopen", ask_id)
        return {"id": ask_id, "status": "open", "resolution": None}

    def request(self, path, body=None, *, remote=True, forwarded=(), headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        self.addCleanup(connection.close)
        fields = {"Host": HOST if remote else f"127.0.0.1:{self.server.server_port}",
                  "Origin": ORIGIN if remote else f"http://127.0.0.1:{self.server.server_port}", "X-Status-Token": self.token if hasattr(self, "token") else ""}
        fields.update(headers or {})
        connection.putrequest("GET" if body is None else "POST", ("/status" if remote else "") + path, skip_host=True)
        for name, value in fields.items():
            if value is not None:
                connection.putheader(name, value)
        for value in forwarded:
            connection.putheader("X-Forwarded-For", value)
        content = json.dumps(body).encode() if body is not None else None
        if content:
            connection.putheader("Content-Type", "application/json")
            connection.putheader("Content-Length", str(len(content)))
        connection.endheaders(content)
        response = connection.getresponse()
        return response.status, json.loads(response.read())

    def posts(self):
        return [("/api/ask-resolution", {"id": 7, "body": {"resolution": "approved"}}),
                ("/api/ask-reopen", {"id": 7}),
                ("/api/ask-reply", {"id": 7, "text": "Please clarify."}),
                ("/api/item-message", {"kind": "delivery", "id": self.identifier, "message": "Explain."})]

    def test_loopback_and_normalized_self_ipv4_and_ipv6_forward_all_four_actions(self):
        for remote, forwarded in [(False, ()), (True, (SELF_IPS[0],)), (True, (SELF_IPS[1],)),
                                  (True, (" 2001:0DB8:0:0:0:0:0:1 ",))]:
            with self.subTest(remote=remote, forwarded=forwarded):
                self.assertTrue(self.request("/api/config", remote=remote, forwarded=forwarded)[1]["local_forwarding"])
                for path, body in self.posts():
                    self.assertEqual(self.request(path, body, remote=remote, forwarded=forwarded)[0], 200)
        self.assertEqual(len(self.forwarded), 16)
        self.assertEqual(len(self.reads), 1)

    def test_reopen_refreshes_cached_history_only_after_acceptance(self):
        self.history.append({**self.ask, "id": 8, "status": "resolved", "resolution": "dismissed"})
        self.history.append({**self.ask, "id": 9, "status": "snoozed"})
        self.assertIs(self.request("/api/config", remote=False)[1]["ask_reopen"], True)
        review = lambda: self.request("/api/review", remote=False)[1]["asks"]["history"]
        self.assertEqual([ask["id"] for ask in review()], [8])
        generation = self.server.ask_reader.generation
        for status in (400, 503):
            self.reopen_failure = AskReopenError(status, "Upstream rejected or unavailable.")
            self.assertEqual(self.request("/api/ask-reopen", {"id": 8}, remote=False),
                             (status, {"error": "Upstream rejected or unavailable."}))
            self.assertEqual(self.server.ask_reader.generation, generation)
            self.assertEqual(review()[0]["id"], 8)
        self.reopen_failure = None
        self.assertEqual(self.request("/api/ask-reopen", {"id": 8}, remote=False),
                         (200, {"id": 8, "status": "open", "resolution": None}))
        self.assertEqual(self.server.ask_reader.generation, generation + 1)
        self.assertEqual(review(), [])
        log = self.root / "viewer/ask-action-failures.jsonl"
        entries = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual([(entry["ask_id"], entry["operation"], entry["status"], entry["source"]) for entry in entries],
                         [(8, "reopen", 400, "loopback"), (8, "reopen", 503, "loopback")])
        self.assertNotIn("Upstream rejected", log.read_text())

    def test_reopen_and_client_failure_accept_only_expected_fields(self):
        for body in ({}, {"id": True}, {"id": 7, "body": {}}, {"id": "7"}, {"id": -1}):
            self.assertEqual(self.request("/api/ask-reopen", body, remote=False)[0], 400)
        self.assertEqual(self.forwarded, [])
        entry = {"id": 7, "action": "dismiss", "status": 503, "source": "paired-browser"}
        for invalid in ({**entry, "error": "unexpected"}, {**entry, "status": 200}, {**entry, "source": "loopback"}):
            self.assertEqual(self.request("/api/ask-action-failure", invalid, remote=False)[0], 400)
        self.assertEqual(self.request("/api/ask-action-failure", entry, headers={"X-Status-Token": "wrong"})[0], 403)
        self.assertEqual(self.request("/api/ask-action-failure", entry)[0], 200)
        log = self.root / "viewer/ask-action-failures.jsonl"
        logged = json.loads(log.read_text())
        self.assertEqual((logged["route"], logged["source"], logged["status"]), ("/api/ask-resolution", "paired-browser", 503))

    def test_other_devices_missing_invalid_multi_hop_and_duplicate_headers_are_refused(self):
        cases = [(), ("192.0.2.13",), ("",), ("invalid",), ("unknown",), ("192.0.2.19:443",),
                 ("[" + SELF_IPS[1] + "]",), (SELF_IPS[1] + "%en0",),
                 (SELF_IPS[0] + ", 192.0.2.13",), ("192.0.2.13, " + SELF_IPS[0],),
                 (SELF_IPS[0] + ", " + SELF_IPS[1],), (SELF_IPS[0] + ",",),
                 (SELF_IPS[0], "192.0.2.13"), ("192.0.2.13", SELF_IPS[0]),
                 (SELF_IPS[0], SELF_IPS[0]), (SELF_IPS[0], ""), (SELF_IPS[0] + ", " + SELF_IPS[0],)]
        for forwarded in cases:
            with self.subTest(forwarded=forwarded):
                self.assertFalse(self.request("/api/config", forwarded=forwarded)[1]["local_forwarding"])
                for path, body in self.posts():
                    self.assertEqual(self.request(path, body, forwarded=forwarded)[0], 403)
        self.assertEqual(self.forwarded, [])

    def test_self_ip_never_bypasses_host_origin_or_token_checks(self):
        for headers in ({"Host": "untrusted.invalid"}, {"Origin": None}, {"Origin": "null"},
                        {"Origin": "https://untrusted.invalid"}, {"X-Status-Token": None}, {"X-Status-Token": "incorrect"}):
            for path, body in self.posts():
                with self.subTest(headers=headers, path=path):
                    self.assertEqual(self.request(path, body, forwarded=(SELF_IPS[0],), headers=headers)[0], 403)
        self.assertEqual(self.forwarded, [])

    def test_failed_address_reads_keep_forwarding_for_this_mac(self):
        """The 2026-12-10 failure: a timed-out Tailscale read made this Mac's own browser a stranger for a minute."""
        self.assertTrue(self.request("/api/config", forwarded=(SELF_IPS[0],))[1]["local_forwarding"])
        self.addresses, self.now[0] = [], 5
        self.assertTrue(self.request("/api/config", forwarded=(SELF_IPS[0],))[1]["local_forwarding"])
        for path, body in self.posts():
            self.assertEqual(self.request(path, body, forwarded=(SELF_IPS[0],))[0], 200)
        self.assertFalse(self.request("/api/config", forwarded=("192.0.2.13",))[1]["local_forwarding"])


if __name__ == "__main__":
    unittest.main()
