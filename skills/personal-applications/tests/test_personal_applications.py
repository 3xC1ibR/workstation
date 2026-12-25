#!/usr/bin/env python3
"""Unit and integration tests for the personal application directory."""
from __future__ import annotations

import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import plistlib
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from directory_icons import choose_icon_href, decode_data_uri, extract_icon_links, sniff_image_type
import directory_server
from directory_server import make_server, render_pwa_icon_png
from directory_store import DirectoryError, DirectoryStore, read_tailscale_serve_config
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


class LaunchAgentInstallationTests(unittest.TestCase):
    def test_launcher_is_installed_without_launchd_throttling(self):
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.object(directory_server.Path, "home", return_value=Path(home)), \
                mock.patch.object(directory_server, "install_runtime", return_value="/runtime/python"), \
                mock.patch.object(directory_server.subprocess, "run") as run, \
                mock.patch.object(directory_server, "wait_for_service", return_value={}), \
                mock.patch.object(directory_server.time, "sleep"):
            receipt = directory_server.install_launch_agent(Path(home) / "state", 8768)
            definition = plistlib.loads(Path(receipt["plist"]).read_bytes())
            self.assertTrue(receipt["plist"].startswith(home))
        self.assertEqual(definition["ProcessType"], "Interactive")
        self.assertTrue(definition["KeepAlive"])
        self.assertEqual([call.args[0][1] for call in run.call_args_list], ["bootout", "bootstrap"])


class DirectoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "state"

    def tearDown(self):
        self.tmp.cleanup()

    def test_publish_single_html_and_state_persistence(self):
        store = DirectoryStore(self.root, tailscale_reader=lambda: {})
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

    def test_publish_expiry_archives_until_the_user_restores_it(self):
        store = DirectoryStore(self.root, tailscale_reader=lambda: {})
        page = Path(self.tmp.name) / "menu.html"
        page.write_text("<!doctype html><title>Holiday Menu</title>", encoding="utf-8")

        def section_of(identifier):
            data = store.catalog(base_origin="http://127.0.0.1:1", fresh=True)
            for name in ("pinned", "active", "inactive"):
                for item in data[name]:
                    if item["id"] == identifier:
                        return name, item
            raise AssertionError(identifier)

        entry = store.publish_static("holiday-menu", page, expires_on="2099-12-31", pin=True)
        self.assertEqual(entry["expires_on"], "2099-12-31")
        self.assertEqual(section_of("holiday-menu")[0], "pinned")

        store.publish_static("holiday-menu", page, expires_on="2026-01-01")
        name, item = section_of("holiday-menu")
        self.assertEqual(name, "inactive")
        self.assertTrue(item["archived"])
        self.assertTrue(item["expired"])

        # Republishing without a date keeps the earlier one.
        self.assertEqual(store.publish_static("holiday-menu", page)["expires_on"], "2026-01-01")

        # Unarchiving after the expiry date returns the application to its earlier place.
        store.set_archived("holiday-menu", False)
        name, item = section_of("holiday-menu")
        self.assertEqual(name, "pinned")
        self.assertFalse(item.get("expired", False))

        # 'none' clears the date.
        self.assertNotIn("expires_on", store.publish_static("holiday-menu", page, expires_on="none"))
        with self.assertRaises(DirectoryError):
            store.publish_static("holiday-menu", page, expires_on="12/24/2026")

    def test_publish_rejects_invalid_identifier_and_missing_index(self):
        store = DirectoryStore(self.root, tailscale_reader=lambda: {})
        empty_dir = Path(self.tmp.name) / "empty"
        empty_dir.mkdir()
        with self.assertRaises(DirectoryError):
            store.publish_static("Bad_Slug", empty_dir)
        with self.assertRaises(DirectoryError):
            store.publish_static("valid-slug", empty_dir)

    def test_tailscale_discovery_probes_and_excludes_self(self):
        fake_serve = {
            "Web": {
                "workstation.tailnet.ts.net:443": {
                    "Handlers": {
                        "/": {"Proxy": "http://127.0.0.1:60549"},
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
            if ":60549" in url:
                return {"reachable": True, "title": "Root App", "status_code": 200}
            if ":8815" in url:
                return {"reachable": True, "title": "Night Screening", "status_code": 200}
            return {"reachable": False, "title": None, "status_code": None}

        store = DirectoryStore(
            self.root,
            tailscale_reader=lambda: fake_serve,
            probe_fn=fake_probe,
            self_port=8768,
            self_public_port=8447,
        )

        catalog = store.catalog()
        self.assertNotIn("documents", catalog)
        self.assertNotIn("workspace_links", catalog)

        active_by_id = {item["id"]: item for item in catalog["active"]}
        self.assertEqual(set(active_by_id.keys()), {"tailnet:root", "tailnet:films"})
        self.assertEqual(active_by_id["tailnet:films"]["title"], "Night Screening")
        self.assertEqual(active_by_id["tailnet:films"]["url"], "https://workstation.tailnet.ts.net/films/")
        self.assertEqual(active_by_id["tailnet:root"]["title"], "Root App")
        self.assertEqual(active_by_id["tailnet:root"]["url"], "https://workstation.tailnet.ts.net/")

        inactive_ids = [item["id"] for item in catalog["inactive"]]
        self.assertEqual(inactive_ids, ["tailnet:crt"])

    def test_tailscale_reader_sets_cli_mode_env_for_launchd(self):
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["env"] = kwargs.get("env")
            captured["stdin"] = kwargs.get("stdin")
            return subprocess.CompletedProcess(cmd, 0, stdout='{"Web": {}}', stderr="")

        with mock.patch("directory_store.find_tailscale_binary", return_value="/Applications/Tailscale.app/Contents/MacOS/Tailscale"):
            with mock.patch("directory_store.subprocess.run", side_effect=fake_run):
                result = read_tailscale_serve_config()

        self.assertEqual(result, {"Web": {}})
        self.assertEqual(captured["env"]["TAILSCALE_BE_CLI"], "1")
        self.assertEqual(captured["stdin"], subprocess.DEVNULL)


SVG_ICON = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" fill="#1d1d1f"/></svg>'
PNG_HEADER = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24


class ApplicationIconTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "state"

    def tearDown(self):
        self.tmp.cleanup()

    def test_icon_declarations_are_parsed_and_ranked(self):
        html_text = (
            '<link rel="stylesheet" href="app.css">'
            "<link rel='icon' href='favicon.ico'>"
            '<link href="/touch.png" rel="apple-touch-icon" sizes="180x180">'
            '<link rel="icon" type="image/svg+xml" href="icon.svg">'
        )
        links = extract_icon_links(html_text)
        self.assertEqual([link["href"] for link in links], ["favicon.ico", "/touch.png", "icon.svg"])
        self.assertEqual(choose_icon_href(links), "/touch.png")
        self.assertEqual(choose_icon_href(links[:1] + links[2:]), "icon.svg")
        self.assertIsNone(choose_icon_href(extract_icon_links('<link rel="stylesheet" href="a.css">')))

    def test_content_sniffing_and_data_uri_decoding(self):
        self.assertEqual(sniff_image_type(PNG_HEADER), "image/png")
        self.assertEqual(sniff_image_type(SVG_ICON), "image/svg+xml")
        self.assertEqual(sniff_image_type(b'<?xml version="1.0"?><svg/>'), "image/svg+xml")
        self.assertIsNone(sniff_image_type(b"<!doctype html><title>Not an icon</title>"))
        self.assertIsNone(sniff_image_type(b""))
        self.assertEqual(decode_data_uri("data:image/svg+xml,%3Csvg%2F%3E"), b"<svg/>")
        self.assertEqual(decode_data_uri("data:image/png;base64,iVBORw0KGgo="), b"\x89PNG\r\n\x1a\n")
        self.assertIsNone(decode_data_uri("https://example.com/icon.png"))

    def test_hosted_icons_from_declarations_and_conventional_files(self):
        store = DirectoryStore(self.root, tailscale_reader=lambda: {})

        declared = Path(self.tmp.name) / "declared"
        (declared / "art").mkdir(parents=True)
        (declared / "index.html").write_text(
            '<!doctype html><title>Declared</title><link rel="icon" href="art/mark.svg">', encoding="utf-8"
        )
        (declared / "art" / "mark.svg").write_bytes(SVG_ICON)
        store.publish_static("declared-icon", declared)

        conventional = Path(self.tmp.name) / "conventional"
        conventional.mkdir()
        (conventional / "index.html").write_text("<!doctype html><title>Conventional</title>", encoding="utf-8")
        (conventional / "apple-touch-icon.png").write_bytes(PNG_HEADER)
        store.publish_static("conventional-icon", conventional)

        bare = Path(self.tmp.name) / "bare.html"
        bare.write_text("<!doctype html><title>Bare</title>", encoding="utf-8")
        store.publish_static("bare-app", bare)

        items = {item["id"]: item for item in store.catalog()["active"]}
        self.assertTrue(items["declared-icon"]["icon_url"].startswith("/api/icons/declared-icon?v="))
        self.assertTrue(items["conventional-icon"]["icon_url"].startswith("/api/icons/conventional-icon?v="))
        self.assertIsNone(items["bare-app"]["icon_url"])

        self.assertEqual(store.icon_bytes("declared-icon"), (SVG_ICON, "image/svg+xml"))
        self.assertEqual(store.icon_bytes("conventional-icon"), (PNG_HEADER, "image/png"))
        self.assertIsNone(store.icon_bytes("bare-app"))
        self.assertIsNone(store.icon_bytes("unknown-app"))

    def test_discovered_route_icons_resolve_against_public_url_and_stay_sticky(self):
        fake_serve = {
            "Web": {
                "workstation.tailnet.ts.net:443": {
                    "Handlers": {
                        "/films": {"Proxy": "http://127.0.0.1:8815"},
                        "/market": {"Proxy": "http://127.0.0.1:8816"},
                    }
                }
            }
        }
        probe_results = {
            "8815": {"reachable": True, "title": "Films", "icons": [{"rel": "icon", "href": "mark.png", "sizes": "", "type": ""}]},
            "8816": {
                "reachable": True,
                "title": "Market",
                "icons": [{"rel": "icon", "href": "data:image/svg+xml,%3Csvg%2F%3E", "sizes": "", "type": ""}],
            },
        }

        def fake_probe(url: str) -> dict:
            return next((value for port, value in probe_results.items() if f":{port}" in url), {"reachable": False})

        store = DirectoryStore(self.root, tailscale_reader=lambda: fake_serve, probe_fn=fake_probe)
        items = {item["id"]: item for item in store.catalog()["active"]}
        self.assertIsNotNone(items["tailnet:films"]["icon_url"])
        self.assertTrue(items["tailnet:films"]["icon_url"].startswith("/api/icons/tailnet%3Afilms?v="))
        self.assertEqual(store._icon_sources["tailnet:films"], "https://workstation.tailnet.ts.net/films/mark.png")
        self.assertEqual(store.icon_bytes("tailnet:market"), (b"<svg/>", "image/svg+xml"))

        # A later probe that misses the declaration (for example a slow response) keeps the known icon.
        probe_results["8815"] = {"reachable": True, "title": "Films", "icons": []}
        refreshed = {item["id"]: item for item in store.catalog(fresh=True)["active"]}
        self.assertEqual(refreshed["tailnet:films"]["icon_url"], items["tailnet:films"]["icon_url"])

    def test_discovered_titles_and_icons_survive_slow_probes_and_restarts(self):
        fake_serve = {"Web": {"workstation.tailnet.ts.net:443": {"Handlers": {"/ramble": {"Proxy": "http://127.0.0.1:8791"}}}}}
        healthy = {
            "reachable": True,
            "title": "Workspace · Ramble",
            "icons": [{"rel": "apple-touch-icon", "href": "touch.png", "sizes": "", "type": ""}],
        }
        current = {"probe": healthy}

        def probe(url: str) -> dict:
            return current["probe"]

        first = DirectoryStore(self.root, tailscale_reader=lambda: fake_serve, probe_fn=probe).catalog()["active"][0]
        self.assertEqual(first["title"], "Workspace · Ramble")
        self.assertIsNotNone(first["icon_url"])

        # After a restart, a probe that times out before the page head arrives keeps the known title and icon.
        current["probe"] = {"reachable": True, "title": None, "icons": []}
        restarted = DirectoryStore(self.root, tailscale_reader=lambda: fake_serve, probe_fn=probe)
        item = restarted.catalog()["active"][0]
        self.assertEqual(item["title"], "Workspace · Ramble")
        self.assertEqual(item["icon_url"], first["icon_url"])

        # A later successful probe with a new title replaces the remembered one.
        current["probe"] = {"reachable": True, "title": "Ramble", "icons": []}
        self.assertEqual(restarted.catalog(fresh=True)["active"][0]["title"], "Ramble")

    def test_icon_endpoint_serves_sniffed_content_with_restrictive_policy(self):
        store = DirectoryStore(self.root, tailscale_reader=lambda: {})
        site = Path(self.tmp.name) / "site"
        site.mkdir()
        (site / "index.html").write_text(
            '<!doctype html><title>Iconic</title><link rel="icon" href="icon.svg">', encoding="utf-8"
        )
        (site / "icon.svg").write_bytes(SVG_ICON)
        store.publish_static("iconic", site)

        disguised = Path(self.tmp.name) / "disguised"
        disguised.mkdir()
        (disguised / "index.html").write_text(
            '<!doctype html><title>Disguised</title><link rel="icon" href="icon.png">', encoding="utf-8"
        )
        (disguised / "icon.png").write_text("<!doctype html><script>alert(1)</script>", encoding="utf-8")
        store.publish_static("disguised", disguised)

        server = make_server(store, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            status, catalog_body, _ = http_request(f"{base}/api/catalog")
            self.assertEqual(status, 200)
            icon_url = {item["id"]: item for item in json.loads(catalog_body)["active"]}["iconic"]["icon_url"]

            _, payload, _ = http_request(f"{base}/applications/iconic/manifest.webmanifest")
            self.assertEqual(json.loads(payload)["icons"], [
                {"src": "/api/icons/iconic", "type": "image/svg+xml", "sizes": "any"}
            ])

            status, body, headers = http_request(f"{base}{icon_url}")
            self.assertEqual(status, 200)
            self.assertEqual(body, SVG_ICON)
            self.assertEqual(headers["Content-Type"], "image/svg+xml")
            self.assertIn("sandbox", headers["Content-Security-Policy"])
            self.assertIn("max-age", headers["Cache-Control"])

            status, _, _ = http_request(f"{base}/api/icons/disguised")
            self.assertEqual(status, 404)
            status, _, _ = http_request(f"{base}/api/icons/missing-app")
            self.assertEqual(status, 404)

            # Home Screen rasters exist only for bundled marks.
            status, body, headers = http_request(f"{base}/api/icons/kitchen-music?format=png")
            self.assertEqual(status, 200)
            self.assertEqual(headers["Content-Type"], "image/png")
            self.assertEqual(body[:8], b"\x89PNG\r\n\x1a\n")
            status, _, _ = http_request(f"{base}/api/icons/iconic?format=png")
            self.assertEqual(status, 404)
        finally:
            server.shutdown()
            server.server_close()


RECORDING = bytes(range(256)) * 32 * 1024  # 8 MiB, larger than the sockets between client and application hold.


class DirectoryServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "state"

        # Start a tiny upstream server to verify /proxy/<id>/ forwarding.
        self.upstream_changes = changes = []

        class UpstreamHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                changes.append((self.command, self.path))
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_PUT = do_PATCH = do_DELETE = do_POST

            def do_GET(self):
                if self.path == "/manifest.webmanifest":
                    self.send_error(404)
                    return
                if self.path == "/slow":
                    time.sleep(1.5)
                if self.path in ("/recording", "/interrupted"):
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/mp4")
                    self.send_header("Content-Length", str(len(RECORDING)))
                    self.end_headers()
                    if self.command != "HEAD":
                        self.close_connection = True
                        with contextlib.suppress(OSError):
                            self.wfile.write(RECORDING if self.path == "/recording" else RECORDING[:2_000_000])
                    return
                body = f"upstream:{self.path}".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_HEAD = do_GET

        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), UpstreamHandler)
        self.upstream_port = self.upstream.server_port
        threading.Thread(target=self.upstream.serve_forever, daemon=True).start()

        self.store = DirectoryStore(self.root, tailscale_reader=lambda: {})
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
        status, body, _ = http_request(f"{self.base}/")
        self.assertEqual(status, 200)
        self.assertIn(b"Applications", body)
        self.assertNotIn(b"From Status", body)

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

    def test_launcher_and_applications_have_independent_installation_scopes(self):
        launcher = json.loads(http_request(f"{self.base}/manifest.webmanifest")[1])
        self.assertEqual(launcher["id"], "/")  # Original implicit identity.
        self.assertEqual(launcher["start_url"], launcher["scope"])
        status, page, _ = http_request(self.base + launcher["start_url"])
        self.assertEqual(status, 200)
        self.assertIn(b'id="catalog-root"', page)
        for prefix, identifier in (("applications", "demo-tool"), ("proxy", "backend-tool")):
            start = f"/{prefix}/{identifier}/"
            self.assertFalse(start.startswith(launcher["scope"]))
            request = urllib.request.Request(f"{self.base}/open/{identifier}", headers={"User-Agent": "Android"})
            with urllib.request.urlopen(request, timeout=5) as response:
                self.assertEqual(response.geturl(), self.base + start)
            status, viewer, headers = http_request(f"{self.base}/open/{identifier}")
            self.assertEqual(status, 200)
            self.assertIn("manifest-src 'self'", headers["Content-Security-Policy"])
            self.assertIn(f'rel="manifest" href="{start}manifest.webmanifest"'.encode(), viewer)
            status, body, _ = http_request(f"{self.base}{start}manifest.webmanifest")
            self.assertEqual(status, 200)
            manifest = json.loads(body)
            for key in ("id", "start_url", "scope"):
                self.assertEqual(manifest[key], start)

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
            ["--state-home", str(self.root), "publish", "cli-app", str(html_file)]
        )
        self.assertEqual(exit_code, 0)
        self.assertIsNotNone(self.store.resolve_site_file("cli-app", "index.html"))

    def test_foreign_pages_cannot_change_proxied_applications(self):
        url = f"{self.base}/proxy/backend-tool/change"
        refused = ({"Origin": "https://evil.example"}, {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"},
                   {"Origin": "https://workstation.tailnet.ts.net.evil.example"})
        accepted = ({"Origin": self.base}, {"Origin": "https://workstation.tailnet.ts.net:8447"},
                    {"Origin": "https://workstation.tailnet.ts.net"}, {"Sec-Fetch-Site": "same-origin"}, {})
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            for headers in refused:
                with self.subTest(method=method, headers=headers):
                    self.assertEqual(http_request(url, method=method, data={}, headers=headers)[0], 403)
        self.assertEqual(self.upstream_changes, [])
        for headers in accepted:
            with self.subTest(headers=headers):
                self.assertEqual(http_request(url, method="POST", data={}, headers=headers)[0], 200)
        self.assertEqual(len(self.upstream_changes), len(accepted))

    def test_unread_request_body_is_never_parsed_as_another_request(self):
        host = "workstation.tailnet.ts.net:8447"
        hidden = (f"POST /proxy/backend-tool/change HTTP/1.1\r\nHost: {host}\r\nOrigin: https://{host}\r\n"
                  "Content-Type: application/json\r\nContent-Length: 2\r\n\r\n{}")
        for method, path in (("POST", "/nowhere"), ("POST", "/api/pin"), ("PUT", "/nowhere"), ("DELETE", "/nowhere"),
                             ("PATCH", "/nowhere"), ("OPTIONS", "/nowhere"), ("GET", "/health"),
                             ("POST", "/proxy/unregistered/"), ("POST", "/proxy/backend-tool/change"),
                             ("POST", "/api/operations/jobs/control"), ("POST", "/api/feedback")):
            with self.subTest(method=method, path=path), socket.create_connection(("127.0.0.1", self.port), timeout=5) as client:
                client.sendall((f"{method} {path} HTTP/1.1\r\nHost: {host}\r\nOrigin: https://evil.example\r\n"
                                f"Content-Type: text/plain\r\nContent-Length: {len(hidden)}\r\n\r\n{hidden}").encode())
                received = b""
                try:
                    while chunk := client.recv(65536):
                        received += chunk
                except ConnectionResetError:
                    pass
                self.assertEqual(received.count(b"HTTP/1.1 "), 1)
        self.assertEqual(self.upstream_changes, [])

    def read_proxied(self, path, *, method="GET", pause=0.0, stop_after=None):
        """Return everything one connection received, reading slowly or leaving early when asked."""
        received = bytearray()
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as client:
            client.sendall(f"{method} /proxy/backend-tool{path} HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
                           "Connection: close\r\n\r\n".encode())
            while chunk := client.recv(256 * 1024):
                received += chunk
                if stop_after and len(received) >= stop_after:
                    break
                time.sleep(pause)
        head, _, body = bytes(received).partition(b"\r\n\r\n")
        return head, body

    def test_slow_reader_receives_a_complete_recording(self):
        # The limit applies to each block. Applied to the whole body, it would end this transfer.
        with mock.patch.object(directory_server, "CLIENT_WRITE_TIMEOUT_SECONDS", 0.5):
            started = time.monotonic()
            head, body = self.read_proxied("/recording", pause=0.05)
        self.assertGreater(time.monotonic() - started, 1)
        self.assertIn(b"200 OK", head)
        self.assertTrue(body == RECORDING, f"{len(body)} of {len(RECORDING)} bytes, or altered content")

    def test_departed_client_is_not_reported_as_an_unreachable_application(self):
        with contextlib.redirect_stderr(io.StringIO()) as log:
            self.read_proxied("/recording", stop_after=300_000)
            time.sleep(0.5)
        self.assertEqual(log.getvalue(), "")

    def test_interrupted_application_response_is_recorded_and_not_followed_by_another(self):
        with contextlib.redirect_stderr(io.StringIO()) as log:
            head, body = self.read_proxied("/interrupted")
        self.assertIn(f"Content-Length: {len(RECORDING)}".encode(), head)
        self.assertTrue(body == RECORDING[:2_000_000], f"{len(body)} bytes, or altered content")
        record = json.loads(log.getvalue())
        self.assertEqual((record["route"], record["operation"], record["error"]),
                         ("/proxy/backend-tool/interrupted", "relay response", "IncompleteRead"))

    def test_head_reports_the_length_of_the_proxied_resource(self):
        head, body = self.read_proxied("/recording", method="HEAD")
        self.assertIn(f"Content-Length: {len(RECORDING)}".encode(), head)
        self.assertEqual(body, b"")

    def test_reverse_proxy_reports_slow_upstream_as_timeout(self):
        original = directory_server.UPSTREAM_TIMEOUT_SECONDS
        directory_server.UPSTREAM_TIMEOUT_SECONDS = 0.5
        try:
            status, body, _ = http_request(f"{self.base}/proxy/backend-tool/slow")
        finally:
            directory_server.UPSTREAM_TIMEOUT_SECONDS = original
        self.assertEqual(status, 504)
        self.assertIn(b"did not respond within", body)

        self.upstream.shutdown()
        self.upstream.server_close()
        with contextlib.redirect_stderr(io.StringIO()) as log:
            status, body, _ = http_request(f"{self.base}/proxy/backend-tool/hello?token=private")
        self.assertEqual(status, 502)
        self.assertIn(b"unreachable", body)
        record = json.loads(log.getvalue().splitlines()[0])
        self.assertEqual((record["route"], record["error"]), ("/proxy/backend-tool/hello", "ConnectionRefusedError"))


if __name__ == "__main__":
    unittest.main()
