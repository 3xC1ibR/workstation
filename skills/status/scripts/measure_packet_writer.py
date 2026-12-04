"""Read the retained Status ledger and print aggregate writer workload measurements.

Requires tiktoken (o200k_base). No packet text is exported. The reconstructed
writer inputs and outputs are size proxies, not historical API token usage.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import json
from math import ceil
from pathlib import Path
from statistics import mean

import tiktoken

from compose_packet import EDITORIAL, writer_request
from delivery_store import DOCUMENT_FIELDS, series_identity
from report_checks import check_delivery_gates, check_report_gates
from status_store import operation_identity
from triage_metadata import derive_spine


def count_tokens(encoding, value):
    serialized = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return len(encoding.encode_ordinary(serialized))


def distribution(values):
    ordered = sorted(values)
    if not ordered:
        return {}
    return {"mean": round(mean(ordered), 2), "p50": ordered[ceil(len(ordered) * .5) - 1],
            "p90": ordered[ceil(len(ordered) * .9) - 1], "max": ordered[-1], "total": sum(ordered)}


def defect_class(message):
    # Prefixes come directly from the existing checker. Never export interpolated
    # packet text, identifiers or prices as grouping labels.
    for prefix, name in (
        ("title has", "title length"), ("summary has", "summary length"), ("summary packs", "summary density"),
        ("spine.", "spine clarity or length"), ("prose contains", "raw identifier"),
        ("delivery header contains", "raw identifier"), ("possible missing", "possible missing amount"),
        ("decision option", "duplicate alternative"), ("decision has no", "missing recommendation"),
        ("delivery asks", "missing reversibility or confidence"), ("decisions[", "decision metadata"),
        ("needs_you asks", "decision in action list"), ("no changes", "missing change summary"),
        ("neither decisions", "next action unclear"), ("no state", "missing state"),
        ("prose mentions", "dated prose"), ("metric '", "metric representation"),
        ("document contains chat", "obsolete reply instruction"),
        ("document contains unlinked", "unlinked path"), ("document cites raw", "raw commit reference"),
        ("document cites file", "file-size detail"), ("document heading", "repeated introduction"),
        ("document places", "options precede explanation"), ("section '", "section structure"),
        ("notice '", "notice length"), ("a notice lists", "action placement"),
        ("delivery header references", "opaque label"), ("recommended_default or", "unexplained target")
    ):
        if message.startswith(prefix):
            return name
    return "other checker finding"


def packet_rows(root, cutoff, encoding):
    for kind, directory, filename in (("report", "reports", "report.json"),
                                      ("delivery", "deliveries", "delivery.json")):
        for record in sorted((root / directory).glob("*/" + filename)):
            raw = record.read_bytes()
            stored = json.loads(raw)
            if kind == "report":
                manifest = json.loads(record.with_name("manifest.json").read_text())
                document = stored
                series = operation_identity(manifest)
                body = ""
            else:
                manifest = stored
                document = {k: v for k, v in stored.items() if k in DOCUMENT_FIELDS and v is not None}
                series = series_identity(manifest)
                body_path = record.with_name("document.md")
                body = body_path.read_text() if body_path.is_file() else ""
            received = datetime.fromisoformat(manifest["received_at"].replace("Z", "+00:00"))
            if received > cutoff:
                continue
            if kind == "report":
                blocking, advisory = check_report_gates(document, operation=True)
            else:
                blocking, advisory = check_delivery_gates(document, body)
            # Counterfactual for attribution only. Replace the writable header and
            # replay the same blocking gates against all producer-owned content.
            neutral = {**document, "title": "Status", "summary": "Work updated.",
                       "spine": {"what": "Work updated.", "why": "Review the supporting evidence."}}
            if kind == "report":
                fixed_blocking, _ = check_report_gates(neutral, operation=True)
            else:
                fixed_blocking, _ = check_delivery_gates(neutral, body)
            stored_header = {k: document[k] for k in ("title", "summary", "spine") if k in document}
            source = f"/{directory}/{manifest['id']}"
            facts = {"kind": kind, "fields": {k: v for k, v in document.items() if k not in EDITORIAL},
                     "observations": [{"id": "record", "statement": document["summary"], "source": source}]}
            if body:
                facts["body"] = body
            packet_spine = document.get("spine") or derive_spine(document, kind="operation" if kind == "report"
                                                                else "delivery", document=document)
            if packet_spine.get("call"):
                facts["call"] = packet_spine["call"]
            header = {"title": document["title"], "summary": document["summary"],
                      "spine": packet_spine, "evidence_ids": ["record"]}
            yield {"kind": kind, "series": series, "received": received, "explicit_spine": bool(document.get("spine")),
                   "producer_blocking": bool(fixed_blocking),
                   "stored_header_tokens": count_tokens(encoding, stored_header),
                   "retained_bytes": len(raw) + len(body.encode()), "input_tokens": count_tokens(
                       encoding, writer_request(facts, [])), "output_tokens": count_tokens(encoding, header),
                   "full_output_tokens": count_tokens(encoding, {"packet": document, "body": body}),
                   "blocking": sorted({defect_class(v) for v in blocking}),
                   "advisory": sorted({defect_class(v) for v in advisory})}


def summarize(rows):
    families = defaultdict(list)
    for row in rows:
        families[row["series"]].append(row)
    versions = [len(group) for group in families.values()]
    summary = {"versions": len(rows), "series": len(versions),
               "additional_versions": sum(versions) - len(versions),
               "series_with_revisions": sum(n > 1 for n in versions),
               "max_versions_per_series": max(versions, default=0),
               "explicit_spine": sum(row["explicit_spine"] for row in rows)}
    summary["versions_with_producer_blockers"] = sum(row["producer_blocking"] for row in rows)
    for severity in ("blocking", "advisory"):
        summary[severity] = {"affected_versions": sum(bool(row[severity]) for row in rows),
                             "versions_by_class": Counter(issue for row in rows for issue in row[severity])}
    for field in ("retained_bytes", "stored_header_tokens", "input_tokens", "output_tokens", "full_output_tokens"):
        summary[field] = distribution([r[field] for r in rows])
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inbox", type=Path, default=Path.home() / ".local/state/agent-status/inbox")
    parser.add_argument("--as-of", required=True, help="UTC ISO timestamp, e.g. 2026-12-04T14:11:00+00:00")
    args = parser.parse_args()
    cutoff = datetime.fromisoformat(args.as_of.replace("Z", "+00:00"))
    if cutoff.utcoffset() is None:
        parser.error("--as-of requires a timezone")
    rows = list(packet_rows(args.inbox, cutoff, tiktoken.get_encoding("o200k_base")))
    if not rows:
        parser.error("no retained versions up to cutoff")
    end = cutoff.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    output = {"as_of": cutoff.isoformat(), "first_receipt": min(r["received"] for r in rows).isoformat(),
              "last_receipt": max(r["received"] for r in rows).isoformat(),
              "tokenizer": "tiktoken o200k_base", "complete_windows_end_exclusive": end.isoformat()}
    for label, dataset in (("all", rows), ("last_7_complete_days", [
        r for r in rows if end - timedelta(days=7) <= r["received"] < end]), ("last_30_complete_days", [
        r for r in rows if end - timedelta(days=30) <= r["received"] < end])):
        output[label] = {k: summarize([r for r in dataset if r["kind"] == k]) for k in ("report", "delivery")}
        output[label]["combined"] = summarize(dataset)
    print(json.dumps(output, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
