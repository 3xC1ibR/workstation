"""Verify the browser preference, reader detection and application boundary."""
from email.message import Message
from ipaddress import ip_address
import threading
from urllib.request import Request, urlopen

import pytest

from directory_server import make_server
from directory_store import DirectoryStore
from display_profile import DisplayProfile, attach_display


def request_headers(*addresses, choice="auto"):
    headers = Message()
    for address in addresses:
        headers["X-Forwarded-For"] = address
    headers["Cookie"] = "unrelated=1; app_display=" + choice
    return headers


def test_reader_and_preference():
    calls = []
    def lookup():
        calls.append(1)
        return {ip_address("100.80.0.1"), ip_address("fd00::12")}
    profile = DisplayProfile(lookup)
    reader = "100.80.0.1"
    assert profile.select(request_headers(reader)) == (True, True)
    assert profile.select(request_headers("fd00::12", choice="standard")) == (False, True)
    assert profile.select(request_headers("100.80.0.2", choice="eink")) == (True, False)
    for addresses in [(), ("100.80.0.2",), (reader, reader), (reader + ",127.0.0.1",), ("invalid",)]:
        assert profile.select(request_headers(*addresses)) == (False, False)
    assert len(calls) == 1


def test_unavailable_peer_list():
    def unavailable():
        raise OSError("not running")
    profile = DisplayProfile(unavailable)
    assert profile.select(request_headers("100.80.0.1")) == (False, False)
    assert profile.select(request_headers("100.80.0.1", choice="eink")) == (True, False)


def test_injection_is_idempotent_and_excludes_artifacts():
    document = b"<html><head><title>Page</title></head></html>"
    for name, entry in [("crt-display", {}), ("ramble-ipad-display", {}),
                        ("day", {"expires_on": "2027-01-01"}), ("gallery", {"source_path": "/opt/projects/out/example"})]:
        assert attach_display(document, name, entry) == document
    result = attach_display(document, "personal-feed", {})
    assert result == attach_display(result, "personal-feed", {})
    assert result.index(b"/sdk/display.css") < result.index(b"</head>")


@pytest.fixture()
def directory(tmp_path, monkeypatch):
    monkeypatch.setattr(DisplayProfile, "detected", lambda self, headers: headers.get("X-Forwarded-For") == "100.80.0.1")
    store = DirectoryStore(tmp_path / "state", tailscale_reader=lambda: {})
    site = tmp_path / "index.html"
    site.write_text("<html><head></head><body>Test</body></html>")
    store.publish_static("example", site, title="Example")
    with make_server(store, port=0) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            worker.join()


def test_stylesheet_does_not_leak_across_clients(directory):
    url = directory + "/sdk/display.css?application=personal-feed"
    with urlopen(Request(url, headers={"X-Forwarded-For": "100.80.0.1"})) as response:
        assert "no-store" in response.headers["Cache-Control"]
        assert "app_reader=1" in response.headers["Set-Cookie"]
        assert b".card-body" in response.read()
    with urlopen(url) as response:
        assert response.read() == b""
    with urlopen(directory + "/applications/example/") as response:
        assert b"display.css?application=example" in response.read()


def test_browser_display_setting(directory):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as automation:
        browser = automation.chromium.launch()
        page = browser.new_page(viewport={"width": 360, "height": 740}, service_workers="block")
        page.route("**/api/operations/**", lambda route: route.abort())
        page.goto(directory + "/operations")
        select = page.locator("#display-preference")
        assert select.input_value() == "auto"
        select.select_option("eink")
        expression = "getComputedStyle(document.documentElement).getPropertyValue('--display-profile').trim()"
        page.wait_for_function(expression + " === 'eink'")
        page.goto(directory + "/applications/example/")
        assert page.evaluate(expression) == "eink"
        assert page.locator("select").count() == 0
        page.set_extra_http_headers({"X-Forwarded-For": "100.80.0.1"})
        page.goto(directory + "/operations")
        assert select.input_value() == "eink"
        select.select_option("standard")
        page.wait_for_function(expression + " === ''")
        page.reload()
        assert select.input_value() == "standard"
        select.select_option("auto")
        page.wait_for_function(expression + " === 'eink'")
        browser.close()


def test_cached_launcher_and_excluded_pages(directory):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as automation:
        browser = automation.chromium.launch()
        page = browser.new_page(service_workers="block", extra_http_headers={"X-Forwarded-For": "100.80.0.1"})
        def cached_html(route):
            route.fulfill(content_type="text/html", body=(
                '<!doctype html><meta charset="utf-8"><title>Cached</title>'
                '<script src="/sdk/feedback.js" data-application="personal-applications" defer></script>'
            ))
        page.route(directory + "/", cached_html)
        page.route(directory + "/applications/short-lived/", cached_html)
        page.goto(directory + "/")
        page.wait_for_function("() => getComputedStyle(document.documentElement).getPropertyValue('--display-profile').trim() === 'eink'")
        assert page.locator('link[href*="display.css"]').count() == 1
        page.goto(directory + "/applications/short-lived/")
        assert page.locator('link[href*="display.css"]').count() == 0
        browser.close()
