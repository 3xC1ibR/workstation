"""Real HTTPS browser coverage for self-IP forwarding and remote browser pairing."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
import os
import subprocess
from pathlib import Path
import ssl
import socket
from select import select
import sys
import tempfile
import unittest
from urllib.parse import urlsplit

import test_response_browser as fixtures
from test_local_forwarding import HOST, ORIGIN, SELF_IPS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_status import render
from delivery_store import publish
from register_status import register
from ribbon_field_asks import AskReader
from ribbon_field_queue_fixture import ConversationQueue
from status_server import make_server
from test_responses import document


@unittest.skipUnless(fixtures.sync_playwright, "Install Playwright and Chromium to run the browser regression")
class LocalForwardingBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.SharedHostBrowserTests.setUpClass.__func__(cls)

    serve = fixtures.SharedHostBrowserTests.serve

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.forwarded_for, self.forwarded, self.browser_reads, self.failures = (SELF_IPS[0],), [], [], []
        self.queue, self.resolutions = ConversationQueue("publisher"), []
        self.pairings, self.request_paths = [], []
        self.ask_reopen_capability, self.reopen_refusal = False, False
        self.reply_attempts, self.reply_errors = [], []
        self.ask = {"id": 7, "session_id": "asking-agent", "kind": "approval", "title": "Approve verification",
                    "options": [], "resolutions": ["approved", "declined", "dismissed"], "blocking": False,
                    "created_at": "2026-12-08T09:00:00+00:00", "cwd": "/ask-project", "thread_title": "Verification",
                    "thread_link": "agentcoord://thread/asking-agent"}
        self.server = self.serve(make_server(self.root, 0, public_url=ORIGIN + "/status", tailscale_ip_reader=lambda: SELF_IPS,
            ask_reader=AskReader(self.ask_listing),
            ask_resolver=lambda *args, **kwargs: self.record("resolution", args),
            ask_replier=lambda *args, **kwargs: self.record("reply", args),
            message_sender=lambda *args: self.record("message", args)))
        relay = ThreadingHTTPServer(("127.0.0.1", 0), self.relay_handler())
        encryption = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        encryption.load_cert_chain(self.certificate, self.key)
        relay.socket = encryption.wrap_socket(relay.socket, server_side=True)
        self.serve(relay)
        driver = fixtures.sync_playwright().start()
        self.addCleanup(driver.stop)
        engine = os.environ.get("STATUS_PAIRING_BROWSER", "chromium")
        launch_options = {"args": [f"--host-resolver-rules=MAP {HOST}:443 127.0.0.1:{relay.server_port}"]}
        if engine != "chromium":
            # Preserve real TLS and Set-Cookie behavior without changing system DNS. WebKit lacks Chromium's resolver flag.
            class Tunnel(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def do_CONNECT(self):
                    if self.path != HOST + ":443":
                        return self.send_error(403)
                    with socket.create_connection(("127.0.0.1", relay.server_port), timeout=5) as upstream:
                        self.send_response(200, "Connection established")
                        self.end_headers()
                        while True:
                            readable, _, _ = select([self.connection, upstream], [], [], 5)
                            if not readable:
                                return
                            for source in readable:
                                data = source.recv(65536)
                                if not data:
                                    return
                                (upstream if source is self.connection else self.connection).sendall(data)
            proxy = self.serve(ThreadingHTTPServer(("127.0.0.1", 0), Tunnel))
            launch_options = {"proxy": {"server": f"http://127.0.0.1:{proxy.server_port}"}}
        browser = getattr(driver, engine).launch(**launch_options)
        self.addCleanup(browser.close)
        # Network-error tests must intercept the page's request rather than a service worker's pass-through fetch.
        self.context = browser.new_context(ignore_https_errors=True, service_workers="block",
                                           viewport={"width": 1280, "height": 900})
        self.context.route("**/sdk/feedback.js", lambda route: route.abort())
        self.page = self.context.new_page()
        self.page.on("pageerror", lambda error: self.failures.append(str(error)))
        self.delivery = publish({"title": "Verification delivery", "summary": "The discrepancy was resolved."},
                                workspace="/project", thread_id="publisher", root=self.root)
        report = document()
        del report["response_fields"]
        report["decisions"] = [{"question": "Release verification?", "recommendation": "Release", "why": "Review complete."}]
        self.report = register(report, render(report), workspace="/project", thread_id="publisher", root=self.root)

    def record(self, action, arguments):
        self.forwarded.append((action, arguments))
        return {"queued": True}

    def ask_listing(self):
        if self.ask.get("status") == "resolved":
            return {"available": True, "reason": None, "asks": [], "history": [dict(self.ask)]}
        return {"available": True, "reason": None, "asks": [dict(self.ask)]}

    def relay_handler(self):
        test = self
        class Relay(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, status, body, cookie=None):
                content = json.dumps(body).encode() if body is not None else b""
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(content)))
                if cookie:
                    self.send_header("Set-Cookie", cookie)
                self.end_headers()
                self.wfile.write(content)

            def do_GET(self):
                address = urlsplit(self.path)
                test.request_paths.append(self.path)
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length else None
                if address.path.startswith("/status/"):
                    connection = http.client.HTTPConnection("127.0.0.1", test.server.server_port, timeout=5)
                    try:
                        connection.putrequest(self.command, self.path, skip_host=True)
                        for name in ("Content-Type", "Origin", "X-Status-Token", "Content-Length"):
                            if self.headers.get(name):
                                connection.putheader(name, self.headers[name])
                        connection.putheader("Host", HOST)
                        for value in test.forwarded_for:
                            connection.putheader("X-Forwarded-For", value)
                        connection.endheaders(body)
                        response = connection.getresponse()
                        content = response.read()
                        self.send_response(response.status)
                        for name, value in response.getheaders():
                            if name.lower() not in {"server", "date", "connection", "transfer-encoding"}:
                                self.send_header(name, value)
                        self.end_headers()
                        self.wfile.write(content)
                    finally:
                        connection.close()
                elif address.path == "/api/remote/pair" and self.command == "POST":
                    payload = json.loads(body)
                    test.pairings.append(payload)
                    if self.headers.get("Origin") != ORIGIN:
                        return self.answer(403, {"error": "Invalid pairing origin."})
                    if payload["token"] != "valid-pairing-token":
                        return self.answer(400, {"error": "Pairing link is invalid or expired. Create a new link on your Mac."})
                    return self.answer(200, {"paired": True},
                        "__Host-agent-coord-device=paired; Path=/; Secure; HttpOnly; SameSite=Strict")
                elif address.path.startswith("/api/browser/"):
                    test.browser_reads.append(self.path)
                    if "__Host-agent-coord-device=paired" not in self.headers.get("Cookie", ""):
                        return self.answer(401, {"error": "Pair this browser."})
                    if address.path.startswith("/api/browser/asks/"):
                        if self.headers.get("X-Agent-Coord-Token") != "csrf-token" or (self.command == "POST" and self.headers.get("Origin") != ORIGIN):
                            return self.answer(403, {"error": "Invalid browser authorization."})
                        if self.command == "GET" and address.path == "/api/browser/asks/7":
                            return self.answer(200, {"status": "open", **test.ask})
                        payload = json.loads(body)
                        if address.path == "/api/browser/asks/7/reply":
                            test.reply_attempts.append(payload)
                            if test.reply_errors:
                                return self.answer(409, test.reply_errors.pop(0))
                            return self.answer(200, {**test.ask, "status": "open", "reply_delivery": {
                                "thread_id": test.ask["owner_session_id"], "request_id": payload["requestId"]}})
                        test.resolutions.append(payload)
                        if test.ask_reopen_capability:
                            if address.path == "/api/browser/asks/7/reopen":
                                if test.reopen_refusal or payload != {} or test.ask.get("resolution") != "dismissed":
                                    return self.answer(400, {"error": "Only dismissed asks can be reopened."})
                                test.ask.update(status="open", resolution=None)
                                return self.answer(200, dict(test.ask))
                            if payload.get("resolution") == "dismissed":
                                test.ask.update(status="resolved", resolution="dismissed")
                        return self.answer(200, {**test.ask, "status": "resolved",
                                                 "answer_message_id": 1 if test.ask.get("owner_session_id") else None})
                    status, result = test.queue.respond(self.command, self.path, {key.lower(): value for key, value in self.headers.items()},
                                                       json.loads(body) if body else None)
                    if address.path == "/api/browser/config" and test.ask.get("role_id"):
                        result["askOwners"] = True
                    if address.path == "/api/browser/config" and test.ask_reopen_capability:
                        result["askReopen"] = True
                    self.answer(status, result)
                else:
                    self.answer(404, {"error": "Not found."})

            do_POST = do_GET

            def handle(self):
                try:
                    super().handle()
                except OSError:
                    pass
        return Relay

    def open_ask(self):
        self.page.goto(ORIGIN + "/status/?mode=all#ask-7")
        return self.page.locator('#asks [data-key="ask-7"]')

    def test_self_ipv4_and_ipv6_resolve_and_reply_without_pairing_or_browser_401(self):
        for address in SELF_IPS:
            with self.subTest(address=address):
                self.forwarded_for = (address,)
                self.page.goto("about:blank")
                row = self.open_ask()
                fixtures.expect(row.get_by_role("button", name="Approve", exact=True)).to_be_visible()
                self.assertTrue(self.page.evaluate("StatusAsks.ribbonField.local"))
                row.locator(".ask-note").fill("Clarify the result.")
                row.get_by_role("button", name="Reply without resolving").click()
                fixtures.expect(self.page.locator("#review-notice")).to_contain_text("Replied in the conversation")
                row.get_by_role("button", name="Approve", exact=True).click()
                fixtures.expect(self.page.locator("#review-notice")).to_contain_text("Approved")
        self.assertEqual([action for action, arguments in self.forwarded], ["reply", "resolution"] * 2)
        self.assertEqual(self.browser_reads, [])
        self.assertEqual(self.failures, [])

    def forwarding_known(self):
        for _ in range(100):
            if self.page.evaluate("StatusAsks.ribbonField.local"):
                return
            self.page.wait_for_timeout(50)
        self.fail("The page never learned that the Status service forwards to Ribbon Field.")

    def test_report_and_delivery_approval_and_reply_discover_forwarding_before_asks(self):
        # The report asks something, so it takes an approval and a reply; the delivery asks nothing and takes a reply.
        scenarios = (("reports", self.report, "Approve", "Approved"), ("reports", self.report, "Reply", "With the agent"),
                     ("deliveries", self.delivery, "Reply", "With the agent"))
        for kind, identifier, action, outcome in scenarios:
            with self.subTest(kind=kind, action=action):
                self.page.goto(f"{ORIGIN}/status/{kind}/{identifier}")
                if kind == "reports" and action == "Reply":
                    self.page.get_by_role("button", name="Reopen", exact=True).first.click()
                self.forwarding_known()                  # known at load, so a response that cannot arrive is never offered
                fixtures.expect(self.page.locator(".response-caption")).to_have_text(
                    "Approve and Reply go to the agent now. Not now and Close notify no one." if kind == "reports"
                    else "Reply goes to the agent now. Like, Dislike and Save notify no one.")
                if action == "Reply":
                    self.page.locator(".response-note").fill("Check the verification.")
                self.page.get_by_role("button", name=action, exact=True).click()
                status = self.page.locator(".response-outcome .response-status")
                fixtures.expect(status).to_contain_text(outcome)
                fixtures.expect(status).to_contain_text("Sent to the agent")      # said only once the message was delivered
                self.assertTrue(self.page.evaluate("StatusAsks.ribbonField.local"))
        self.assertEqual([action for action, arguments in self.forwarded], ["message"] * 3)
        self.assertTrue(all(arguments[0] == "publisher" for action, arguments in self.forwarded))
        self.assertIn("Approved: Release", self.forwarded[0][1][1])
        self.assertIn("Check the verification.", self.forwarded[1][1][1])
        self.assertEqual(self.browser_reads, [])
        self.assertEqual(self.failures, [])

    def test_selection_explain_and_question_discover_forwarding_before_asks(self):
        for question in (False, True):
            with self.subTest(question=question):
                self.page.goto(f"{ORIGIN}/status/deliveries/{self.delivery}")
                self.forwarding_known()                  # known at load, so a response that cannot arrive is never offered
                self.page.locator("article.sheet h1").evaluate("""element => {
                    const range = document.createRange(); range.selectNodeContents(element);
                    getSelection().removeAllRanges(); getSelection().addRange(range);
                }""")
                panel = self.page.locator(".selection-panel")
                if question:
                    panel.get_by_role("button", name="Question…", exact=True).click()
                    panel.locator("textarea").fill("What supports this result?")
                panel.get_by_role("button", name="Send" if question else "Explain", exact=True).click()
                fixtures.expect(panel).to_contain_text("Sent your question" if question else "Asked the agent to explain")
        self.assertEqual([action for action, arguments in self.forwarded], ["message"] * 2)
        self.assertIn("What supports this result?", self.forwarded[-1][1][1])
        self.assertEqual(self.browser_reads, [])
        self.assertEqual(self.failures, [])

    def test_unpaired_remote_and_spoofed_forwarding_are_refused(self):
        for forwarded in (("100.64.0.99",), (SELF_IPS[0] + ", 100.64.0.99",), (SELF_IPS[0], "100.64.0.99")):
            with self.subTest(forwarded=forwarded):
                self.forwarded_for = forwarded
                row = self.open_ask()
                fixtures.expect(row.locator(".ask-unavailable")).to_contain_text("create a pairing link")
                self.assertFalse(self.page.evaluate("StatusAsks.ribbonField.local"))
                self.assertEqual(self.page.evaluate("""async () => {
                    const config = await (await fetch('/status/api/config')).json();
                    return (await fetch('/status/api/ask-resolution', {method: 'POST',
                        headers: {'Content-Type':'application/json', 'X-Status-Token':config.token},
                        body: JSON.stringify({id:7, body:{resolution:'approved'}})})).status;
                }"""), 403)
        self.assertEqual(self.forwarded, [])
        self.assertEqual(self.failures, [])

    def test_paired_remote_device_keeps_ribbon_field_resolution_and_message_paths(self):
        self.forwarded_for = ("100.64.0.99",)
        self.context.add_cookies([{"name": "__Host-agent-coord-device", "value": "paired", "url": ORIGIN,
                                  "httpOnly": True, "secure": True, "sameSite": "Strict"}])
        row = self.open_ask()
        row.get_by_role("button", name="Approve", exact=True).click()
        fixtures.expect(self.page.locator("#review-notice")).to_contain_text("Approved")
        self.assertEqual(self.resolutions, [{"resolution": "approved"}])
        self.page.goto(f"{ORIGIN}/status/deliveries/{self.delivery}")
        self.page.locator(".response-note").fill("Recheck the result.")
        self.page.get_by_role("button", name="Reply", exact=True).click()
        status = self.page.locator(".response-outcome .response-status")
        fixtures.expect(status).to_contain_text("With the agent")
        fixtures.expect(status).to_contain_text("Sent to the agent")
        self.assertEqual(self.queue.operations, ["reopen", "inspect", "enqueue"])
        self.assertIn("Recheck the result.", self.queue.messages[0]["message"])
        self.assertFalse(self.page.evaluate("StatusAsks.ribbonField.local"))
        self.assertEqual(self.forwarded, [])
        self.assertEqual(self.failures, [])

    def paired_role(self, owner):
        self.ask.update(role_id="inspection", role_name="Inspector", owner_session_id=owner, thread_closed=True)
        self.ask_reopen_capability = True
        self.forwarded_for = ("100.64.0.99",)
        self.context.add_cookies([{"name": "__Host-agent-coord-device", "value": "paired", "url": ORIGIN,
                                  "httpOnly": True, "secure": True, "sameSite": "Strict"}])
        return self.open_ask()

    def test_paired_role_rechecks_owner_and_keeps_the_draft_through_conflict_and_retry(self):
        row = self.paired_role("first")
        fixtures.expect(row.locator(".ask-source")).to_contain_text("Inspector")
        fixtures.expect(row.locator(".conversation-link")).to_have_attribute("href", "agentcoord://thread/first")
        field = row.locator(".ask-note")
        field.fill("Check the figures.")
        self.ask["owner_session_id"] = "second"
        self.reply_errors = [{"code": "ask_owner_changed", "error": "Review the new owner."},
                             {"code": "submission_uncertain", "error": "Check delivery."}]
        reply = row.get_by_role("button", name="Reply without resolving")
        reply.click()
        fixtures.expect(row.locator(".conversation-link")).to_have_attribute("href", "agentcoord://thread/second")
        fixtures.expect(field).to_have_value("Check the figures.")
        reply.click()
        fixtures.expect(row.locator(".failure")).to_have_text("Check delivery.")
        fixtures.expect(field).to_have_value("Check the figures.")
        reply.click()
        fixtures.expect(row.locator(".ask-replied")).to_be_visible()
        first, retry, confirmed = self.reply_attempts
        self.assertNotEqual(first["requestId"], retry["requestId"])
        self.assertEqual(retry, confirmed)
        for payload in self.reply_attempts:
            self.assertEqual(payload, {"text": "Check the figures.", "requestId": payload["requestId"], "owner_session_id": "second"})
        self.assertEqual(self.resolutions, [])
        self.assertFalse(any("/threads/" in path or "/sessions/" in path for path in self.browser_reads))
        self.assertEqual(self.failures, [])

    def test_paired_role_resolution_while_typing_prevents_delivery(self):
        row = self.paired_role("first")
        field = row.locator(".ask-note")
        field.fill("Too late.")
        self.ask.update(status="resolved")
        row.get_by_role("button", name="Reply without resolving").click()
        fixtures.expect(row.locator(".failure")).to_contain_text("no longer open")
        fixtures.expect(field).to_have_value("Too late.")
        self.assertEqual(self.reply_attempts, [])
        self.assertFalse(any("/threads/" in path or "/sessions/" in path for path in self.browser_reads))
        self.assertEqual(self.failures, [])

    def test_paired_role_answer_after_transfer_uses_only_the_ask_endpoint(self):
        self.ask.update(kind="decision", resolutions=["answered"], fields=[{"id": "count", "type": "number",
                                                                          "label": "Count", "required": True}])
        row = self.paired_role("first")
        row.get_by_label("Count", exact=True).fill("7")
        self.ask["owner_session_id"] = "second"
        row.get_by_role("button", name="Send", exact=True).click()
        fixtures.expect(self.page.locator("#review-notice")).to_contain_text("Sent to the holder of Inspector")
        self.assertEqual(self.resolutions, [{"resolution": "answered", "values": {"count": 7}}])
        self.assertFalse(any("/threads/" in path or "/sessions/" in path for path in self.browser_reads))
        self.assertEqual(self.failures, [])

    def test_paired_role_vacancy_dismiss_undo_then_transfer_and_approve(self):
        self.page.set_viewport_size({"width": 390, "height": 844})
        row = self.paired_role(None)
        fixtures.expect(row.locator(".ask-composer")).to_contain_text("next holder")
        fixtures.expect(row.locator(".conversation-link")).to_have_count(0)
        fixtures.expect(row.get_by_role("button", name="Reply without resolving")).to_have_count(0)
        row.get_by_role("button", name="Dismiss", exact=True).click()
        notice = self.page.locator("#review-notice")
        fixtures.expect(notice).to_contain_text("Saved for the next holder of Inspector")
        self.ask["owner_session_id"] = "successor"
        self.page.get_by_role("button", name="Undo", exact=True).click()
        fixtures.expect(notice).to_contain_text("Ask reopened")
        row.locator(".ask-toggle").click()
        fixtures.expect(row.locator(".conversation-link")).to_have_attribute("href", "agentcoord://thread/successor")
        self.ask["owner_session_id"] = None
        row.get_by_role("button", name="Approve", exact=True).click()
        fixtures.expect(notice).to_contain_text("Saved for the next holder of Inspector")
        self.assertEqual(self.resolutions, [{"resolution": "dismissed"}, {}, {"resolution": "approved"}])
        self.assertFalse(any("/threads/" in path or "/sessions/" in path for path in self.browser_reads))
        self.assertEqual(self.failures, [])

    def test_paired_reopen_uses_same_origin_and_logs_upstream_failure(self):
        self.ask_reopen_capability, self.reopen_refusal = True, True
        self.forwarded_for = ("100.64.0.99",)
        self.context.add_cookies([{"name": "__Host-agent-coord-device", "value": "paired", "url": ORIGIN,
                                  "httpOnly": True, "secure": True, "sameSite": "Strict"}])
        self.page.set_viewport_size({"width": 390, "height": 844})
        row = self.open_ask()
        row.get_by_role("button", name="Dismiss", exact=True).click()
        undo = self.page.get_by_role("button", name="Undo", exact=True)
        notice = self.page.locator("#review-notice")
        fixtures.expect(undo).to_be_visible()
        with self.page.expect_response(lambda response: response.url.endswith("/status/api/ask-action-failure")) as logged:
            undo.click()
        self.assertEqual(logged.value.status, 200)
        fixtures.expect(notice).to_contain_text("Only dismissed asks can be reopened.")
        fixtures.expect(row).to_have_count(0)
        self.reopen_refusal = False
        undo.click()
        fixtures.expect(notice).to_contain_text("Ask reopened")
        fixtures.expect(row).to_be_visible()
        self.assertEqual(self.resolutions, [{"resolution": "dismissed"}, {}, {}])
        self.assertEqual(self.browser_reads.count("/api/browser/asks/7/reopen"), 2)
        self.assertEqual(self.forwarded, [])
        entry = json.loads((self.root / "viewer/ask-action-failures.jsonl").read_text())
        self.assertEqual((entry["operation"], entry["source"], entry["status"]), ("reopen", "paired-browser", 400))
        self.assertEqual(self.failures, [])


    def open_triage_ask(self):
        self.page.goto(ORIGIN + "/status/?mode=triage")
        self.page.locator('.triage-rail-item[data-key="ask-7"] .triage-rail-btn').evaluate("button => button.click()")

    def capture_pairing(self, name):
        directory = os.environ.get("STATUS_PAIRING_ARTIFACTS")
        if directory:
            Path(directory).mkdir(parents=True, exist_ok=True)
            self.page.screenshot(path=str(Path(directory) / (name + ".png")), full_page=True, animations="disabled")

    def test_inline_pairing_unlocks_triage_in_place_on_mobile_tablet_and_desktop(self):
        self.forwarded_for = ("100.64.0.99",)
        for width, theme, platform, expected_name in ((390, "light", "iPhone", "Status on iPhone"),
                (820, "dark", "iPad", "Status on iPad"), (1280, "light", "MacIntel", "Status browser")):
            with self.subTest(width=width):
                self.context.clear_cookies()
                self.page.close()
                self.page = self.context.new_page()
                self.page.on("pageerror", lambda error: self.failures.append(str(error)))
                self.page.set_viewport_size({"width": width, "height": 900})
                self.page.emulate_media(color_scheme=theme)
                self.page.add_init_script("Object.defineProperty(navigator, 'platform', {value: " + json.dumps(platform) + "})")
                baseline = os.environ.get("STATUS_PAIRING_BASELINE")
                if baseline:
                    for asset in ("asks.js", "review.css"):
                        content = subprocess.check_output(["git", "show", baseline + ":skills/status/assets/" + asset],
                                                          cwd=Path(__file__).resolve().parents[3])
                        self.page.route("**/" + asset + "*", lambda route, request, *, content=content, asset=asset:
                            route.fulfill(body=content, content_type="text/css" if asset.endswith("css") else "text/javascript"))
                    self.open_triage_ask()
                    fixtures.expect(self.page.locator("#triage-card-host .ask-unavailable")).to_be_visible()
                    self.capture_pairing(f"status-{width}-before")
                    for asset in ("asks.js", "review.css"):
                        self.page.unroute("**/" + asset + "*")
                self.open_triage_ask()
                card = self.page.locator("#triage-card-host")
                form = card.locator(".ribbon-pairing")
                fixtures.expect(form).to_be_visible()
                fixtures.expect(form.get_by_label("Device name", exact=True)).to_have_value(expected_name)
                form.get_by_label("Pairing link or token").fill(ORIGIN + "/pair#pair=valid-pairing-token")
                self.capture_pairing(f"status-{width}-after")
                current_url, position = self.page.url, self.page.locator(".triage-position").text_content()
                self.page.evaluate("window.pairingDocument = document; document.querySelector('#triage-card-host').dataset.preserved = 'yes'")
                form.get_by_role("button", name="Pair this browser").click()
                fixtures.expect(card.get_by_role("button", name="Approve", exact=True)).to_be_visible()
                fixtures.expect(card).to_have_attribute("data-preserved", "yes")
                self.assertTrue(self.page.evaluate("window.pairingDocument === document"))
                self.assertEqual(self.page.url, current_url)
                self.assertEqual(self.page.locator(".triage-position").text_content(), position)
                self.assertEqual(self.pairings[-1], {"token": "valid-pairing-token", "name": expected_name})
                other = self.context.browser.new_context(ignore_https_errors=True)
                self.addCleanup(other.close)
                self.assertEqual(other.cookies(ORIGIN), [])
                cookie = next(cookie for cookie in self.context.cookies() if cookie["name"] == "__Host-agent-coord-device")
                self.assertEqual((cookie["path"], cookie["secure"], cookie["httpOnly"], cookie["sameSite"]), ("/", True, True, "Strict"))
                self.assertNotIn("__Host-agent-coord-device", self.page.evaluate("document.cookie"))
                self.assertFalse(self.page.evaluate("StatusAsks.ribbonField.local"))
                card.get_by_role("button", name="Approve", exact=True).click()
                fixtures.expect(self.page.locator("#review-notice")).to_contain_text("Approved")
                self.assertTrue(self.page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        self.assertEqual(len(self.resolutions), 3)
        self.assertFalse(any("valid-pairing-token" in path for path in self.request_paths))
        self.assertEqual(self.forwarded, [])
        self.assertEqual(self.failures, [])

    def test_pairing_errors_keep_input_allow_retry_and_preserve_existing_ask_drafts(self):
        self.forwarded_for = ("100.64.0.99",)
        self.context.add_cookies([{"name": "__Host-agent-coord-device", "value": "paired", "url": ORIGIN,
                                  "httpOnly": True, "secure": True, "sameSite": "Strict"}])
        row = self.open_ask()
        row.locator(".ask-note").fill("Retain the review instruction.")
        # Expire this container's cookie, then reopen the existing ask without navigating or discarding its draft.
        self.context.clear_cookies()
        self.page.evaluate("StatusAsks.ribbonField.connect(true)")
        row.locator(".ask-toggle").click()
        row.locator(".ask-toggle").click()
        form = row.locator(".ribbon-pairing")
        link = form.get_by_label("Pairing link or token")
        link.fill(ORIGIN + "/pair#pair=expired-token")
        form.get_by_label("Device name", exact=True).fill("Status review tablet")
        form.get_by_role("button", name="Pair this browser").click()
        fixtures.expect(form.get_by_role("alert")).to_have_text("Pairing link is invalid or expired. Create a new link on your Mac.")
        fixtures.expect(link).to_have_value(ORIGIN + "/pair#pair=expired-token")
        self.capture_pairing("status-pairing-error")
        self.assertEqual(self.resolutions, [])
        link.fill("valid-pairing-token")
        form.get_by_role("button", name="Pair this browser").click()
        fixtures.expect(row.locator(".ask-note")).to_have_value("Retain the review instruction.")
        self.assertEqual(self.pairings[-1], {"token": "valid-pairing-token", "name": "Status review tablet"})
        self.assertEqual(self.failures, [])

    def test_pairing_refreshes_every_connected_form_and_keeps_other_drafts(self):
        self.forwarded_for = ("100.64.0.99",)
        row = self.open_ask()
        fixtures.expect(row.locator(".ribbon-pairing")).to_be_visible()
        # A second visible ask shares the connection but has its own response state and context.
        self.page.evaluate("""() => {
            const row = StatusAsks.createAskRow({id: 8, title: 'Review the second release', kind: 'approval',
                resolutions: ['approved'], session_id: 'second', thread_link: 'agentcoord://thread/second'},
                {changed: () => {}, publicUrl: location.origin + '/status', defaultOpen: true});
            document.querySelector('#asks .rows').append(row);
            const draft = document.createElement('textarea'); draft.id = 'unrelated-draft'; draft.value = 'Keep this report draft';
            document.body.append(draft);
        }""")
        fixtures.expect(self.page.locator("#asks .ribbon-pairing")).to_have_count(2)
        row.evaluate("row => { row.dataset.preserved = 'yes'; }")
        row.get_by_label("Pairing link or token").fill("#pair=valid-pairing-token")
        # Duplicate submits must not redeem a single-use link twice.
        row.locator("form").evaluate("form => { form.requestSubmit(); form.requestSubmit(); }")
        fixtures.expect(self.page.locator(".ribbon-pairing")).to_have_count(0)
        fixtures.expect(self.page.locator('[data-key="ask-8"] .ask-response')).to_be_visible()
        fixtures.expect(row.locator(".ask-response")).to_be_visible()
        # Only the unavailable controls are replaced: the list is not rebuilt around them.
        fixtures.expect(row).to_have_attribute("data-preserved", "yes")
        fixtures.expect(self.page.locator("#unrelated-draft")).to_have_value("Keep this report draft")
        self.assertEqual(len(self.pairings), 1)
        self.assertEqual(self.failures, [])

    def test_pairing_from_a_report_card_enables_its_response_in_place_and_keeps_the_note(self):
        self.forwarded_for = ("100.64.0.99",)
        # The link field is left by the pointer on one pass and submitted from the keyboard on the other.
        for keyboard in (False, True):
            with self.subTest(keyboard=keyboard):
                self.context.clear_cookies()
                self.pairings.clear()
                self.page.goto(ORIGIN + "/status/?mode=triage")
                self.page.locator('.triage-rail-item:not([data-key="ask-7"]) .triage-rail-btn').evaluate("button => button.click()")
                card = self.page.locator("#triage-card-host .triage-card")
                form = card.locator(".triage-action-panel .ribbon-pairing")
                fixtures.expect(form).to_be_visible()
                approve, reply = (card.get_by_role("button", name=name, exact=True) for name in ("Approve", "Reply"))
                fixtures.expect(approve).to_be_disabled()
                fixtures.expect(reply).to_be_disabled()
                card.locator(".response-note").fill("Release after the second check.")
                card.evaluate("card => { card.dataset.preserved = 'yes'; }")
                link = form.get_by_label("Pairing link or token")
                link.fill(ORIGIN + "/pair#pair=valid-pairing-token")
                if keyboard:
                    link.press("Enter")
                else:
                    form.get_by_role("button", name="Pair this browser").click()
                fixtures.expect(self.page.locator(".ribbon-pairing")).to_have_count(0)
                fixtures.expect(approve).to_be_enabled()
                fixtures.expect(reply).to_be_enabled()
                fixtures.expect(card).to_have_attribute("data-preserved", "yes")
                fixtures.expect(card.locator(".response-note")).to_have_value("Release after the second check.")
                self.assertEqual(len(self.pairings), 1)
        self.assertEqual(self.forwarded, [])
        self.assertEqual(self.failures, [])

    def test_pairing_transport_errors_and_incomplete_success_keep_the_form(self):
        self.forwarded_for = ("100.64.0.99",)
        row = self.open_ask()
        form = row.locator(".ribbon-pairing")
        fixtures.expect(form).to_be_visible()
        link = form.get_by_label("Pairing link or token")
        link.fill("valid-pairing-token")
        self.page.route("**/api/remote/pair", lambda route: route.abort())
        form.get_by_role("button", name="Pair this browser").click()
        fixtures.expect(form.get_by_role("alert")).to_have_text("Could not reach Ribbon Field. Your link is still here; try again.")
        fixtures.expect(link).to_have_value("valid-pairing-token")
        self.page.unroute("**/api/remote/pair")
        self.page.route("**/api/remote/pair", lambda route: route.fulfill(status=200, json={"paired": False}))
        form.get_by_role("button", name="Pair this browser").click()
        fixtures.expect(form.get_by_role("alert")).to_contain_text("could not pair this browser")
        fixtures.expect(link).to_have_value("valid-pairing-token")
        self.page.unroute("**/api/remote/pair")
        self.assertEqual(self.pairings, [])
        form.get_by_role("button", name="Pair this browser").click()
        fixtures.expect(row.locator(".ask-response")).to_be_visible()
        self.assertEqual(self.failures, [])

    def test_selection_pairing_preserves_question_and_sends_after_explicit_retry(self):
        self.forwarded_for = ("100.64.0.99",)
        self.page.goto(f"{ORIGIN}/status/deliveries/{self.delivery}")
        self.page.locator("article.sheet h1").evaluate("""element => {
            const range = document.createRange(); range.selectNodeContents(element);
            getSelection().removeAllRanges(); getSelection().addRange(range);
        }""")
        panel = self.page.locator(".selection-panel")
        panel.get_by_role("button", name="Question…", exact=True).click()
        panel.locator("textarea").fill("What supports this verification?")
        panel.get_by_role("button", name="Send", exact=True).click()
        form = panel.locator(".ribbon-pairing")
        fixtures.expect(form).to_be_visible()
        form.get_by_label("Pairing link or token").fill("pair=valid-pairing-token")
        form.get_by_label("Device name", exact=True).fill("")
        form.get_by_role("button", name="Pair this browser").click()
        fixtures.expect(form).to_have_count(0)
        fixtures.expect(panel.locator("textarea")).to_have_value("What supports this verification?")
        self.assertEqual(self.queue.messages, [])
        panel.get_by_role("button", name="Send", exact=True).click()
        fixtures.expect(panel).to_contain_text("Sent your question")
        self.assertIn("What supports this verification?", self.queue.messages[0]["message"])
        self.assertEqual(self.forwarded, [])
        self.assertEqual(self.failures, [])


if __name__ == "__main__":
    unittest.main()
