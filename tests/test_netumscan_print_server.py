"""Print server and remote client tests with a simulated USB printer (no hardware)."""

from datetime import datetime
import json
from pathlib import Path
import sys
import threading
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("usb")
pytest.importorskip("PIL")

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "netumscan-print" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import print_receipt  # noqa: E402
import print_server  # noqa: E402

ZONE = ZoneInfo("America/Chicago")


class SimulatedPrinter:
    def __init__(self):
        self.writes = []

    def write(self, endpoint, data, timeout):
        self.writes.append(bytes(data))
        return len(data)

    def read(self, endpoint, size, timeout):
        return [0x12]


@pytest.fixture
def printer(monkeypatch):
    device = SimulatedPrinter()
    monkeypatch.setattr(print_receipt, "open_printer", lambda: device)
    import usb.util
    monkeypatch.setattr(usb.util, "dispose_resources", lambda _device: None)
    return device


def make_service(tmp_path, *, hour=9, minute=0, senders=None, **overrides):
    configuration = json.loads(json.dumps(print_server.DEFAULT_CONFIGURATION))
    configuration["senders"] = senders if senders is not None else {"localhost": {}, "rs-macbook-pro": {}}
    configuration.update(overrides)
    names = {"100.101.102.103": "rs-macbook-pro", "100.64.0.9": "unlisted-device"}
    return print_server.PrintService(
        configuration, tmp_path / "state", whois=names.get,
        now=lambda: datetime(2026, 12, 3, hour, minute, tzinfo=ZONE))


def png(tmp_path, height=80):
    from PIL import Image, ImageDraw
    image = Image.new("L", (576, height), 255)
    ImageDraw.Draw(image).rectangle((10, 10, 300, height - 10), fill=0)
    path = tmp_path / f"strip_{height}.png"
    image.save(path)
    return path


def submit(service, job_id, body, kind="image", sender="rs-macbook-pro", dry_run=False, **parameters):
    return service.submit(sender, job_id, kind, body, parameters, dry_run)


def test_identity_allows_listed_tailnet_device_and_loopback(tmp_path):
    service = make_service(tmp_path)
    assert service.identify("100.101.102.103") == "rs-macbook-pro"
    assert service.identify("127.0.0.1") == "localhost"
    for address in ("100.64.0.9", "192.168.1.20"):
        with pytest.raises(print_server.JobError) as error:
            service.identify(address)
        assert error.value.code == "sender_not_allowed"


def test_image_job_prints_once_and_duplicate_returns_original(tmp_path, printer):
    service = make_service(tmp_path)
    body = png(tmp_path).read_bytes()
    record, duplicate = submit(service, "job-00000001", body)
    assert not duplicate and record["state"] == "usb_transfer_complete"
    assert record["feed_length_mm"] == 10.0 and record["sender"] == "rs-macbook-pro"
    writes = len(printer.writes)
    again, duplicate = submit(service, "job-00000001", body)
    assert duplicate and again["state"] == "usb_transfer_complete"
    assert len(printer.writes) == writes
    ledger = [json.loads(line) for line in (tmp_path / "state" / "jobs.jsonl").read_text().splitlines()]
    assert [entry["job_id"] for entry in ledger] == ["job-00000001"]


def test_payload_matches_direct_usb_preparation(tmp_path, printer):
    service = make_service(tmp_path)
    path = png(tmp_path)
    record, _ = submit(service, "job-00000002", path.read_bytes())
    _, local_payload = print_receipt.prepare_image(path)
    assert record["sha256"] == print_receipt.hashlib.sha256(local_payload).hexdigest()


def test_quiet_hours_job_limit_and_daily_budget_refuse_without_printing(tmp_path, printer):
    late_evening = make_service(tmp_path / "evening", hour=23, minute=0)
    assert late_evening.status("rs-macbook-pro")["quiet_hours"]["active"] is False

    quiet = make_service(tmp_path / "quiet", hour=23, minute=35)
    record, _ = submit(quiet, "job-00000003", png(tmp_path).read_bytes())
    assert (record["state"], record["reason"]) == ("refused", "quiet_hours")

    limited = make_service(tmp_path / "limited", maximum_job_length_mm=20)
    record, _ = submit(limited, "job-00000004", png(tmp_path, height=400).read_bytes())
    assert (record["state"], record["reason"]) == ("refused", "job_too_long")

    budgeted = make_service(tmp_path / "budget", daily_paper_budget_mm=40)
    first, _ = submit(budgeted, "job-00000005", png(tmp_path, height=80).read_bytes())
    second, _ = submit(budgeted, "job-00000006", png(tmp_path, height=120).read_bytes())
    assert first["state"] == "usb_transfer_complete"
    assert (second["state"], second["reason"]) == ("refused", "daily_budget_exhausted")
    assert budgeted.budget(budgeted.now())["used_mm"] == 22.0
    assert len(printer.writes) > 0 and quiet.paper_used_mm("2026-12-03") == 0


def test_sender_specific_length_limit(tmp_path, printer):
    service = make_service(tmp_path, maximum_job_length_mm=20,
                           senders={"rs-macbook-pro": {"maximum_job_length_mm": 100}})
    record, _ = submit(service, "job-00000007", png(tmp_path, height=400).read_bytes())
    assert record["state"] == "usb_transfer_complete"


def test_invalid_image_is_rejected_and_dry_run_never_prints(tmp_path, printer):
    service = make_service(tmp_path)
    record, _ = submit(service, "job-00000008", b"not a png")
    assert (record["state"], record["reason"]) == ("rejected", "invalid_job")
    record, _ = submit(service, "job-00000009", png(tmp_path).read_bytes(), dry_run=True)
    assert record["state"] == "validated" and printer.writes == []


def test_interrupted_jobs_are_recovered_as_uncertain_or_not_submitted(tmp_path):
    service = make_service(tmp_path)
    for job_id, state in (("job-0000000a", "submission_started"), ("job-0000000b", "received")):
        directory = service.job_directory(job_id)
        directory.mkdir()
        print_receipt.save_record(directory / "receipt.json", {"job_id": job_id, "state": state})
    recovered = make_service(tmp_path)
    assert recovered.read_job("job-0000000a")["state"] == "transfer_uncertain"
    assert recovered.read_job("job-0000000b")["state"] == "not_submitted"


def test_remote_client_round_trip_over_http(tmp_path, printer, monkeypatch):
    service = make_service(tmp_path)
    server = print_server.ThreadingHTTPServer(("127.0.0.1", 0), print_server.make_handler(service))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    address = f"127.0.0.1:{server.server_address[1]}"
    try:
        status = print_receipt.remote_status(address)
        assert status["ready"] is True and status["accepting_jobs"] is True
        job = tmp_path / "client_job"
        monkeypatch.setattr(sys, "argv", ["netumscan-print", "--printer", address, "--image",
                                          str(png(tmp_path)), "--submit", "--output-directory", str(job)])
        print_receipt.main()
        receipt = json.loads((job / "receipt.json").read_text())
        assert receipt["state"] == "usb_transfer_complete"
        assert receipt["server"]["payload_matches"] is True
        server_record = service.read_job(receipt["server"]["job_id"])
        assert server_record["sender"] == "localhost"
    finally:
        server.shutdown()


def test_remote_client_records_refusal_as_not_submitted(tmp_path, printer, monkeypatch):
    service = make_service(tmp_path, hour=23, minute=35)
    server = print_server.ThreadingHTTPServer(("127.0.0.1", 0), print_server.make_handler(service))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"127.0.0.1:{server.server_address[1]}"
    try:
        job = tmp_path / "refused_job"
        monkeypatch.setattr(sys, "argv", ["netumscan-print", "--printer", address, "--text", "Hello",
                                          "--submit", "--output-directory", str(job)])
        with pytest.raises(RuntimeError, match="Quiet hours"):
            print_receipt.main()
        assert json.loads((job / "receipt.json").read_text())["state"] == "not_submitted"
        assert printer.writes == []
    finally:
        server.shutdown()


def test_unreachable_server_is_not_submitted(tmp_path, monkeypatch):
    job = tmp_path / "unreachable_job"
    monkeypatch.setattr(sys, "argv", ["netumscan-print", "--printer", "127.0.0.1:9", "--text", "Hello",
                                      "--submit", "--output-directory", str(job)])
    with pytest.raises(RuntimeError, match="unreachable"):
        print_receipt.main()
    assert json.loads((job / "receipt.json").read_text())["state"] == "not_submitted"


def test_phone_page_is_served_but_printing_still_checks_the_sender(tmp_path):
    import urllib.error
    import urllib.request
    service = make_service(tmp_path, senders={})  # not even loopback may print
    server = print_server.ThreadingHTTPServer(("127.0.0.1", 0), print_server.make_handler(service))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/") as response:
            assert response.headers["Content-Type"].startswith("text/html")
            assert "script-src 'self'" in response.headers["Content-Security-Policy"]
            page = response.read().decode()
        assert '<script src="/app.js">' in page
        for path, kind in (("/app.js", "text/javascript"), ("/app.css", "text/css"),
                           ("/manifest.webmanifest", "application/manifest+json"), ("/apple-touch-icon.png", "image/png")):
            with urllib.request.urlopen(base + path) as response:
                assert response.headers["Content-Type"].startswith(kind) and response.read()
        for path, code in (("/v1/status", 403), ("/print_server.py", 403), ("/web/../print_server.py", 403)):
            with pytest.raises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(base + path)
            assert error.value.code == code
            assert error.value.headers["Cache-Control"] == "no-store"
    finally:
        server.shutdown()


def test_handheld_sender_may_print_during_quiet_hours(tmp_path, printer):
    service = make_service(tmp_path, hour=23, minute=35, senders={"rs-macbook-pro": {},
                                                                  "iphone-15-pro": {"observe_quiet_hours": False}})
    body = png(tmp_path).read_bytes()
    refused, _ = submit(service, "job-0000000c", body, sender="rs-macbook-pro")
    printed, _ = submit(service, "job-0000000d", body, sender="iphone-15-pro")
    assert (refused["state"], refused["reason"]) == ("refused", "quiet_hours")
    assert printed["state"] == "usb_transfer_complete"
    assert service.status("rs-macbook-pro")["quiet_hours"]["active"] is True
    phone = service.status("iphone-15-pro")
    assert phone["quiet_hours"]["active"] is False and phone["accepting_jobs"] is True
