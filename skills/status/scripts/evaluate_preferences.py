#!/usr/bin/env python3
"""Replay reviewed Status dispositions against only information available at the time.

Writes a JSON evaluation to stdout. Neither the inbox nor the preferences store is
modified. The sample consists of observed triage clicks, not every published item.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import json
import os

from delivery_store import series_identity
from read_preferences import validate_record
from status_store import operation_identity
from triage_metadata import DOMAINS, TRIAGE_TYPES

DISPOSITIONS = dict(accept="accepted", answer="answered", absorb="absorbed",
                    later="later", snooze="snoozed", dismiss="dismissed", hold="waiting")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def timestamp(value):
    date = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if date.tzinfo is None:
        raise ValueError("A timestamp must include its timezone.")
    return date.astimezone(timezone.utc)


def read_packets(root, until):
    packets = {}
    for kind, pattern in (("operation", "reports/*/manifest.json"),
                          ("delivery", "deliveries/*/delivery.json")):
        for path in sorted(root.glob(pattern)):
            manifest = load(path)
            received = timestamp(manifest["received_at"])
            if received >= until:
                continue
            if kind == "delivery":
                series = series_identity(manifest)
                decision = bool(manifest.get("decision"))
            else:
                series = operation_identity(manifest)
                document = path.with_name("report.json")
                decision = bool(document.exists() and load(document).get("decisions"))
            packets[kind, manifest["id"]] = {
                "series": series, "domain": manifest.get("domain"),
                "decision": decision, "received": received, "title": manifest["title"],
                "project": manifest.get("key") or manifest.get("origin", {}).get("operation"),
            }
    return packets


def read_state(root, until):
    """Combine retained history, latest snapshots and legacy dismissal flags."""
    facts = {}
    counts = Counter()
    notes, choices = set(), set()

    def add(kind, version, at, outcome, record):
        if outcome not in TRIAGE_TYPES or timestamp(at) >= until:
            return
        key = kind, version, timestamp(at), outcome
        facts[key] = record
        if record.get("note"):
            notes.add(key)
        if record.get("choice") and record["choice"] != "recommended_default":
            choices.add(key)

    for path in sorted(root.glob("delivery-state/*.json")):
        state = load(path)
        counts["delivery_state_files"] += 1
        for event in state["history"]:
            if timestamp(event["at"]) >= until:
                continue
            counts["delivery_history_rows"] += 1
            add("delivery", event.get("version") or path.stem, event["at"],
                DISPOSITIONS.get(event["action"]), event)
        if response := state.get("response"):
            add("delivery", response.get("version") or path.stem, response["at"],
                response["type"], response)
    for path in sorted(root.glob("operation-triage/*.json")):
        record = load(path)
        counts["operation_state_files"] += 1
        add("operation", record["version"], record["at"], record["type"], record)
    for path in sorted(root.glob("dismissed/*.json")):
        record = load(path)
        counts["legacy_dismissal_files"] += 1
        add("operation", path.stem, record["dismissed_at"], "dismissed", record)
    counts.update({"distinct_nonempty_notes": len(notes),
                   "nondefault_choices": len(choices), "distinct_state_dispositions": len(facts)})
    return facts, counts


def observed_events(root, packets, until):
    state, counts = read_state(root, until)
    responses, annotations, ask_outcomes = [], [], Counter()
    state_index = defaultdict(list)
    for key in state:
        kind, version, at, label = key
        state_index[kind, version, label].append(key)
    matched_state = set()
    explicit = []
    for path in sorted(root.glob("usage/*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            event = json.loads(line)
            at = timestamp(event["at"])
            if at >= until:
                continue
            counts["usage_rows"] += 1
            if event["type"] == "ask_resolution":
                ask_outcomes[event["action"]] += 1
            if event["type"] == "item_message":
                annotations.append({"at": at.isoformat(), "version": event["item"], "action": event["action"]})
            label = DISPOSITIONS.get(event["action"])
            if event["type"] != "response" or not label:
                continue
            kind, version = event["item_kind"], event["item"]
            packet = packets.get((kind, version))
            if not packet or packet["received"] > at:
                counts["missing_contemporaneous_packet"] += 1
                continue
            # Status writes state and then logs the response in the same request.
            matches = [key for key in state_index[kind, version, label]
                       if key not in matched_state and abs((at - key[2]).total_seconds()) <= 2]
            if matches:
                key = min(matches, key=lambda key: abs((at - key[2]).total_seconds()))
                matched_state.add(key)
                record = state[key]
                choice = record.get("choice")
                words = [choice] if choice and choice != "recommended_default" else []
                if record.get("note"):
                    words.append(record["note"])
                if words:
                    explicit.append((kind, version, at.isoformat(), words))
            responses.append({"at": at.isoformat(), "kind": kind, "version": version, "label": label,
                              **{k: packet[k] for k in ("series", "domain", "decision")}})
    responses.sort(key=lambda event: (event["at"], event["version"]))
    counts["matched_state_dispositions"] = len(matched_state)
    counts["document_state_files"] = sum(1 for path in root.glob("document-state/*.json")
                                         if timestamp(load(path)["saved_at"]) < until)
    state_only = Counter(key[3] for key in state if key not in matched_state)
    audit = {"counts": dict(counts), "state_only_by_outcome": dict(state_only),
             "ask_resolutions": dict(ask_outcomes), "annotations": annotations}
    return responses, audit, explicit


def majority(labels):
    if not labels:
        return None
    # Ties have a stable outcome in the naive baselines.
    return min(labels, key=lambda label: (-labels[label], label))


def scoped_predictions(train):
    """One most recent vote per distinct series, to avoid counting revisions as repeated support."""
    groups = defaultdict(dict)
    for e in train:
        if e["domain"]:
            groups[e["domain"], e["kind"], e["decision"]][e["series"]] = e["label"]
    return {key: Counter(votes.values()) for key, votes in groups.items()}


def predict(train, test, minimum_support=2):
    global_counts = Counter(e["label"] for e in train)
    domains = defaultdict(Counter)
    for e in train:
        domains[e["domain"]][e["label"]] += 1
    scoped = scoped_predictions(train)
    rows = []
    for e in test:
        votes = scoped.get((e["domain"], e["kind"], e["decision"]), Counter())
        best = majority(votes)
        support = sum(votes.values())
        scoped_label = best if support >= minimum_support and votes[best] * 3 >= support * 2 else None
        rows.append({**e, "global": majority(global_counts),
                     "domain_only": majority(domains[e["domain"]]) or majority(global_counts),
                     "scoped": scoped_label, "scoped_votes": dict(votes)})
    return rows


def score(rows, method):
    predictions = [r for r in rows if r[method] is not None]
    correct = sum(r[method] == r["label"] for r in predictions)
    false_deferrals = sum(r[method] in {"later", "snoozed"} and r["label"] not in {"later", "snoozed"}
                          for r in predictions)
    return {"total": len(rows), "attempts": len(predictions), "correct": correct,
            "wrong": len(predictions) - correct, "abstentions": len(rows) - len(predictions),
            "false_deferrals": false_deferrals}


def evaluate(root, cutoff, until):
    if cutoff >= until:
        raise ValueError("The training cutoff must precede the census end.")
    packets = read_packets(root, until)
    events, audit, explicit = observed_events(root, packets, until)
    train = [e for e in events if timestamp(e["at"]) < cutoff]
    test = [e for e in events if timestamp(e["at"]) >= cutoff]
    if not train or not test:
        raise ValueError("Both sides of the time split need at least one observed disposition.")
    rows = predict(train, test)
    seen_series = {e["series"] for e in train}
    def score_all(data):
        return {method: score(data, method) for method in ("global", "domain_only", "scoped")}
    earlier = [packets[kind, version] for kind, version, at, words in explicit
               if timestamp(at) < cutoff and (packets[kind, version]["project"]
                                              or packets[kind, version]["domain"] in DOMAINS)]
    test_packets = [packets[e["kind"], e["version"]] for e in test]
    frequencies = {key: Counter(packet[key] for packet in test_packets)
                   for key in ("project", "domain", "series")}
    scope_exposures = 0
    for source in earlier:
        field = "project" if source["project"] else "domain"
        scope_exposures += frequencies[field][source[field]]
    exposure = {
        "earlier_explicit_decisions": len(earlier),
        "global_instruction_exposures": len(earlier) * len(test),
        "scope_only_exposures": scope_exposures,
        "same_decision_series_exposures": sum(frequencies["series"][source["series"]] for source in earlier),
    }
    audit["packet_versions"] = dict(Counter(kind for kind, version in packets))
    return {"cutoff": cutoff.isoformat(), "until": until.isoformat(), "audit": audit,
            "train_labels": dict(Counter(e["label"] for e in train)),
            "test_labels": dict(Counter(e["label"] for e in test)),
            "scores": score_all(rows), "same_covered_rows": score_all([e for e in rows if e["scoped"]]),
            "new_series_scores": score_all([e for e in rows if e["series"] not in seen_series]),
            "stricter_support": score(predict(train, test, 3), "scoped"), "scope_transfer": exposure,
            "predictions": rows}


def packet_reference(kind, version, series, label):
    url = f"/reports/{version}" if kind == "operation" else f"/deliveries/{series}?version={version}"
    return {"url": url, "label": label}


def extract_proposals(root, until):
    """Extract chosen alternatives and response notes with the original decision intact.

    A click on the default alone supplies no instruction text. Do not translate a
    retrospective decision into a standing permission. These are drafts for review.
    """
    packets = read_packets(root, until)
    events, _, explicit = observed_events(root, packets, until)
    event_index = {(e["kind"], e["version"], e["at"]): e for e in events}
    latest_outcomes = defaultdict(dict)
    for e in events:
        latest_outcomes[e["kind"], e["series"]][e["label"]] = e
    proposals = []
    for kind, version, at, words in explicit:
        packet = packets[kind, version]
        if packet["project"]:
            scope = {"kind": "project", "key": packet["project"]}
        elif packet["domain"] in DOMAINS:
            scope = {"kind": "domain", "key": packet["domain"]}
        else:
            continue
        source = event_index[kind, version, at]
        refs = [packet_reference(kind, version, packet["series"], f'{at[:10]} · {source["label"]}')]
        counters = []
        contrasts = [e for label, e in latest_outcomes[kind, packet["series"]].items()
                     if label != source["label"]]
        if contrasts:
            other = max(contrasts, key=lambda e: e["at"])
            counters.append(f'Another review in this series was marked {other["label"]} on {other["at"][:10]}.')
            counter = packet_reference(kind, other["version"], packet["series"],
                                       f'{other["at"][:10]} · {other["label"]}')
            refs.append({**counter, "role": "counterevidence"})
        identity = hashlib.sha256(f"{version} {at}".encode()).hexdigest()[:16]
        proposal = {
            "id": f"decision-{identity}", "scope": scope, "status": "proposed",
            "condition": f'When revisiting the {at[:10]} decision on “{packet["title"]}”.',
            "preference": " ".join(words), "evidence_refs": refs, "counterevidence": counters,
        }
        try:
            validate_record(proposal)
        except ValueError:
            # Preserve complete wording. An overlong or unscoped source needs manual selection.
            continue
        proposals.append(proposal)
    return {"version": 1, "revision": 0, "preferences": proposals}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inbox", type=Path, default=Path(os.environ.get(
        "AGENT_STATUS_INBOX", Path.home() / ".local/state/agent-status/inbox")))
    parser.add_argument("--cutoff", type=timestamp, help="First instant of holdout, with timezone")
    parser.add_argument("--until", required=True, type=timestamp, help="Exclusive end, with timezone")
    parser.add_argument("--proposals", action="store_true", help="Export decision-specific drafts for review")
    args = parser.parse_args()
    if args.proposals:
        result = extract_proposals(args.inbox, args.until)
    elif args.cutoff:
        result = evaluate(args.inbox, args.cutoff, args.until)
    else:
        parser.error("A replay requires --cutoff.")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
