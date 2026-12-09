"""Scoped authoring, concurrent revisions, evidence validation and review workflows."""
from contextlib import contextmanager
import http.client
import json
from pathlib import Path
import subprocess
import sys
import threading

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from delivery_store import publish
from read_preferences import active_preferences, change_preference, read_store
from ribbon_field_asks import AskReader
from status_server import make_server
from status_store import StatusError


def fields(kind="global", key="", instruction="Use weekly totals."):
    return {"scope": {"kind": kind, "key": key}, "condition": "When reporting usage.", "preference": instruction}


def proposal(identifier):
    return {**fields(), "status": "proposed", "id": identifier,
            "evidence_refs": [{"label": "Review <em>note</em>", "url": "https://example.org/review"}],
            "counterevidence": ["An earlier report used daily totals."]}


@contextmanager
def server(root):
    asks = AskReader(lambda: {"available": True, "asks": [], "reason": None})
    with make_server(root / "inbox", 0, preferences_file=root / "preferences.json", ask_reader=asks,
                     public_url="https://status.example/status") as service:
        thread = threading.Thread(target=service.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        thread.start()
        try:
            yield service.server_port
        finally:
            service.shutdown()
            thread.join()


def api(port, route="/api/preferences", body=None, headers=None):
    con = http.client.HTTPConnection("127.0.0.1", port)
    try:
        con.request("GET" if body is None else "POST", route, body=json.dumps(body) if body is not None else None,
                    headers=headers or {})
        response = con.getresponse()
        return response.status, json.loads(response.read())
    finally:
        con.close()


def test_revision_round_trip_and_persistence(tmp_path):
    with server(tmp_path) as port:
        token = api(port, "/api/config")[1]["token"]
        headers = {"Origin": f"http://127.0.0.1:{port}", "X-Status-Token": token, "Content-Type": "application/json"}
        body = {"action": "add", "revision": 0, "fields": fields()}
        assert api(port, body=body)[0] == 403
        status, data = api(port, body=body, headers=headers)
        assert status == 200 and data["revision"] == 1
        assert api(port, body=body, headers=headers)[0] == 409
        identifier = data["preferences"][0]["id"]
        changed = {"action": "edit", "revision": 1, "id": identifier, "fields": fields("domain", "meta")}
        assert api(port, body=changed, headers=headers)[1]["revision"] == 2
    with server(tmp_path) as port:
        state = api(port)[1]
        assert state["preferences"][0]["scope"] == {"kind": "domain", "key": "meta"}
        assert state["revision"] == 2
        publish({"title": "Snapshot", "summary": "Counts were recorded."}, workspace="/project-one",
                key="usage-log", root=tmp_path / "inbox")
        scopes = api(port, "/status/api/preference-scopes", headers={"Host": "status.example"})[1]
        assert scopes["projects"] == ["project-one", "usage-log"]


def test_cli_scope_and_profile_precedence(tmp_path):
    path = tmp_path / "preferences.json"
    path.write_text(json.dumps({"version": 1, "revision": 0, "preferences": [proposal("candidate")]}))
    for revision, (kind, key) in enumerate([("project", "ledger"), ("domain", "infra"), ("global", "")]):
        change_preference(path, {"action": "add", "revision": revision, "fields": fields(kind, key)})
    profile = tmp_path / ".status"
    (profile / "agents").mkdir(parents=True)
    for name in ("default.md", "agents/editor.md", "agents/unrelated.md"):
        (profile / name).write_text("# Questions")
    result = json.loads(subprocess.check_output([sys.executable, str(SCRIPTS / "read_preferences.py"),
                        "--preferences", str(path), "--domain", "infra", "--project", "ledger",
                        "--workspace", str(tmp_path), "--agent", "editor"]))
    assert [r["scope"]["kind"] for r in result["preferences"]] == ["global", "domain", "project"]
    assert result["profiles"] == [str(profile / "default.md"), str(profile / "agents/editor.md")]
    assert active_preferences(path, "meta", "other") == [fields()]


@pytest.mark.parametrize("url", ["file:///private/example", "//example.org/path", "/unknown", "data:text/plain,example"])
def test_unusable_evidence_leaves_store_intact(tmp_path, url):
    path = tmp_path / "preferences.json"
    candidate = proposal("invalid-link")
    candidate["evidence_refs"][0]["url"] = url
    path.write_text(json.dumps({"version": 1, "revision": 0, "preferences": [candidate]}))
    previous = path.read_bytes()
    with pytest.raises(StatusError):
        change_preference(path, {"action": "accept", "id": "invalid-link", "revision": 0})
    assert path.read_bytes() == previous


@pytest.mark.parametrize("width,scheme", [(390, "dark"), (1280, "light")])
def test_browser_preference_review(tmp_path, width, scheme):
    playwright = pytest.importorskip("playwright.sync_api")
    expect = playwright.expect
    path = tmp_path / "preferences.json"
    path.write_text(json.dumps({"version": 1, "revision": 0, "preferences":
                                [proposal("one"), proposal("two"), proposal("three")]}))
    with server(tmp_path) as port, playwright.sync_playwright() as driver, driver.chromium.launch() as browser:
        page = browser.new_page(viewport={"width": width, "height": 844}, color_scheme=scheme)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"http://127.0.0.1:{port}/")
        page.get_by_role("link", name="Preferences").click()
        active = page.get_by_role("region", name="Active preferences")
        proposed = page.get_by_role("region", name="Proposed preferences")
        proposed.locator("summary").first.click()
        expect(page.get_by_role("link", name="Review <em>note</em>")).to_be_visible()
        assert proposed.locator("em").count() == 0
        proposed.get_by_role("button", name="Accept", exact=True).first.click()
        expect(active.locator("article")).to_have_count(1)
        proposed.get_by_role("button", name="Edit & accept").first.click()
        page.get_by_label("Instruction", exact=True).fill("Preserve <b>source labels</b>.")
        page.get_by_role("button", name="Save & accept").click()
        expect(active.get_by_role("heading", name="Preserve <b>source labels</b>.")).to_be_visible()
        assert active.locator("b").count() == 0
        proposed.get_by_role("button", name="Dismiss").click()
        expect(proposed.get_by_text("No proposals to review.")).to_be_visible()
        page.get_by_role("button", name="Add preference").click()
        page.get_by_role("combobox", name="Scope", exact=True).select_option("project")
        page.get_by_label("Project or operation key").fill("usage-log")
        page.get_by_label("Instruction", exact=True).fill("Show units.")
        page.get_by_role("button", name="Save", exact=True).click()
        expect(active.get_by_text("Project · usage-log")).to_be_visible()
        active.get_by_role("button", name="Edit", exact=True).last.click()
        page.get_by_label("When this applies").fill("For weekly rollups.")
        page.get_by_role("button", name="Save", exact=True).click()
        expect(active.get_by_text("For weekly rollups.")).to_be_visible()
        page.on("dialog", lambda dialog: dialog.accept())
        active.get_by_role("button", name="Delete").last.click()
        expect(active.locator("article")).to_have_count(2)
        page.reload()
        expect(active.locator("article")).to_have_count(2)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors
        records = read_store(path)["preferences"]
        assert [r["status"] for r in records] == ["active", "active", "dismissed"]
        assert records[1]["evidence_refs"] == proposal("two")["evidence_refs"]



def test_import_preserves_user_decisions_and_conditions(tmp_path):
    from import_preference_proposals import import_proposals
    path, fixture = tmp_path / "preferences.json", tmp_path / "proposals.json"
    candidates = [proposal("a"), proposal("b"), proposal("c")]
    candidates[1]["evidence_refs"].append({"role": "counterevidence", "label": "Exception",
                                        "url": "https://example.org/exception"})
    fixture.write_text(json.dumps({"version": 1, "revision": 0, "preferences": candidates}))
    assert import_proposals(fixture, path)["added"] == 3
    revised = fields("project", "weekly", "Show weekly totals.")
    change_preference(path, {"action": "accept", "id": "a", "revision": 1, "fields": revised})
    change_preference(path, {"action": "dismiss", "id": "b", "revision": 2})
    assert import_proposals(fixture, path) == {"added": 0, "existing": 3, "revision": 3}
    assert active_preferences(path, project="finance", operation="weekly") == [revised]
    change_preference(path, {"action": "delete", "id": "a", "revision": 3})
    assert import_proposals(fixture, path)["added"] == 0
    assert not active_preferences(path, operation="weekly")


def test_inferred_preferences_stay_proposals_until_the_owner_accepts(tmp_path):
    """No import, edit or field payload can activate an inferred instruction; only Accept does."""
    from import_preference_proposals import import_proposals
    path, fixture = tmp_path / "preferences.json", tmp_path / "proposals.json"
    activated = {**proposal("forced"), "status": "active"}
    fixture.write_text(json.dumps({"version": 1, "revision": 0, "preferences": [proposal("p"), activated]}))
    with pytest.raises(ValueError, match="Only proposed"):
        import_proposals(fixture, path)
    fixture.write_text(json.dumps({"version": 1, "revision": 0, "preferences": [proposal("p")]}))
    import_proposals(fixture, path)
    assert active_preferences(path) == []
    with pytest.raises(ValueError, match="requires an active"):
        change_preference(path, {"action": "edit", "id": "p", "revision": 1, "fields": fields()})
    with pytest.raises(ValueError):
        change_preference(path, {"action": "edit", "id": "p", "revision": 1,
                                 "fields": {**fields(), "status": "active"}})
    assert read_store(path)["preferences"][0]["status"] == "proposed" and active_preferences(path) == []
    change_preference(path, {"action": "accept", "id": "p", "revision": 1})
    assert active_preferences(path) == [fields()]
