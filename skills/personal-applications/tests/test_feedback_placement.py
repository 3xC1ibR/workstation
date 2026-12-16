"""Browser placement tests for the shared Feedback control and the feedback form.

A temporary directory server hosts fixture pages and injects the SDK as it does in production.
Each page is measured with Playwright in Chromium at two phone viewport heights and on
desktop. Install the browser with `uv run playwright install chromium`.
WebKit is not listed because the Playwright WebKit build crashes on page creation on macOS 26.
"""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib.parse import parse_qs, urlencode, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from application_feedback import FeedbackStore
from directory_server import make_server
from directory_store import DirectoryStore

try:
    from playwright.sync_api import Error as PlaywrightError, sync_playwright
except ImportError:  # The service environment is synced without the development group.
    sync_playwright = None

PHONE = (393, 749)
DESKTOP = (1280, 800)
CORNER = 12  # --feedback-gutter
NAVIGATION_HEIGHT = 64

PAGE = """<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title><style>body {{ margin: 0; font: 16px system-ui; }} main {{ padding: 16px; }}
{style}</style>{head}</head><body><main>{body}</main>{tail}</body></html>"""
PARAGRAPHS = "<p>Readable content that scrolls normally beneath the corner control.</p>" * 60

FIXTURES = {
    # A normal scrolling page has no bottom controls: the control sits in the corner.
    "plain.html": PAGE.format(title="Plain", style="", head="", body=PARAGRAPHS, tail=""),
    # A navigation bar that is fixed only on phones.
    "phone-navigation.html": PAGE.format(
        title="Phone navigation", head="", body=PARAGRAPHS, tail="",
        style=f"nav {{ height: {NAVIGATION_HEIGHT}px; background: #ddd; }}"
              f"@media (max-width: 640px) {{ nav {{ position: fixed; left: 0; right: 0; bottom: 0; }} }}",
    ).replace("<main>", "<nav>Navigation</nav><main>"),
    # A bottom bar inserted after the page loads.
    "late-navigation.html": PAGE.format(
        title="Late navigation", style="", head="", body=PARAGRAPHS,
        tail=f"""<script>setTimeout(() => {{ const bar = document.createElement("footer");
        bar.style.cssText = "position:fixed;left:0;right:0;bottom:0;height:{NAVIGATION_HEIGHT}px;background:#ddd";
        document.body.append(bar); }}, 300);</script>"""),
    # A bottom-sticky composer in a full-height application shell.
    "sticky-composer.html": PAGE.format(
        title="Sticky composer", head="", body=PARAGRAPHS + "<form class=composer><input aria-label=Message></form>",
        tail="", style=f".composer {{ position: sticky; bottom: 0; height: {NAVIGATION_HEIGHT}px; background: #ddd; }}"),
    # A top-sticky header that happens to sit under the corner before scrolling is not a bottom bar.
    "sticky-header.html": PAGE.format(
        title="Sticky header", head="", tail="",
        style=".spacer { height: calc(100vh - 40px); } h2 { position: sticky; top: 0; margin: 0; height: 60px; background: #ddd; }",
        body='<div class="spacer"></div><h2>Section</h2>' + PARAGRAPHS),
    # A full-screen scrim is an overlay, not a bar.
    "scrim.html": PAGE.format(
        title="Scrim", head="", body=PARAGRAPHS, tail='<div class="scrim"></div>',
        style=".scrim { position: fixed; inset: 0; background: rgb(0 0 0 / 0.2); }"),
    # An explicit data-clearance remains a minimum offset.
    "explicit-clearance.html": PAGE.format(
        title="Explicit clearance", style="", body=PARAGRAPHS, tail="",
        head='<script src="/sdk/feedback.js" data-application="placement-fixtures" data-clearance="40px" defer></script>'),
    "visual-viewport.html": PAGE.format(
        title="Short visual viewport", style="", body=PARAGRAPHS, tail="",
        head="""<script>
          const visibleViewport = new EventTarget();
          visibleViewport.scale = 1;
          visibleViewport.offsetTop = 0;
          Object.defineProperty(visibleViewport, "height", {get: () => innerHeight - 44});
          Object.defineProperty(window, "visualViewport", {value: visibleViewport});
        </script>"""),
}

MEASURE = """() => {
  const link = document.querySelector("personal-app-feedback")?.shadowRoot?.querySelector(".feedback-launcher");
  const result = {width: innerWidth, height: innerHeight};
  if (link) {
    const box = link.getBoundingClientRect();
    Object.assign(result, {bottom_gap: Math.round(innerHeight - box.bottom), right_gap: Math.round(innerWidth - box.right),
      control_height: Math.round(box.height)});
  }
  const dock = document.querySelector(".dock");
  if (dock && getComputedStyle(dock).position === "fixed") {
    result.dock_offset = Math.round(innerHeight - dock.getBoundingClientRect().top);
  }
  const fields = [...document.querySelectorAll("textarea, select")];
  if (fields.length) result.field_font_sizes = fields.map(field => parseFloat(getComputedStyle(field).fontSize));
  return result;
}"""
ENGINES = ("chromium",)
VIEWPORTS = {"phone": PHONE, "tall-phone": (393, 793), "desktop": DESKTOP}


@unittest.skipUnless(sync_playwright, "Playwright is required: run the suite with `uv run` (development group)")
class FeedbackPlacementTests(unittest.TestCase):
    results: dict

    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        root = Path(cls.temporary.name)
        site = root / "source"
        site.mkdir()
        for name, document in FIXTURES.items():
            (site / name).write_text(document, encoding="utf-8")
        (site / "index.html").write_text(FIXTURES["plain.html"], encoding="utf-8")
        state = root / "state"
        DirectoryStore(state, tailscale_reader=lambda: {}).publish_static(
            "placement-fixtures", site, title="Placement Fixtures", pin=True)
        server = make_server(DirectoryStore(state, tailscale_reader=lambda: {}), port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        paths = {name: f"/applications/placement-fixtures/{name}" for name in FIXTURES}
        paths.update({"launcher": "/", "feedback-form": "/feedback?application=placement-fixtures"})
        cls.results = {}
        try:
            with sync_playwright() as playwright:
                for engine in ENGINES:
                    try:
                        browser = getattr(playwright, engine).launch()
                    except PlaywrightError as error:
                        raise unittest.SkipTest(f"{engine} is not installed: {error}") from error
                    for label, (width, height) in VIEWPORTS.items():
                        phone = label != "desktop"
                        context = browser.new_context(viewport={"width": width, "height": height}, is_mobile=phone,
                                                      has_touch=phone, device_scale_factor=3 if phone else 1)
                        for name, path in paths.items():
                            page = context.new_page()
                            page.goto(base + path, wait_until="load")
                            # Allow the SDK stylesheet, late-inserted bars and the measurement frame to settle.
                            page.wait_for_timeout(800)
                            cls.results[(engine, name, label)] = page.evaluate(MEASURE)
                            page.close()
                        context.close()
                    browser.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def placements(self, name, viewport):
        """Bottom gap of the control for each engine, after checking the viewport, corner and target size."""
        gaps = set()
        for engine in ENGINES:
            result = self.results[(engine, name, viewport)]
            context = f"{name} at {viewport} in {engine}: {result}"
            self.assertEqual((result["width"], result["height"]), VIEWPORTS[viewport], context)
            self.assertIn("bottom_gap", result, context)
            self.assertEqual(result["right_gap"], CORNER, context)
            self.assertGreaterEqual(result["control_height"], 44, context)
            gaps.add(result["bottom_gap"])
        return gaps

    def placement(self, name, viewport):
        gaps = self.placements(name, viewport)
        self.assertEqual(len(gaps), 1, f"Engines disagree for {name} at {viewport}: {gaps}")
        return gaps.pop()

    def test_plain_page_control_sits_in_corner_on_phone_and_desktop(self):
        for viewport in VIEWPORTS:
            self.assertEqual(self.placement("plain.html", viewport), CORNER)

    def test_control_tracks_a_shorter_visual_viewport(self):
        for viewport in ("phone", "tall-phone"):
            self.assertEqual(self.placement("visual-viewport.html", viewport), 44 + CORNER)

    def test_control_clears_phone_only_navigation_exactly(self):
        self.assertEqual(self.placement("phone-navigation.html", "phone"), NAVIGATION_HEIGHT + CORNER)
        self.assertEqual(self.placement("phone-navigation.html", "desktop"), CORNER)

    def test_control_rises_above_navigation_added_after_load(self):
        self.assertEqual(self.placement("late-navigation.html", "phone"), NAVIGATION_HEIGHT + CORNER)

    def test_control_clears_bottom_sticky_composer(self):
        self.assertEqual(self.placement("sticky-composer.html", "phone"), NAVIGATION_HEIGHT + CORNER)

    def test_top_sticky_header_and_full_screen_scrim_do_not_lift_control(self):
        self.assertEqual(self.placement("sticky-header.html", "phone"), CORNER)
        self.assertEqual(self.placement("scrim.html", "phone"), CORNER)

    def test_explicit_clearance_is_a_minimum(self):
        self.assertEqual(self.placement("explicit-clearance.html", "phone"), 40)
        self.assertEqual(self.placement("explicit-clearance.html", "desktop"), 40)

    def test_launcher_control_clears_phone_dock_and_sits_in_desktop_corner(self):
        for engine in ENGINES:
            phone = self.results[(engine, "launcher", "phone")]
            self.assertIn("dock_offset", phone, engine)
            self.assertEqual(phone["bottom_gap"], phone["dock_offset"] + CORNER, engine)
            self.assertNotIn("dock_offset", self.results[(engine, "launcher", "desktop")], engine)
        self.placements("launcher", "phone")
        self.assertEqual(self.placement("launcher", "desktop"), CORNER)

    def test_feedback_form_fields_do_not_trigger_ios_zoom(self):
        for engine in ENGINES:
            for viewport in VIEWPORTS:
                sizes = self.results[(engine, "feedback-form", viewport)]["field_font_sizes"]
                self.assertEqual(len(sizes), 2, engine)
                self.assertTrue(all(size >= 16 for size in sizes), (engine, viewport, sizes))


@unittest.skipUnless(sync_playwright, "Playwright is required")
class FeedbackNavigationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        root = Path(temporary.name)
        store = DirectoryStore(root, tailscale_reader=lambda: {})
        cls.reports = FeedbackStore(root)
        server = make_server(store, port=0, feedback_dispatcher_factory=None)
        cls.addClassCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join)
        cls.addClassCleanup(server.shutdown)
        cls.hub = f"http://127.0.0.1:{server.server_port}"
        application = make_server(DirectoryStore(root / "application", tailscale_reader=lambda: {}),
                                  port=0, feedback_dispatcher_factory=None)
        cls.addClassCleanup(application.server_close)
        worker = threading.Thread(target=application.serve_forever, daemon=True)
        worker.start()
        cls.addClassCleanup(worker.join)
        cls.addClassCleanup(application.shutdown)
        cls.origin = f"http://127.0.0.1:{application.server_port}"
        site = root / "source"
        site.mkdir()
        for name, control in [("launcher", ""), ("menu", 'data-control="none"')]:
            document = PAGE.format(
                title="Play queue", style="header {position:fixed;top:0}",
                head=f'<script src="{cls.hub}/sdk/feedback.js" data-application="kitchen-music" {control} defer></script>',
                body=f'<header><a href="{cls.hub}/feedback?application=kitchen-music" '
                     f'target="_blank" rel="noopener"><span>Feedback</span></a></header>' + PARAGRAPHS,
                tail="")
            (site / f"{name}.html").write_text(document)
        (site / "index.html").write_text(document)
        DirectoryStore(root / "application", tailscale_reader=lambda: {}).publish_static("music", site, title="Music")
        driver = sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        try:
            cls.browser = driver.chromium.launch()
        except PlaywrightError as error:
            raise unittest.SkipTest(str(error)) from error
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page(viewport={"width": 820, "height": 1094}, is_mobile=True, has_touch=True)
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(4000)

    def open_application(self, custom=False):
        name = "menu" if custom else "launcher"
        source = f"{self.origin}/applications/music/{name}.html?selection=1#current"
        self.page.goto(source)
        self.page.evaluate("scrollTo(0, 430)")
        return source

    def test_launcher_and_custom_header_keep_the_page_and_submit_context(self):
        for custom in (False, True):
            with self.subTest(custom=custom):
                page = self.page
                source = self.open_application(custom)
                trigger = page.locator("header a" if custom else ".feedback-launcher")
                self.assertEqual(page.locator(".feedback-launcher").count(), 0 if custom else 1)
                address = source.split("?")[0]
                query = parse_qs(urlsplit(trigger.get_attribute("href")).query)
                self.assertEqual(query, {"application": ["kitchen-music"], "title": ["Play queue"],
                                         "page": [address], "viewport": ["820×1094"]})
                trigger.tap()
                dialog = page.locator("personal-app-feedback dialog[open]")
                dialog.wait_for()
                self.assertEqual(page.url, source)
                self.assertEqual(len(page.context.pages), 1)
                sizes = dialog.locator("textarea, select").evaluate_all(
                    "fields => fields.map(field => parseFloat(getComputedStyle(field).fontSize))")
                self.assertEqual(len(sizes), 2)
                self.assertGreaterEqual(min(sizes), 16)
                dialog.locator("textarea").fill("The queue disappeared.")
                with page.expect_request(self.hub + "/api/feedback") as submission:
                    dialog.locator("#feedback-submit").tap()
                dialog.get_by_role("button", name="Done").tap()
                self.assertEqual(submission.value.method, "POST")
                report = self.reports.show(submission.value.post_data_json["id"])
                self.assertEqual(report["application_id"], "kitchen-music")
                self.assertEqual(report["context"]["page_url"], address)
                self.assertEqual(report["context"]["page_title"], "Play queue")
                dialog.wait_for(state="detached")
                self.assertEqual(page.url, source)
                self.assertEqual(page.evaluate("scrollY"), 430)
                self.assertTrue(trigger.evaluate("element => element.matches(':focus')"))

    def test_modified_click_preserves_native_navigation_with_current_context(self):
        page = self.page
        self.open_application(custom=True)
        page.evaluate("""() => {
            document.title = "Current track";
            history.pushState({}, "", "/track?private=1#section");
        }""")
        link = page.locator("header a")
        for modifiers in ({"metaKey": True}, {"shiftKey": True}, {"ctrlKey": True}, {"altKey": True}, {"button": 1}):
            prevented = link.evaluate("""(link, modifiers) => {
                let intercepted;
                document.addEventListener("click", event => {
                    intercepted = event.defaultPrevented;
                    event.preventDefault();
                }, {once: true});
                link.dispatchEvent(new MouseEvent("click", {bubbles: true, cancelable: true, ...modifiers}));
                return intercepted;
            }""", modifiers)
            self.assertIs(prevented, False)
            self.assertEqual(page.locator("dialog[open]").count(), 0)
            query = parse_qs(urlsplit(link.get_attribute("href")).query)
            self.assertEqual(query["title"], ["Current track"])
            self.assertEqual(query["page"], [self.origin + "/track"])

    def test_shortcut_focus_escape_backdrop_and_fallback(self):
        page = self.page
        source = self.open_application(custom=True)
        page.locator("header a").focus()
        page.keyboard.press("Control+Shift+Period")
        dialog = page.locator("dialog[open]")
        dialog.wait_for()
        page.keyboard.press("Shift+Tab")
        self.assertTrue(dialog.locator("#feedback-submit").evaluate("button => button.matches(':focus')"))
        page.keyboard.press("Tab")
        self.assertTrue(dialog.locator(".feedback-back").evaluate("button => button.matches(':focus')"))
        page.keyboard.press("Escape")
        dialog.wait_for(state="detached")
        page.evaluate("PersonalAppFeedback.open({title:'Queue'})")
        dialog.wait_for()
        self.assertEqual(dialog.locator("#feedback-application").inner_text(), "Queue")
        page.mouse.click(2, 2)
        dialog.wait_for(state="detached")
        self.assertEqual(page.url, source)
        page.evaluate("() => { HTMLDialogElement.prototype.showModal = () => {throw new Error('Unavailable')}; }")
        page.locator("header span").click()
        page.wait_for_url(self.hub + "/feedback?**")
        self.assertEqual(page.locator(".feedback-back").get_attribute("href"), source.split("?")[0])

    def test_retry_only_submitted_draft_with_original_identifier(self):
        page = self.page
        self.open_application()
        attempts = []
        def respond(route):
            attempts.append(route.request.post_data_json)
            if len(attempts) == 1:
                route.abort()
            elif len(attempts) == 2:
                route.fulfill(status=503, json={"error": "Unavailable"})
            else:
                route.continue_()
        page.route("**/api/feedback", respond)
        page.locator(".feedback-launcher").click()
        page.locator("textarea").fill("Keep the queue visible.")
        page.evaluate("dispatchEvent(new Event('online'))")
        page.locator(".feedback-back").click()
        page.locator("dialog").wait_for(state="detached")
        self.assertEqual(attempts, [])
        page.locator(".feedback-launcher").click()
        self.assertEqual(page.locator("textarea").input_value(), "Keep the queue visible.")
        page.locator("#feedback-submit").click()
        page.locator("#feedback-status").wait_for()
        draft = "JSON.parse(localStorage.getItem('personal-app-feedback:kitchen-music'))"
        self.assertEqual(page.evaluate(draft)["pending"], attempts[0])
        page.evaluate("dispatchEvent(new Event('online'))")
        page.locator("#feedback-status").wait_for()
        page.keyboard.press("Escape")
        page.locator("dialog").wait_for(state="detached")
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_function(draft + " === null")
        self.assertEqual(attempts, [attempts[0]] * 3)
        self.assertEqual(self.reports.show(attempts[0]["id"])["details"], "Keep the queue visible.")

    def test_standalone_return_precedence_and_confirmation(self):
        page = self.page
        source = "http://127.0.0.1:8091/music/play?selection=2#track"
        referrer = self.hub + "/applications/music/"
        fallback = "/open/kitchen-music"
        for address, previous, expected in [
            (source, referrer, source), ("", "", fallback), ("javascript:alert(1)", "", fallback),
            ("https://evil.example/", "", fallback), (self.hub + "/feedback", referrer, referrer),
            ("https://evil.example/", "https://evil.example/music", fallback),
            ("http://localhost:8000/player", "", "http://localhost:8000/player"),
        ]:
            with self.subTest(address=address, previous=previous):
                query = urlencode({"application": "kitchen-music", "page": address})
                page.goto(self.hub + "/feedback?" + query, referer=previous or None)
                for selector in (".feedback-back", "#feedback-success a"):
                    link = page.locator(selector)
                    self.assertEqual(link.get_attribute("href"), expected)
                    self.assertIn("Back to Kitchen Music", link.text_content())
                page.fill("textarea", "Please save this feedback.")
                page.click("#feedback-submit")
                page.locator("#feedback-success a").wait_for()
        for application in ("launcher", "app-hub", "personal-applications"):
            page.goto(self.hub + "/feedback?application=" + application)
            self.assertEqual(page.locator(".feedback-back").get_attribute("href"), "/")


if __name__ == "__main__":
    unittest.main()
