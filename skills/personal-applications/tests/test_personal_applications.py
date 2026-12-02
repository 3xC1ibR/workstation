#!/usr/bin/env python3
"""Unit and integration tests for the personal application directory."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from directory_server import make_server, render_pwa_icon_png
from directory_store import DirectoryError, DirectoryStore
import personal_applications


def http_request(url: str, *, method: str = "GET", data: dict | None = None, headers: dict | None = None):
    encoded = json.dumps(data).encode("utf-8") if data is not None else None
    merged_headers = dict(headers or {})
    if encoded is not None and "Content-Type" not in merged_headers:
        merged_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=encoded, headers=merged_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as error:
        return error.code, error.read(), dict(error.headers)


class DirectoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "state"
        self.status_inbox = Path(self.tmp.name) / "status-inbox"
        self.status_inbox.mkdir(parents=True)
        (self.status_inbox / "viewer").mkdir(parents=True)
        (self.status_inbox / "viewer" / "configuration.json").write_text(
            json.dumps({"public_url": "https://workstation.tailnet.ts.net/status"}),
            encoding="utf-8",
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_publish_single_html_and_state_persistence(self):
        store = DirectoryStore(self.root, status_inbox=self.status_inbox, tailscale_reader=lambda: {})
        html_file = Path(self.tmp.name) / "events.html"
        html_file.write_text("<!doctype html><title>Weekend Events</title><h1>Events</h1>", encoding="utf-8")

        entry = store.publish_static("weekend-events", html_file, summary="Curated picks", pin=True)
        self.assertEqual(entry["id"], "weekend-events")
        self.assertEqual(entry["title"], "Weekend Events")
        self.assertIsNotNone(store.resolve_site_file("weekend-events", ""))
        self.assertIsNone(store.resolve_site_file("weekend-events", "../../etc/passwd"))

        # Built-in state KV
        empty = store.read_application_state("weekend-events")
        self.assertIsNone(empty["state"])
        self.assertEqual(empty["revision"], 0)
        saved = store.write_application_state("weekend-events", {"favorites": ["jazz"]})
        self.assertEqual(saved["revision"], 1)
        loaded = store.read_application_state("weekend-events")
        self.assertEqual(loaded["state"], {"favorites": ["jazz"]})

    def test_publish_rejects_invalid_identifier_and_missing_index(self):
        store = DirectoryStore(self.root, status_inbox=self.status_inbox, tailscale_reader=lambda: {})
        empty_dir = Path(self.tmp.name) / "empty"
        empty_dir.mkdir()
        with self.assertRaises(DirectoryError):
            store.publish_static("Bad_Slug", empty_dir)
        with self.assertRaises(DirectoryError):
            store.publish_static("valid-slug", empty_dir)

    def test_tailscale_and_status_discovery_deduplication_and_promotion(self):
        # Create two versions of a Status delivery and one Status report with interactive.html
        d1 = self.status_inbox / "deliveries" / "aaa111"
        d2 = self.status_inbox / "deliveries" / "bbb222"
        r1 = self.status_inbox / "reports" / "rrr111"
        for folder in (d1, d2, r1):
            folder.mkdir(parents=True)
        (d1 / "delivery.json").write_text(
            json.dumps(
                {
                    "id": "aaa111",
                    "key": "chicago-events",
                    "title": "Events v1",
                    "summary": "Old",
                    "received_at": "2026-11-24T10:00:00+00:00",
                    "interactive": {"kind": "document", "address": None},
                }
            ),
            encoding="utf-8",
        )
        (d1 / "interactive.html").write_text("<title>v1</title>", encoding="utf-8")
        (d2 / "delivery.json").write_text(
            json.dumps(
                {
                    "id": "bbb222",
                    "key": "chicago-events",
                    "title": "Events v2",
                    "summary": "Latest interactive shortlist",
                    "received_at": "2026-11-25T10:00:00+00:00",
                    "interactive": {"kind": "document", "address": None},
                }
            ),
            encoding="utf-8",
        )
        (d2 / "interactive.html").write_text("<title>Chicago Events</title><p>Hello</p>", encoding="utf-8")
        (r1 / "manifest.json").write_text(
            json.dumps(
                {
                    "id": "rrr111",
                    "title": "Playground Report",
                    "summary": "Interactive lab",
                    "received_at": "2026-11-26T10:00:00+00:00",
                    "origin": {"operation": "playground-op"},
                    "interactive": {"kind": "document", "address": None},
                }
            ),
            encoding="utf-8",
        )
        (r1 / "interactive.html").write_text("<title>Playground</title>", encoding="utf-8")

        fake_serve = {
            "Web": {
                "workstation.tailnet.ts.net:443": {
                    "Handlers": {
                        "/": {"Proxy": "http://127.0.0.1:60549"},
                        "/status": {"Proxy": "http://127.0.0.1:8766"},
                        "/films": {"Proxy": "http://127.0.0.1:8815"},
                        "/crt": {"Proxy": "http://127.0.0.1:8797"},
                    }
                },
                "workstation.tailnet.ts.net:8447": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:8768"}}
                },
            }
        }

        def fake_probe(url: str) -> dict:
            if ":8815" in url:
                return {"reachable": True, "title": "Night Screening", "status_code": 200}
            return {"reachable": False, "title": None, "status_code": None}

        store = DirectoryStore(
            self.root,
            status_inbox=self.status_inbox,
            tailscale_reader=lambda: fake_serve,
            probe_fn=fake_probe,
            self_port=8768,
            self_public_port=8447,
        )

        catalog = store.catalog()
        self.assertEqual(catalog["workspace_links"]["ribbon_field_url"], "https://workstation.tailnet.ts.net")
        self.assertEqual(catalog["workspace_links"]["status_url"], "https://workstation.tailnet.ts.net/status")

        active_ids = [item["id"] for item in catalog["active"]]
        self.assertEqual(active_ids, ["tailnet:films"])
        self.assertEqual(catalog["active"][0]["title"], "Night Screening")

        inactive_ids = [item["id"] for item in catalog["inactive"]]
        self.assertEqual(inactive_ids, ["tailnet:crt"])

        doc_ids = [item["id"] for item in catalog["documents"]]
        self.assertEqual(set(doc_ids), {"status:delivery:chicago-events", "status:report:playground-op"})
        events_doc = next(item for item in catalog["documents"] if item["id"] == "status:delivery:chicago-events")
        self.assertEqual(events_doc["title"], "Events v2")

        # Promote the Status delivery to a hosted app on :8447
        promoted = store.promote_status_item("status:delivery:chicago-events", identifier="chicago-events", pin=True)
        self.assertEqual(promoted["id"], "chicago-events")
        after = store.catalog()
        self.assertIn("chicago-events", [item["id"] for item in after["pinned"]])
        self.assertNotIn("status:delivery:chicago-events", [item["id"] for item in after["documents"]])


class DirectoryServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "state"
        self.status_inbox = Path(self.tmp.name) / "status-inbox"
        self.status_inbox.mkdir(parents=True)

        # Start a tiny upstream server to verify /proxy/<id>/ forwarding.
        class UpstreamHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                body = f"upstream:{self.path}".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), UpstreamHandler)
        self.upstream_port = self.upstream.server_port
        threading.Thread(target=self.upstream.serve_forever, daemon=True).start()

        self.store = DirectoryStore(self.root, status_inbox=self.status_inbox, tailscale_reader=lambda: {})
        html_file = Path(self.tmp.name) / "demo.html"
        html_file.write_text("<!doctype html><title>Demo Tool</title><p>Demo body</p>", encoding="utf-8")
        self.store.publish_static("demo-tool", html_file, summary="Sample tool")
        self.store.register_service("backend-tool", port=self.upstream_port, proxy=True, title="Backend Tool")

        self.server = make_server(self.store, port=0, public_url="https://workstation.tailnet.ts.net:8447")
        self.port = self.server.server_port
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.upstream.shutdown()
        self.upstream.server_close()
        self.tmp.cleanup()

    def test_pages_manifest_icons_and_hosted_app(self):
        status, body, headers = http_request(f"{self.base}/")
        self.assertEqual(status, 200)
        self.assertIn(b"Applications", body)

        status, body, _ = http_request(f"{self.base}/manifest.webmanifest")
        self.assertEqual(status, 200)
        manifest = json.loads(body)
        self.assertEqual(manifest["display"], "standalone")

        status, icon, _ = http_request(f"{self.base}/icon-192.png")
        self.assertEqual(status, 200)
        self.assertTrue(icon.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(icon, render_pwa_icon_png(192))

        status, viewer, _ = http_request(f"{self.base}/open/demo-tool")
        self.assertEqual(status, 200)
        self.assertIn(b"/applications/demo-tool/", viewer)

        status, app_html, _ = http_request(f"{self.base}/applications/demo-tool/")
        self.assertEqual(status, 200)
        self.assertIn(b"Demo body", app_html)

    def test_state_api_and_csrf_protected_mutations(self):
        # Per-app state PUT & GET
        status, body, _ = http_request(
            f"{self.base}/api/applications/demo-tool/state",
            method="PUT",
            data={"state": {"count": 7}},
            headers={"Origin": self.base},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["state"], {"count": 7})

        status, body, _ = http_request(f"{self.base}/api/applications/demo-tool/state")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["revision"], 1)

        # Cross-origin state write rejected
        status, _, _ = http_request(
            f"{self.base}/api/applications/demo-tool/state",
            method="PUT",
            data={"state": {"bad": True}},
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(status, 403)

        # Mutation without token rejected
        status, _, _ = http_request(
            f"{self.base}/api/pin",
            method="POST",
            data={"id": "demo-tool", "pinned": True},
            headers={"Origin": self.base},
        )
        self.assertEqual(status, 403)

        # Fetch token and pin
        _, cfg_body, _ = http_request(f"{self.base}/api/config")
        token = json.loads(cfg_body)["token"]
        status, _, _ = http_request(
            f"{self.base}/api/pin",
            method="POST",
            data={"id": "demo-tool", "pinned": True},
            headers={"Origin": self.base, "X-Directory-Token": token},
        )
        self.assertEqual(status, 200)

        _, cat_body, _ = http_request(f"{self.base}/api/catalog")
        catalog = json.loads(cat_body)
        self.assertEqual([item["id"] for item in catalog["pinned"]], ["demo-tool"])

    def test_reverse_proxy_and_cli_publish(self):
        status, body, _ = http_request(f"{self.base}/proxy/backend-tool/hello?x=1")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"upstream:/hello?x=1")

        # Test CLI publish
        html_file = Path(self.tmp.name) / "cli_app.html"
        html_file.write_text("<!doctype html><title>CLI App</title>", encoding="utf-8")
        exit_code = personal_applications.main(
            ["--state-home", str(self.root), "--status-inbox", str(self.status_inbox), "publish", "cli-app", str(html_file)]
        )
        self.assertEqual(exit_code, 0)
        self.assertIsNotNone(self.store.resolve_site_file("cli-app", "index.html"))


if __name__ == "__main__":
    unittest.main()
