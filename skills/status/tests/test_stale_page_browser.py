"""In the browser: a page never runs code from an earlier deployment, and an approval it cannot deliver is refused.

The 2026-12-13 failure: the service worker answered from its cache first, so a device that had last opened the
review page on 2026-12-08 ran that day's scripts. Their Approve posted the response alone, the service recorded
it, and six approvals closed with their agents never told.
"""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import test_response_browser as fixtures

try:
    from playwright.sync_api import Error as PlaywrightError
except ImportError:
    PlaywrightError = Exception

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from delivery_store import Deliveries, publish
from ribbon_field_asks import AskReader
import review_pages
import status_server

DELIVERY = {"title": "Merge the queue patch", "summary": "Fixes a race in thread sync.", "work_type": "staff_work",
            "domain": "infra", "recommended_default": "Merge and restart.", "reversibility": "reversible",
            "decision": {"question": "Merge it?", "options": ["Hold for review"]}}
# The worker as it was served until 2026-12-13: it answers from its cache and refreshes the cache afterwards.
CACHE_FIRST_WORKER = '''"use strict";
importScripts("./notification-worker.js");
const scope = self.registration.scope;
const cacheName = "status-review-v2-" + new URL(scope).pathname;
const shell = ["", "tokens.css","style.css","review.css","controls.js","reading.js","asks.js","review.js","selection_messages.js",
  "notifications.js","status-notifications.js","icon-180.png","icon-512.png"];
const addresses = shell.map(name => new URL(name, scope).href);
self.addEventListener("install", event => {
  event.waitUntil(caches.open(cacheName).then(cache => cache.addAll(addresses)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));
self.addEventListener("fetch", event => {
  if (event.request.method !== "GET" || !addresses.includes(event.request.url)) return;
  const cache = caches.open(cacheName);
  const update = fetch(event.request).then(async response => {
    if (response.ok) await (await cache).put(event.request,response.clone());
    return response;
  });
  event.waitUntil(update.catch(() => {}));
  event.respondWith(cache.then(async store => (await store.match(event.request)) || update));
});
'''
SOURCE = Path(__file__).resolve().parents[1] / "assets"
CONTROLLED = "navigator.serviceWorker.ready.then(() => Boolean(navigator.serviceWorker.controller))"   # worker active, page claimed


@unittest.skipUnless(fixtures.sync_playwright, "Playwright is required for browser verification")
class StalePageBrowserTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root, self.assets = Path(temporary.name) / "inbox", Path(temporary.name) / "assets"
        shutil.copytree(SOURCE, self.assets)
        for module in (status_server, review_pages):          # the service under test serves the copy, which a test then redeploys
            self.addCleanup(setattr, module, "ASSETS", module.ASSETS)
            module.ASSETS = self.assets
        self.deploy("first")
        self.messages = []
        self.delivery = publish(DELIVERY, workspace="/project", thread_id="thread-review", agent="review-agent", root=self.root)
        self.server = status_server.make_server(
            self.root, 0, ask_reader=AskReader(lambda: {"available": True, "reason": None, "asks": []}),
            message_sender=lambda session, text: self.messages.append((session, text)) or {"queued": True})
        worker = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        driver = fixtures.sync_playwright().start()
        self.addCleanup(driver.stop)
        browser = driver.chromium.launch()
        self.addCleanup(browser.close)
        self.context = browser.new_context(viewport={"width": 1280, "height": 900})
        self.origin = f"http://127.0.0.1:{self.server.server_port}"

    def deploy(self, name, *, worker=None, edit=None):
        """Change the served page code as a deployment does. `name` is what the review page's script then reports."""
        script = (SOURCE / "review.js").read_text(encoding="utf-8")
        (self.assets / "review.js").write_text(script + f'\nwindow.StatusDeployment = "{name}";\n', encoding="utf-8")
        if worker is not None:
            (self.assets / "service-worker.js").write_text(worker, encoding="utf-8")
        if edit:
            path = self.assets / edit[0]
            text = path.read_text(encoding="utf-8")
            self.assertIn(edit[1], text)
            path.write_text(text.replace(edit[1], edit[2]), encoding="utf-8")

    def visit(self, path="/"):
        page = self.context.new_page()
        page.goto(self.origin + path)
        deadline = time.monotonic() + 15
        while not page.evaluate(CONTROLLED):
            self.assertLess(time.monotonic(), deadline, "The service worker did not take control of the page.")
            page.wait_for_timeout(50)
        page.wait_for_load_state("networkidle")
        return page

    def deployment(self, page):
        return page.evaluate("window.StatusDeployment")

    def await_deployment(self, page, name, seconds=15):
        """Wait until the page runs the named deployment, through any reload on the way."""
        deadline = time.monotonic() + seconds
        seen = None
        while time.monotonic() < deadline:
            try:
                seen = self.deployment(page)
            except PlaywrightError:                  # the page is between two documents
                seen = None
            if seen == name:
                return
            page.wait_for_timeout(100)
        self.fail(f"The page still runs the {seen!r} deployment, not {name!r}.")

    def response(self):
        return next(entry for entry in Deliveries(self.root).list()["deliveries"] if entry["id"] == self.delivery)["response"]

    def strand(self):
        """An approval recorded with no receipt, as the six of 2026-12-13 were."""
        at = "2026-12-13T08:34:11+00:00"
        state = {"read_at": at, "read_version": self.delivery, "discussed_at": None,
                 "response": {"type": "accepted", "choice": "recommended_default", "note": None, "at": at, "version": self.delivery},
                 "history": [{"action": "accept", "choice": "recommended_default", "note": None, "at": at, "version": self.delivery}]}
        (self.root / "delivery-state").mkdir(exist_ok=True)
        (self.root / "delivery-state" / (self.delivery + ".json")).write_text(json.dumps(state), encoding="utf-8")

    def test_the_first_visit_after_a_deployment_runs_the_deployed_code(self):
        self.assertEqual(self.deployment(self.visit()), "first")
        self.deploy("second")
        page = self.context.new_page()
        page.goto(self.origin + "/")
        self.assertEqual(self.deployment(page), "second")
        # Its Approve is the deployed one: sent, then recorded with the receipt.
        page.locator("#triage-card-host").get_by_role("button", name="Approve", exact=True).click()
        fixtures.expect(page.locator("#review-notice")).to_contain_text("sent to review-agent")
        self.assertTrue(self.response()["notified_at"])
        self.assertEqual(len(self.messages), 1)

    def test_a_device_holding_the_cache_first_worker_is_brought_to_the_deployed_code(self):
        self.deploy("first", worker=CACHE_FIRST_WORKER)
        self.visit().close()
        self.deploy("second", worker=(SOURCE / "service-worker.js").read_text(encoding="utf-8"))
        page = self.context.new_page()
        page.goto(self.origin + "/")                           # the earlier worker answers this visit from its cache
        self.await_deployment(page, "second")                  # the new worker reloads the page
        names = page.evaluate("caches.keys()")
        self.assertEqual([name for name in names if name.startswith("status-review-")], ["status-review-v3-/"])
        # Every later deployment is met on the first visit.
        self.deploy("third")
        page.reload()
        self.assertEqual(self.deployment(page), "third")

    def test_the_cached_shell_is_read_only_when_the_service_cannot_be_reached(self):
        self.visit().close()
        self.deploy("second")

        def disconnect(request):
            request.close_connection = True

        # Chromium can keep a service worker online while its browser context emulates being offline.
        with patch.object(self.server.RequestHandlerClass, "do_GET", disconnect):
            page = self.context.new_page()
            page.goto(self.origin + "/")
            self.assertEqual(self.deployment(page), "first")   # the last shell this device loaded
            fixtures.expect(page.locator("#review-error")).to_contain_text("Could not reach the Status service")
        page.reload()
        self.assertEqual(self.deployment(page), "second")

    def test_a_page_left_open_across_a_deployment_loads_the_deployed_code_when_nothing_is_in_progress(self):
        page = self.visit()
        note = page.locator("#triage-card-host .response-note")
        note.fill("Merge after the nightly run.")
        self.deploy("second")
        page.evaluate('document.dispatchEvent(new Event("visibilitychange"))')       # the page refreshes its list
        page.wait_for_timeout(1000)
        self.assertEqual(self.deployment(page), "first")       # his note is not thrown away for a reload
        fixtures.expect(note).to_have_value("Merge after the nightly run.")
        note.fill("")
        page.locator("h1").first.click()
        page.evaluate('document.dispatchEvent(new Event("visibilitychange"))')
        self.await_deployment(page, "second")

    def test_an_approval_from_a_page_that_sends_no_message_is_refused_and_the_card_stays_open(self):
        # A page as it was before 2026-12-10: Approve posts the response alone.
        self.deploy("first", edit=("controls.js", "{...fields, message}), told: true}", "fields), told: true}"))
        page = self.visit()
        card = page.locator("#triage-card-host")
        card.locator(".response-note").fill("Merge after the nightly run.")
        card.get_by_role("button", name="Approve", exact=True).click()
        alert = page.locator("#review-error")
        fixtures.expect(alert).to_contain_text("out of date")
        fixtures.expect(alert).to_contain_text("nothing was recorded")
        fixtures.expect(card).to_contain_text("Merge the queue patch")
        fixtures.expect(card.locator(".response-note")).to_have_value("Merge after the nightly run.")
        self.assertIsNone(self.response())
        self.assertEqual(self.messages, [])
        log = (self.root / "viewer" / "response-delivery-failures.jsonl").read_text(encoding="utf-8")
        self.assertEqual(json.loads(log.splitlines()[0])["cause"], "outdated_page")
        self.assertNotIn("nightly run", log)

    def test_an_unsent_approval_is_marked_in_the_list_and_sent_from_its_row(self):
        self.strand()
        page = self.visit("/?mode=all&view=done")
        row = page.locator(f'[data-key="delivery-{self.delivery}"]')
        fixtures.expect(row.locator(".flag-attention")).to_have_text("Approved · not sent")
        row.hover()
        row.get_by_role("button", name="Send to agent", exact=True).click()
        fixtures.expect(page.locator("#review-notice")).to_contain_text("Sent to review-agent")
        fixtures.expect(row.locator(".outcome-accepted")).to_have_text("Approved")
        fixtures.expect(row.get_by_role("button", name="Send to agent", exact=True)).to_have_count(0)
        self.assertTrue(self.response()["notified_at"])
        self.assertEqual([session for session, _ in self.messages], ["thread-review"])
        self.assertIn('Approved on the Status review page: your delivery "Merge the queue patch".', self.messages[0][1])
        self.assertIn("Approved: Merge and restart.", self.messages[0][1])


if __name__ == "__main__":
    unittest.main()
