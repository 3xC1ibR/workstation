"""App Hub publishing and read-only HTTP contract."""
import http.client
import json
import subprocess
import sys
import threading
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import application_widgets as widgets
import pytest
from directory_server import make_server, render_pwa_icon_png
from directory_store import DirectoryStore

CLI = Path(__file__).resolve().parents[1] / "scripts" / "personal_applications.py"
SAMPLE = {"title": "Training", "blocks": [{"type": "metric", "value": "5 km"}]}


def command(root, *args, document=None, success=True):
    result = subprocess.run([sys.executable, str(CLI), "--state-home", str(root), "widget", *args],
                            input=json.dumps(document), text=True, capture_output=True, timeout=15, check=False)
    assert result.returncode == (0 if success else 1), result.stderr
    if success:
        return json.loads(result.stdout)
    assert not result.stdout and "Traceback" not in result.stderr
    return result.stderr


def read_document(root, document):
    path = root / "snapshot.json"
    path.write_text(document if isinstance(document, str) else json.dumps(document))
    return widgets.read_document(str(path), DirectoryStore(root, tailscale_reader=dict))


def test_cli_file_stdin_readback_and_atomic_replacement(tmp_path):
    path = tmp_path / "source.json"
    path.write_text(json.dumps(SAMPLE))
    assert command(tmp_path, "validate", str(path))["valid"]
    assert command(tmp_path, "validate", "-", document={**SAMPLE, "stale_minutes": None})["valid"]
    assert command(tmp_path, "list") == []
    first = command(tmp_path, "publish", "distance", str(path))
    assert first["revision"] == 1
    assert (tmp_path / "widgets.sqlite3").stat().st_mode & 0o777 == 0o600
    assert command(tmp_path, "show", "distance") == {**SAMPLE, **first, "theme": "paper", "refresh_minutes": 30}

    command(tmp_path, "publish", "second", "-", document=SAMPLE)
    changed = {"title": "距离", "blocks": [{"type": "metric", "value": "8 km"}]}
    update = command(tmp_path, "publish", "distance", "-", document=changed)
    assert update["revision"] == 2 and update["created_at"] == first["created_at"] < update["updated_at"]
    assert [record["id"] for record in command(tmp_path, "list")] == ["second", "distance"]
    command(tmp_path, "publish", "distance", "-", document={"title": "Private", "blocks": []}, success=False)
    assert command(tmp_path, "show", "distance")["blocks"] == changed["blocks"]
    assert command(tmp_path, "remove", "distance")["removed"]
    command(tmp_path, "show", "distance", success=False)
    command(tmp_path, "remove", "distance", success=False)
    command(tmp_path, "publish", "../outside", "-", document=SAMPLE, success=False)


def test_all_blocks_and_layouts_require_registered_applications(tmp_path):
    page = tmp_path / "index.html"
    page.write_text("<title>Training</title>")
    DirectoryStore(tmp_path, tailscale_reader=dict).publish_static("training", page)
    image = b64encode(render_pwa_icon_png(32)).decode()
    document = {
        "title": "Training", "application": "training", "symbol": "figure.run", "theme": "forest",
        "refresh_minutes": 15, "stale_minutes": 60, "blocks": [
            {"type": "metric", "value": "10 km", "label": "Distance"},
            {"type": "progress", "fraction": 0.75, "label": "Goal"},
            {"type": "row", "label": "Next", "symbol": "clock", "value": "10 am", "application": "training"},
            {"type": "text", "text": "Today", "style": "headline"},
            {"type": "divider"},
            {"type": "sparkline", "values": [1, 3.25, 6, -2]},
            {"type": "countdown", "timestamp": 1800000000.5, "label": "Start"},
            {"type": "elapsed", "timestamp": 1700000000},
            {"type": "image", "data": image},
        ], "variants": {family: SAMPLE["blocks"] for family in widgets.FAMILIES},
    }
    assert read_document(tmp_path, document) == document
    document["variants"]["large"] = [{"type": "text", "text": "Ready", "application": "unknown"}]
    with pytest.raises(widgets.WidgetError, match="Unknown application"):
        read_document(tmp_path, document)


def serve_configuration(**routes):
    return {"Web": {"walle.example.ts.net:443": {"Handlers": {
        f"/{name}": {"Proxy": f"http://127.0.0.1:{port}"} for name, port in routes.items()}}}}


def test_application_check_contacts_no_application(tmp_path):
    """Requesting every application's page for each publication loaded the machine about 1,000 times a day."""
    def probe(target):
        pytest.fail(f"requested {target}")

    def check(served, *applications):
        reads = []

        def read():
            reads.append(served)
            return served

        store = DirectoryStore(tmp_path, tailscale_reader=read, probe_fn=probe)
        path = tmp_path / "snapshot.json"
        try:
            for application in applications:
                path.write_text(json.dumps({**SAMPLE, "application": application}))
                widgets.read_document(str(path), store)
        finally:
            assert len(reads) <= 1
        return len(reads)

    first = serve_configuration(status=8766)
    assert check(first, "tailnet:status", "tailnet:status") == 1
    assert check(None, "tailnet:status") == 0, "a remembered route needs no new read"
    assert check(serve_configuration(status=8766, films=8815), "tailnet:films") == 1, "a new route is found at once"
    for served in (first, None):
        with pytest.raises(widgets.WidgetError, match="Unknown application"):
            check(served, "tailnet:absent")


def test_application_check_accepts_exactly_the_catalog(tmp_path):
    served = serve_configuration(status=8766, films=8815, music=8095)
    store = DirectoryStore(tmp_path, tailscale_reader=lambda: served,
                           probe_fn=lambda target: {"reachable": False, "title": None})
    page = tmp_path / "index.html"
    page.write_text("<title>Training</title>")
    store.publish_static("training", page)
    store._save_registry({"version": 1, "preferences": {"training": {"archived": True}}, "applications": {
        **store._load_registry()["applications"],
        "films": {"kind": "proxied_service", "upstream": "http://127.0.0.1:8815/"},
        "music": {"kind": "tailnet_service", "url": "https://walle.example.ts.net/music"}}})
    catalog = store.catalog(fresh=True)
    listed = {item["id"] for shelf in ("active", "pinned", "inactive") for item in catalog[shelf]}
    assert listed == {"training", "films", "music", "tailnet:status"}
    candidates = listed | {"tailnet:films", "tailnet:music", "tailnet:training", "status"}
    assert store.unknown_applications(candidates) == candidates - listed


def test_former_route_address_opens_the_application_registered_in_its_place(tmp_path):
    served = serve_configuration(mandarin=8798, status=8766)
    store = DirectoryStore(tmp_path, tailscale_reader=lambda: served,
                           probe_fn=lambda target: {"reachable": False, "title": None})
    assert store.successor("tailnet:mandarin") is None
    store._save_registry({"version": 1, "preferences": {}, "applications": {
        "mandarin-acquisition": {"kind": "proxied_service", "upstream": "http://127.0.0.1:8798"}}})
    server = make_server(store, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        def location(identifier):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            connection.request("GET", "/open/" + identifier)
            response = connection.getresponse()
            assert response.status == 302
            return response.getheader("Location")

        assert location("tailnet:mandarin") == "/open/mandarin-acquisition"
        assert location("tailnet%3Amandarin") == "/open/mandarin-acquisition"
        assert location("tailnet:status") == "https://walle.example.ts.net/status/"
        assert location("tailnet:absent") == "/"
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("change", [
    {"application": "https://invalid.test"}, {"application": "tailnet:not-registered"},
    {"title": ""}, {"title": "A" * 81}, {"symbol": "file:///etc/passwd"}, {"theme": "invalid"},
    {"refresh_minutes": 0}, {"refresh_minutes": True}, {"refresh_minutes": 35.5}, {"stale_minutes": -1},
    {"variants": {"medium": []}}, {"variants": {"unknown": SAMPLE["blocks"]}},
    {"blocks": SAMPLE["blocks"] * 25}, {"blocks": []}, {"revision": 9}, {"id": "fake"},
])
def test_reject_invalid_fields(tmp_path, change):
    with pytest.raises(widgets.WidgetError):
        read_document(tmp_path, {**SAMPLE, **change})


@pytest.mark.parametrize("block", [
    None, {"type": []}, {"type": "web"}, {"type": "divider"}, {"type": "text", "text": " ", "style": "other"},
    {"type": "row", "value": "No label"}, {"type": "metric", "value": 2}, {"type": "text", "text": "x", "url": "x"},
    {"type": "progress", "fraction": 1.1}, {"type": "progress", "fraction": True},
    {"type": "elapsed", "timestamp": "tomorrow"}, {"type": "countdown", "timestamp": 1767765000000},
    {"type": "sparkline", "values": [0]}, {"type": "sparkline", "values": [1, float("nan")]},
    {"type": "sparkline", "values": [0] * 257}, {"type": "image", "data": "???"},
    {"type": "image", "data": b64encode(b"<svg/>").decode()},
    {"type": "image", "data": b64encode(render_pwa_icon_png(32)[:-2]).decode()},
])
def test_reject_invalid_blocks(tmp_path, block):
    with pytest.raises(widgets.WidgetError):
        read_document(tmp_path, {**SAMPLE, "blocks": [block]})


def test_input_checks_and_private_failure_log(tmp_path):
    for content in ('{"title":"one","title":"two"}', '["\\ud800"]', " " * (widgets.MAX_DOCUMENT_BYTES + 1)):
        with pytest.raises(widgets.WidgetError):
            read_document(tmp_path, content)
    error = command(tmp_path, "publish", "sample", "-", document={**SAMPLE, "private-value": "never-log"}, success=False)
    log = tmp_path / "widget-failures.jsonl"
    assert log.stat().st_mode & 0o777 == 0o600
    entry = json.loads(log.read_text())
    assert entry["operation"] == "publish" and entry["surface"] == "cli" and entry["id"] == "sample"
    assert "never-log" not in error + log.read_text() and "private-value" not in error + log.read_text()
    for _ in range(135):
        widgets.record_failure(tmp_path, "cli", "read", OSError("never-log"))
    assert len(log.read_text().splitlines()) == 128 and "never-log" not in log.read_text()


def test_reject_oversized_or_corrupt_images(tmp_path):
    raw = render_pwa_icon_png(32)
    for image in (raw + bytes(widgets.MAX_PNG_BYTES), raw[:16] + (1025).to_bytes(4, "big") + raw[20:],
                  raw[:35] + b"!" + raw[36:]):
        with pytest.raises(widgets.WidgetError):
            read_document(tmp_path, {**SAMPLE, "blocks": [{"type": "image", "data": b64encode(image).decode()}]})


def test_concurrent_writers_never_lose_a_revision(tmp_path, monkeypatch):
    with ThreadPoolExecutor(max_workers=5) as pool:
        receipts = list(pool.map(lambda _: widgets.WidgetStore(tmp_path).publish("distance", SAMPLE), range(20)))
    assert sorted(item["revision"] for item in receipts) == list(range(1, 21))
    store = widgets.WidgetStore(tmp_path)
    assert store.show("distance")["revision"] == 20
    monkeypatch.setattr(widgets, "MAX_WIDGETS", 1)
    assert store.publish("distance", SAMPLE)["revision"] == 21
    with pytest.raises(widgets.WidgetError, match="capacity"):
        store.publish("another", SAMPLE)
    monkeypatch.setattr(widgets, "MAX_CATALOG_BYTES", 12)
    with pytest.raises(widgets.WidgetError, match="capacity"):
        store.publish("distance", SAMPLE)
    assert store.show("distance")["revision"] == 21


def test_http_reads_updates_and_rejects_remote_writes(tmp_path):
    server = make_server(DirectoryStore(tmp_path, tailscale_reader=dict), port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/api/widgets"
    try:
        with urlopen(url, timeout=5) as response:
            assert json.load(response) == {"version": 1, "widgets": []}
        receipt = command(tmp_path, "publish", "distance", "-", document=SAMPLE)
        with urlopen(url, timeout=5) as response:
            assert response.headers["Cache-Control"] == "no-store"
            latest = json.load(response)["widgets"][0]
            assert latest == {**SAMPLE, **receipt, "theme": "paper", "refresh_minutes": 30}
        with urlopen(url + "/distance", timeout=5) as response:
            assert json.load(response) == latest
        with urlopen(Request(url, method="HEAD"), timeout=5) as response:
            assert not response.read()
        for method in ("PUT", "POST", "PATCH", "DELETE"):
            with pytest.raises(HTTPError) as result:
                urlopen(Request(url + "/distance", method=method), timeout=5)
            assert result.value.code in (404, 405)
        for headers in ({"Origin": "https://example.org"}, {"Host": "elsewhere.test"}):
            with pytest.raises(HTTPError) as result:
                urlopen(Request(url, headers=headers), timeout=5)
            assert result.value.code == 403
        command(tmp_path, "remove", "distance")
        for path in ("/distance", "/..", "/invalid/id"):
            with pytest.raises(HTTPError) as result:
                urlopen(url + path, timeout=5)
            assert result.value.code == 404
        (tmp_path / "widgets.sqlite3").write_bytes(b"corrupt private data")
        with pytest.raises(HTTPError) as result:
            urlopen(url, timeout=5)
        assert result.value.code == 503
        log = (tmp_path / "widget-failures.jsonl").read_text()
        assert "corrupt private data" not in log and json.loads(log)["surface"] == "/api/widgets"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
