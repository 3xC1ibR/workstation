"""Exercise the offline writer boundary with the same schema and gates as Status."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from compose_packet import compose


@pytest.fixture
def facts():
    return {"kind": "report", "project": "release", "fields": {
        "subject": "Release review", "generated_at": "2026-12-04T12:00:00+00:00",
        "sources": [{"label": "Staging receipt", "location": "/receipts/staging"}]},
        "observations": [{"id": "test", "statement": "The staging suite passed. Production awaits owner review.",
                          "source": "/receipts/staging"}]}


@pytest.fixture
def draft():
    return {"title": "Release review", "summary": "Staging checks passed.",
            "spine": {"what": "Staging checks passed.", "why": "Production awaits owner review."},
            "evidence_ids": ["test"]}


def test_repairs_gate_with_same_evidence_and_conditional_preferences(facts, draft):
    preferences = [{"scope": {"kind": "project", "key": "release"}, "condition": "During release review",
                    "preference": "Lead with staging results."}]
    original = deepcopy(facts)
    def writer(request):
        assert request["active_preferences"] == preferences
        assert request["facts"] == original
        request["facts"]["fields"].clear()
        if "repair" not in request:
            return {**draft, "title": "release " * 15}
        assert "title has 15 words" in request["repair"]["blocking"][0]
        return draft

    result = compose(facts, preferences, writer)
    assert result["status"] == "draft"
    assert result["packet"]["sources"] == original["fields"]["sources"]
    assert facts == original
    assert len(result["attempts"]) == 2


@pytest.mark.parametrize("change", [
    {"confidence": "high"}, {"evidence_ids": ["missing"]}, {"spine": None},
    {"evidence_ids": []}, {"summary": "word " * 76},
])
def test_invalid_draft_exhausts_budget_without_returning_packet(facts, draft, change):
    result = compose(facts, [], lambda _: {**draft, **change})
    assert len(result["attempts"]) == 2
    assert result["status"] == "blocked"
    assert "packet" not in result


def test_delivery_requires_decision_facts_from_producer(facts, draft):
    facts.update(kind="delivery", fields={"decision": {"question": "Which version?"}},
                 body="The originating team has not selected a version.")
    result = compose(facts, [], lambda _: draft)
    assert result["status"] == "blocked"
    assert any("recommended_default" in msg for msg in result["attempts"][0]["blocking"])
    facts["fields"] = {}
    result = compose(facts, [], lambda _: draft)
    assert result["status"] == "draft" and result["body"] == facts["body"]


def test_explicit_abstention_ends_attempts(facts):
    result = compose(facts, [], lambda _: {"abstain": "The evidence contains no rollout decision."})
    assert result["status"] == "abstained" and len(result["attempts"]) == 1


def test_missing_evidence_prevents_dispatch(facts):
    facts["observations"].clear()
    with pytest.raises(ValueError, match="observation"):
        compose(facts, [], lambda _: pytest.fail("writer should not run"))


@pytest.mark.parametrize("producer_call,writer_call", [(None, "Delete the release."), ("Hold the release.", None)])
def test_cannot_invent_or_omit_the_producer_call(facts, draft, producer_call, writer_call):
    if producer_call:
        facts["call"] = producer_call
    if writer_call:
        draft["spine"]["call"] = writer_call
    result = compose(facts, [], lambda _: draft)
    assert result["status"] == "blocked"
    assert "preserve the producer call" in result["attempts"][0]["blocking"][0]


def test_mechanical_gate_can_pass_a_false_claim(facts, draft):
    draft["summary"] = "The staging suite failed."
    assert compose(facts, [], lambda _: draft)["status"] == "draft"


def test_cli_resolves_project_and_operation_preferences(tmp_path, facts):
    import json
    import subprocess
    from read_preferences import change_preference

    store = tmp_path / "preferences.json"
    for revision, key in enumerate(("release", "rollout-review", "unrelated")):
        change_preference(store, {"revision": revision, "action": "add", "fields": {
            "scope": {"kind": "project", "key": key}, "condition": "When applicable",
            "preference": "Show the result for " + key}})
    facts["operation"] = "rollout-review"
    path = tmp_path / "facts.json"
    path.write_text(json.dumps(facts))
    cli = Path(__file__).resolve().parents[1] / "scripts/compose_packet.py"
    proc = subprocess.run([sys.executable, str(cli), str(path), "--preferences", str(store), "--emit-request"],
                          check=True, capture_output=True, text=True)
    preferences = json.loads(proc.stdout)["active_preferences"]
    assert {p["scope"]["key"] for p in preferences} == {"release", "rollout-review"}
