"""The extraction replay must not treat lifecycle writes or repeated revisions as votes."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from evaluate_preferences import extract_proposals, observed_events, predict, read_packets, timestamp


def observation(series, outcome, *, domain="research"):
    return {"at": "2026-12-01T00:00:00+00:00", "kind": "delivery", "version": series,
            "series": series, "domain": domain, "decision": True, "label": outcome}


def test_revisions_do_not_supply_independent_support():
    training = [observation("series-one", "later"), observation("series-one", "later")]
    test = [observation("series-two", "accepted")]
    row, = predict(training, test)
    assert row["scoped"] is None
    assert row["scoped_votes"] == {"later": 1}
    training.append(observation("series-three", "later"))
    row, = predict(training, test)
    assert row["scoped"] == "later"
    assert predict(training, [observation("series-four", "later", domain=None)])[0]["scoped"] is None


def test_proposals_require_observed_words_and_a_contemporaneous_version(tmp_path):
    def save(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))

    version = "a" * 64
    received = "2026-12-02T12:00:00Z"
    observed = "2026-12-02T12:08:00Z"
    until = timestamp("2026-12-03T00:00:00Z")
    save(tmp_path / "deliveries" / version / "delivery.json", {
        "id": version, "received_at": received, "title": "Review", "domain": "meta"})
    history = [{"action": "absorb", "version": version, "at": "2026-12-02T12:01:00Z",
                "note": "Resolved automatically."},
               {"action": "later", "version": version, "at": observed,
                "note": "Revisit after this visit."}]
    save(tmp_path / "delivery-state" / f"{version}.json", {"history": history})
    usage = {"type": "response", "action": "later", "item_kind": "delivery", "item": version}
    path = tmp_path / "usage/2026-12.jsonl"
    path.parent.mkdir()
    # The first click predates the retained version, the last is outside the frozen interval.
    path.write_text("\n".join(json.dumps({**usage, "at": at}) for at in (
        "2026-12-01T10:00:00Z", observed, "2026-12-04T10:00:00Z")))
    packets = read_packets(tmp_path, until)
    events, audit, _ = observed_events(tmp_path, packets, until)
    assert len(events) == 1
    assert audit["state_only_by_outcome"] == {"absorbed": 1}
    assert audit["counts"]["missing_contemporaneous_packet"] == 1
    candidate, = extract_proposals(tmp_path, until)["preferences"]
    assert candidate["preference"] == "Revisit after this visit."
    assert candidate["scope"] == {"kind": "domain", "key": "meta"}
    assert candidate["status"] == "proposed"
    assert candidate["evidence_refs"][0]["url"].endswith(f"?version={version}")
