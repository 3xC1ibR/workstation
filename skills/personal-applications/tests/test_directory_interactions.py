"""Browser checks for touch gestures and per-application installation."""

import threading

import pytest

from directory_server import make_server
from directory_store import DirectoryStore

playwright = pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def directory(tmp_path_factory):
    root = tmp_path_factory.mktemp("directory")
    store = DirectoryStore(root / "state", tailscale_reader=lambda: {})
    document = root / "index.html"
    document.write_text("<!doctype html><title>Example</title>", encoding="utf-8")
    store.publish_static("example", document, title="Example", pin=True)
    with make_server(store, port=0) as server, playwright.sync_playwright() as automation:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            browser = automation.chromium.launch()
            yield browser, f"http://127.0.0.1:{server.server_port}"
            browser.close()
        finally:
            server.shutdown()
            thread.join()


def test_touch_menu_and_installation(directory):
    browser, origin = directory
    with browser.new_context(viewport={"width": 390, "height": 700}, is_mobile=True, has_touch=True) as context:
        page = context.new_page()
        page.goto(origin + "/open/")
        tile = page.locator(".tile-link")
        bounds = tile.bounding_box()
        point = {"x": bounds["x"] + bounds["width"] / 2, "y": bounds["y"] + 24}
        session = context.new_cdp_session(page)
        menu = page.get_by_role("menu")
        session.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [point]})
        menu.wait_for(state="visible", timeout=2500)
        session.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        # Android Chrome sends contextmenu to the newly visible backdrop after the hold timer.
        page.locator("#popover-scrim").dispatch_event("contextmenu", {"pointerType": "touch"})
        assert menu.is_visible()
        # A delayed compatibility click can land inside the menu instead of on the tile.
        install = page.get_by_role("menuitem", name="Add to Home Screen…")
        install.dispatch_event("click", {"detail": 1})
        assert menu.is_visible()
        install.tap()
        dialog = page.get_by_role("dialog", name="Example")
        with context.expect_page() as opened:
            dialog.get_by_role("link").tap()
        app = opened.value
        app.wait_for_url(origin + "/applications/example/")
        manifest = context.new_cdp_session(app).send("Page.getAppManifest")
        assert not manifest["errors"]
        assert manifest["parsed"]["scope"] == app.url
        assert app.main_frame.child_frames == []
        app.close()
        dialog.get_by_role("button", name="Close").tap()
        page.get_by_role("button", name="Actions for Example").tap()
        assert menu.is_visible()
        page.touchscreen.tap(5, 5)
        assert not menu.is_visible()
        tile.tap()
        page.wait_for_url(origin + "/open/example")


def test_cancelled_hold_and_desktop_menu(directory):
    browser, origin = directory
    with browser.new_context() as context:
        page = context.new_page()
        page.goto(origin + "/")
        tile = page.locator(".tile-link")
        pointer = {"pointerType": "touch", "isPrimary": True, "pointerId": 7}
        tile.dispatch_event("pointerdown", pointer)
        tile.dispatch_event("pointermove", {**pointer, "clientY": 60})
        page.wait_for_timeout(600)
        menu = page.get_by_role("menu")
        assert not menu.is_visible()
        tile.click(button="right")
        assert menu.is_visible()
        page.keyboard.press("Escape")
        assert not menu.is_visible()
