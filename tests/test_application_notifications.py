"""Notification contracts tested with temporary state and a captured, encrypted provider request."""

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import stat
import subprocess
import sys
import threading
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
import requests

SKILLS = Path(__file__).resolve().parents[1] / "skills"
HUB = SKILLS / "personal-applications"
sys.path[:0] = [str(HUB / "scripts"), str(SKILLS / "status/scripts")]
from application_notifications import NotificationStore
from directory_server import make_server
from directory_store import DirectoryStore
from notification_transport import encode_key, generate_keys, send, validate_subscription
from status_notifications import StatusNotificationMonitor


def subscription(suffix):
    return {
        "endpoint": "https://web.push.apple.com/" + suffix,
        "keys": {"auth": encode_key(bytes(range(16))), "p256dh": generate_keys()[1]},
    }


def test_keys_and_atomic_publication(tmp_path):
    store = NotificationStore(tmp_path)
    with ThreadPoolExecutor(8) as pool:
        keys = list(pool.map(lambda _: store.keys()[1], range(16)))
        events = list(
            pool.map(
                lambda _: store.record("films", "Ready", "Review film", idempotency_key="receipt"), range(16)
            )
        )
    assert len(set(keys)) == 1 and len(keys[0]) == 87
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert sum(row["created"] for row in events) == 1
    assert store.status()["unread_by_application"] == {"films": 1}
    with store.connection() as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert NotificationStore(tmp_path).keys()[1] == keys[0]


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://fcm.googleapis.com/a",
        "https://fcm.googleapis.com:444/a",
        "https://fcm.googleapis.com.example/a",
        "https://fcm.googleapis.com@localhost/a",
        "https://@fcm.googleapis.com/a",
        "https://fcm.googleapis.com/a#fragment",
        "https://push.apple.com.invalid/a",
        "https://127.0.0.1/a",
    ],
)
def test_invalid_provider(endpoint):
    candidate = subscription("one")
    candidate["endpoint"] = endpoint
    with pytest.raises(ValueError):
        validate_subscription(candidate)


@pytest.mark.parametrize(
    ("key", "encoded"),
    [
        ("auth", "A" * 20),
        ("auth", "@"),
        ("p256dh", encode_key(b"\x04" + bytes(64))),
        ("p256dh", encode_key(b"\x02" + bytes(64))),
    ],
)
def test_invalid_encryption_key(key, encoded):
    candidate = subscription("two")
    candidate["keys"][key] = encoded
    with pytest.raises(ValueError):
        validate_subscription(candidate)


def test_transport_signs_and_encrypts_without_redirects_or_environment(monkeypatch):
    candidate = subscription("capture")
    captured = {}

    def capture(session, method, url, **kwargs):
        captured.update(kwargs, method=method, url=url, trust_env=session.trust_env)
        response = requests.Response()
        response.status_code = 201
        response._content = b""
        return response

    monkeypatch.setattr(requests.Session, "request", capture)
    code, _ = send(
        candidate, {"body": "private notification"}, generate_keys()[0], "https://host.example", "high"
    )
    assert code == 201 and captured["url"] == candidate["endpoint"]
    assert not captured["allow_redirects"] and not captured["trust_env"]
    assert b"private notification" not in captured["data"]
    headers = {name.lower(): value for name, value in captured["headers"].items()}
    assert headers["content-encoding"] == "aes128gcm" and headers["authorization"].startswith("vapid ")
    assert headers["urgency"] == "high"


@pytest.mark.parametrize("provider", ["web.push.apple.com", "fcm.googleapis.com"])
def test_port_in_hub_origin_is_preserved_in_links_but_not_signing_contact(tmp_path, monkeypatch, provider):
    origin = "https://hub.example:8447"
    store = NotificationStore(tmp_path, origin)
    candidate = subscription("registered")
    candidate["endpoint"] = f"https://{provider}/registered"
    store.subscribe(candidate, "aos", "phone")
    store.record("aos", "Agent replied", "Open AOS", url="/proxy/aos/?channel=aos")
    captured = []

    def capture(session, request, **options):
        captured.append(request)
        response = requests.Response()
        response.status_code = 201
        response._content = b""
        return response

    monkeypatch.setattr(requests.Session, "send", capture)
    assert store.dispatch()
    assert len(captured) == 1
    token = captured[0].headers["Authorization"].split("t=", 1)[1].split(",", 1)[0]
    claims = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))
    assert claims["sub"] == "https://hub.example"
    assert claims["aud"] == f"https://{provider}"
    with store.connection() as db:
        assert db.execute("SELECT state FROM outbox").fetchone()[0] == "delivered"
        assert db.execute("SELECT url FROM notifications").fetchone()[0] == origin + "/proxy/aos/?channel=aos"


def test_delivery_failure_records_only_safe_diagnostics(tmp_path):
    store = NotificationStore(tmp_path)
    store.subscribe(subscription("private-endpoint"), "aos", "phone")
    store.record("aos", "Private title", "Private body")

    def reject(*args):
        raise ValueError("private-endpoint")

    with store.connection(write=True) as db:
        db.executemany(
            "INSERT INTO delivery_failures VALUES (0,0,'provider',1,'HTTP 503')",
            [()] * 512,
        )
    assert store.dispatch(reject)
    with store.connection() as db:
        assert db.execute("SELECT count(*) FROM delivery_failures").fetchone()[0] == 512
        row = dict(db.execute("SELECT * FROM delivery_failures ORDER BY rowid DESC").fetchone())
        assert row["provider"] == "web.push.apple.com" and row["error"] == "ValueError"
        assert row["attempt"] == 1 and row["recorded"] > 0 and row["notification"] == 1
        assert "private" not in str(row).lower()
        assert db.execute("SELECT state FROM outbox").fetchone()[0] == "pending"


def test_two_scopes_mute_read_and_device_deduplication(tmp_path):
    store = NotificationStore(tmp_path)
    for endpoint, scope, device in [
        ("launcher", "*", "phone"),
        ("status", "tailnet:status", "phone"),
        ("desktop", "*", "desktop"),
    ]:
        data = subscription(endpoint)
        for _ in range(2):
            store.subscribe(data, scope, device)
    first = store.record("tailnet:status", "Report", "Read this", urgency="high", idempotency_key="report")
    assert store.status("tailnet:status", "phone")["subscribed"]
    sent = []

    def deliver(sub, payload, key, origin, urgency):
        sent.append((urlsplit(sub["endpoint"]).path, payload["badge"], urgency))
        return 201, None

    while store.dispatch(deliver):
        pass
    assert sorted(sent) == [("/desktop", 1, "high"), ("/status", 1, "high")]
    store.record("films", "New film", "Review")
    assert store.mark_read("tailnet:status", [first["id"]])["unread_by_application"] == {"films": 1}
    store.settings("tailnet:status", asks=False)
    store.record("tailnet:status", "Choice", "Approve", category="asks")
    store.settings("films", muted=True)
    store.record("films", "Another film", "Review")
    assert not store.dispatch(deliver)
    assert store.status("tailnet:status")["asks"] is False
    store.unsubscribe(data["endpoint"])
    assert not store.status("*", "desktop")["subscribed"]


def test_retry_after_and_expired_subscription(tmp_path):
    store = NotificationStore(tmp_path)
    store.subscribe(subscription("expired"), "*", "a")
    store.record("films", "Ready", "Open")
    with store.connection() as db:
        now = db.execute("SELECT next_attempt FROM outbox").fetchone()[0]
    assert store.dispatch(lambda *args: (429, "600"), lambda: now)
    assert not store.dispatch(lambda *args: (410, None), lambda: now + 599)
    assert store.dispatch(lambda *args: (410, None), lambda: now + 600)
    assert store.status()["subscriptions"] == 0


def test_api_cli_cors_and_sdk(tmp_path):
    root = tmp_path / "directory"
    server = make_server(
        DirectoryStore(root, tailscale_reader=lambda: {}), port=0, public_url="https://host.example:8447"
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    headers = {"Origin": "https://host.example:8444"}
    try:

        def call(method, path, **kwargs):
            return requests.request(
                method, base + path, headers=kwargs.pop("headers", headers), timeout=5, **kwargs
            )

        key = call("GET", "/api/notifications/vapid-public-key").json()
        assert key["enabled"] and len(key["public_key"]) == 87
        path = "/api/notifications/subscriptions"
        assert call("OPTIONS", path).headers["Access-Control-Allow-Origin"] == headers["Origin"]
        assert call("OPTIONS", path, headers={"Origin": "https://host.example.evil"}).status_code == 403
        sub = subscription("local")
        assert call(
            "POST", path, json={"subscription": sub, "device_id": "phone", "scope_application": "films"}
        ).json()["subscribed"]
        assert call("DELETE", path, json={"endpoint": sub["endpoint"]}).ok
        assert (
            call(
                "POST",
                "/api/applications/films/notifications",
                data="{}",
                headers={"Content-Type": "text/plain"},
            ).status_code
            == 400
        )

        def cli(*args):
            return json.loads(
                subprocess.check_output(
                    [
                        sys.executable,
                        str(HUB / "scripts/personal_applications.py"),
                        "--state-home",
                        str(root),
                        *args,
                    ]
                )
            )

        item = cli("notify", "films", "--title", "Film", "--body", "Ready", "--idempotency-key", "once")
        assert call(
            "POST",
            "/api/applications/films/notifications",
            json={"title": "Film", "body": "Ready", "idempotency_key": "once"},
        ).json() == {**item, "created": False}
        assert len(cli("notifications", "list", "--application", "films", "--limit", "1")) == 1
        assert cli("notifications", "status")["unread_total"] == 1
        assert call("POST", "/api/notifications/read", json={"ids": [item["id"]]}).json()["unread_total"] == 0
        assert call("PUT", "/api/applications/films/notification-settings", json={"muted": True}).ok
        for route in ("/service-worker.js", "/sdk/notifications.js", "/sdk/notification-worker.js"):
            script = call("GET", route)
            assert script.ok and "javascript" in script.headers["Content-Type"]
            subprocess.run(["node", "--check"], input=script.text, text=True, check=True)
        assert not (root / "registry.json").exists()
    finally:
        server.shutdown()
        server.server_close()


def test_status_historical_seed_revision_retry_and_asks(tmp_path):
    store = NotificationStore(tmp_path / "directory")
    inbox = tmp_path / "status/inbox"
    now = datetime.now(timezone.utc)
    historical = (now - timedelta(hours=1)).isoformat()
    future = (now + timedelta(seconds=30)).isoformat()

    def publish(letter, collection, date, revision):
        identifier = letter * 64
        dest = inbox / collection / identifier
        dest.mkdir(parents=True)
        name = "manifest.json" if collection == "reports" else "delivery.json"
        (dest / name).write_text(
            json.dumps(
                {
                    "id": identifier,
                    "title": "Report",
                    "summary": "Changed",
                    "received_at": date,
                    "revision": revision,
                }
            )
        )

    publish("a", "reports", historical, 1)
    publish("b", "deliveries", historical, 1)
    listing = {"available": False, "asks": []}
    reader = SimpleNamespace(current=lambda: listing)
    monitor = StatusNotificationMonitor(inbox, "https://host/status", reader, store.record)
    monitor.scan()
    assert not store.status()["items"]
    incomplete = inbox / "reports" / ("e" * 64)
    incomplete.mkdir()
    (incomplete / "manifest.json").write_text(json.dumps({"id": incomplete.name}))
    publish("c", "reports", future, 2)
    publish("d", "deliveries", future, 2)
    listing.update(
        available=True,
        asks=[
            {"id": 1, "created_at": historical, "title": "Old"},
            {"id": 2, "created_at": future, "title": "New", "blocking": True},
        ],
    )
    saved = monitor.path.read_bytes()
    monitor.scan()
    monitor.path.write_bytes(saved)  # Crash between enqueue and ledger replacement.
    monitor.scan()
    events = store.status()["items"]
    assert len(events) == 3 and all(e["application"] == "tailnet:status" for e in events)
    assert any(e["urgency"] == "high" and e["url"].endswith("/status/#ask-2") for e in events)
    with store.connection() as db:
        assert {r[0] for r in db.execute("SELECT idempotency_key FROM notifications")} == {
            "status:report:" + "c" * 64 + ":2",
            "status:report:" + "d" * 64 + ":2",
            "status:ask:2",
        }


def test_expired_standalone_falls_back_to_same_device_launcher(tmp_path):
    store = NotificationStore(tmp_path)
    store.subscribe(subscription("launcher"), "*", "phone")
    store.subscribe(subscription("standalone"), "films", "phone")
    store.record("films", "New film", "Open the review")
    calls = []

    def deliver(sub, *args):
        route = urlsplit(sub["endpoint"]).path
        calls.append(route)
        return (410 if route == "/standalone" else 201), None

    while store.dispatch(deliver):
        pass
    assert calls == ["/standalone", "/launcher"]
    assert store.status()["outbox"] == {"delivered": 1}


def test_launcher_control_offline_and_background_push(tmp_path):
    from playwright.sync_api import sync_playwright

    directory = DirectoryStore(tmp_path / "directory", tailscale_reader=lambda: {})
    source = tmp_path / "films.html"
    source.write_text(
        "<!doctype html><html><head><title>Films</title></head><body>Film reviews</body></html>"
    )
    directory.publish_static("films", source)
    server = make_server(directory, port=0)
    server.stop_delivery.set()  # All events and subscription material belong to this local fixture.
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_port}"
    fake = subscription("browser-test")
    try:
        with sync_playwright() as driver:
            browser = driver.chromium.launch()
            context = browser.new_context(permissions=["notifications"])
            page = context.new_page()
            page.add_init_script(
                """
                Notification.requestPermission = async () => 'granted';
                let current = null;
                Object.defineProperty(ServiceWorkerRegistration.prototype,'pushManager',{get:()=>({
                    getSubscription:async()=>current,
                    subscribe:async()=>current={toJSON:()=>(SUB),endpoint:(SUB).endpoint,unsubscribe:async()=>{current=null;return true}}
                })});
            """.replace("SUB", json.dumps(fake))
            )
            page.goto(origin)
            page.get_by_role("link", name="Films", exact=True).first.wait_for()
            page.get_by_role("button", name="Notifications", exact=True).click()
            page.get_by_role("button", name="Enable on this device").click()
            page.locator(
                '#notification-controls :is(button:text("Disable on this device"), [role="status"]:not(:empty))'
            ).first.wait_for(timeout=8000)
            assert not page.locator('#notification-controls [role="status"]').inner_text()
            page.get_by_role("button", name="Test push").click()
            page.get_by_text("Test queued.").wait_for()
            assert requests.get(origin + "/api/notifications/status").json()["unread_total"] == 1
            page.get_by_role("button", name="Disable on this device").click()
            page.get_by_role("button", name="Enable on this device").wait_for()
            page.get_by_role("button", name="Close", exact=True).click()
            page.get_by_role("button", name="Notifications", exact=False).first.click()
            page.get_by_role("button", name="Mark all read").click()
            page.get_by_role("button", name="Close", exact=True).click()
            assert requests.get(origin + "/api/notifications/status").json()["unread_total"] == 0
            page.evaluate("navigator.serviceWorker.ready")
            page.reload()
            page.get_by_role("link", name="Films", exact=True).first.wait_for()
            page.evaluate("fetch('/api/catalog').then(r => r.json())")
            context.set_offline(True)
            page.reload(wait_until="domcontentloaded")
            page.get_by_role("link", name="Films", exact=True).first.wait_for(timeout=5000)
            context.close()

            mobile = browser.new_context(
                user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)", is_mobile=True
            )
            page = mobile.new_page()
            page.goto(origin)
            page.get_by_role("button", name="Notifications", exact=True).click()
            page.get_by_role("button", name="Add to Home Screen for iOS Push").click()
            page.get_by_role("dialog", name="Add to Home Screen for iOS Push").wait_for()
            mobile.close()
            browser.close()
        app = requests.get(origin + "/applications/films/")
        assert 'href="/applications/films/manifest.webmanifest"' in app.text
        assert (
            requests.get(origin + "/applications/films/manifest.webmanifest").json()["scope"]
            == "/applications/films/"
        )
        assert "notificationclick" in requests.get(origin + "/applications/films/notification-worker.js").text
    finally:
        server.shutdown()
        server.server_close()


def test_worker_badge_deep_link_and_read_receipt():
    script = """
    const assert = require('node:assert/strict');
    const listeners = {}, notices = [], reads = [], opened = [], badges = [];
    let pending;
    global.self = {location:{origin:'https://host.test'},registration:{scope:'https://host.test/status/',
      showNotification:async(title,options)=>notices.push({title,options})},
      clients:{matchAll:async()=>[],openWindow:async(url)=>opened.push(url)},
      navigator:{setAppBadge:async n=>badges.push(n),clearAppBadge:async()=>badges.push(0)},
      addEventListener:(name,operation)=>listeners[name]=operation};
    global.fetch = async (path,options)=>{
      reads.push([String(path),JSON.parse(options.body)]);
      return {ok:true,json:async()=>({unread_total:2,unread_by_application:{}})};
    };
    require(process.argv[1]);
    (async()=>{
      const item={id:17,title:'Report',body:'Ready',application:'tailnet:status',scope:'tailnet:status',
        tag:'report',url:'https://host.test/status/reports/17',icon:'https://host.test:8447/api/icons/status',badge:1};
      listeners.push({data:{json:()=>item},waitUntil:task=>pending=task}); await pending;
      assert.equal(notices.length,1); assert.equal(notices[0].options.tag,'tailnet:status:report');
      listeners.notificationclick({notification:{close(){},data:notices[0].options.data},waitUntil:task=>pending=task});
      await pending;
      assert.deepEqual(opened,[item.url]);
      assert.deepEqual(reads,[['https://host.test:8447/api/notifications/read',{ids:[17]}]]);
      assert.deepEqual(badges,[1,0]);
    })().catch(error=>{console.error(error);process.exitCode=1});
    """
    subprocess.run(["node", "-e", script, str(HUB / "assets/notification-worker.js")], check=True)


def test_real_status_publications_use_review_version_numbers_and_resolvable_links(tmp_path):
    from build_status import render
    from delivery_store import publish
    from register_status import register
    from status_server import make_server as make_status_server

    root = tmp_path / "inbox"
    directory = NotificationStore(tmp_path / "hub")
    reader = SimpleNamespace(current=lambda: {"available": True, "asks": []})
    monitor = StatusNotificationMonitor(root, "https://example.test/status", reader, directory.record)
    document = {
        "title": "Service report",
        "subject": "Test",
        "summary": "First revision",
        "generated_at": "2026-01-01T10:00:00Z",
    }
    register(document, render(document), workspace="/test", operation="test", root=root)
    publish({"title": "Delivery", "summary": "First revision"}, workspace="/test", key="test", root=root)
    monitor.scan()
    document.update(summary="Second revision", generated_at="2026-01-01T11:00:00Z")
    report_id = register(document, render(document), workspace="/test", operation="test", root=root)
    delivery_id = publish(
        {"title": "Delivery", "summary": "Second revision"}, workspace="/test", key="test", root=root
    )
    monitor.scan()
    with directory.connection() as db:
        assert {r[0] for r in db.execute("SELECT idempotency_key FROM notifications")} == {
            f"status:report:{report_id}:2",
            f"status:report:{delivery_id}:2",
        }
    server = make_status_server(root, 0, public_url="https://example.test/status", ask_reader=reader)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        for item in directory.status()["items"]:
            page = requests.get(base + urlsplit(item["url"]).path.removeprefix("/status"))
            assert page.ok and 'rel="manifest"' in page.text and "viewport-fit=cover" in page.text
        headers = {"Host": "example.test"}
        manifest = requests.get(base + "/status/manifest.webmanifest", headers=headers).json()
        assert manifest["scope"] == manifest["start_url"] == "/status/"
        for icon in manifest["icons"]:
            response = requests.get(base + icon["src"], headers=headers)
            assert response.content.startswith(b"\x89PNG") and response.ok
        for script in ("/status/service-worker.js", "/status/notification-worker.js"):
            response = requests.get(base + script, headers=headers)
            assert response.ok
            subprocess.run(["node", "--check"], input=response.text, text=True, check=True)
    finally:
        server.shutdown()
        server.server_close()
