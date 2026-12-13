"""Shared metadata schema, timing estimates, and the rules that place an item on the review page.

Used by both status reports (operations) and proactive deliveries so the review
page treats all work uniformly. Where an item appears is decided here, from what
the item asks and how the owner responded, never from words in its title.
Earlier records that omit optional fields remain valid.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import re

from report_blocks import document_plans, plan_counts

WORK_TYPES = {
    "staff_work": "Staff work",
    "prototype": "Prototype",
    "exploratory": "Exploratory",
    "standing": "Standing",
}
POSTURES = {
    "operation": "Operation",
    "brief": "Brief",
}
DOMAINS = {
    "income": "Income",
    "infra": "Infra",
    "research": "Research",
    "learning": "Learning",
    "life": "Life",
    "meta": "Meta",
}
IMPACT_LEVELS = {
    "high": ("High impact", "attention"),
    "medium": ("Medium impact", "quiet"),
    "low": ("Low impact", "quiet"),
}
TRIAGE_TYPES = {"accepted", "answered", "absorbed", "later", "snoozed", "dismissed", "waiting"}
# Why the owner closed an item without approving it. The reason is what a writer learns from.
CLOSE_REASONS = {
    "noted": "Noted",
    "handled": "Already handled",
    "unwanted": "Don't want this",
    "obsolete": "No longer relevant",
}
# Where an item stands on the review page. Exactly one applies to every item.
PLACES = ("needs_response", "unread_report", "ongoing", "with_agent", "not_now", "closed")
ONGOING_STATES = {"on_track", "at_risk", "off_track", "blocked", "paused"}
# A record from before "Not now" replaced "Later" returns to the queue this long after it was set aside.
LATER_RETURNS_AFTER = timedelta(days=7)
OPERATION_TRIAGE_ACTIONS = {"accept", "answer", "absorb", "later", "snooze", "dismiss", "hold", "reopen"}
DELIVERY_ACTIONS = {"read", "accept", "answer", "absorb", "later", "snooze", "dismiss", "discuss", "hold", "reopen"}
METADATA_FIELDS = {"posture", "work_type", "domain", "impact", "impact_note", "effort_minutes", "deadline"}
STRUCTURED_BRIEF_FIELDS = {"spine", "stats"}

WORDS_PER_MINUTE = 220

_DURATION_PART = re.compile(
    r"(?:<\s*)?(?:(\d+(?:\.\d+)?)\s*(?:[-–—to]+\s*(\d+(?:\.\d+)?)\s*)?)?"
    r"(?:(\d+(?:\.\d+)?)\s*)?"
    r"(hours?|hrs?|hr|h|minutes?|mins?|min|m|seconds?|secs?|sec|s)\b",
    re.IGNORECASE,
)
_RANGE_DURATION = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:[-–—]|to)\s*(\d+(?:\.\d+)?)\s*(hours?|hrs?|hr|h|minutes?|mins?|min|m|seconds?|secs?|sec|s)\b",
    re.IGNORECASE,
)
_SINGLE_DURATION = re.compile(
    r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|hr|h|minutes?|mins?|min|m|seconds?|secs?|sec|s)\b",
    re.IGNORECASE,
)


def parse_timestamp(value, location="timestamp"):
    """Parse a timezone-aware ISO 8601 timestamp."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{location} must be an ISO 8601 timestamp with a timezone")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError(f"{location} must be an ISO 8601 timestamp with a timezone") from error
    if parsed.utcoffset() is None:
        raise ValueError(f"{location} must include a timezone")
    return parsed


def validate_metadata(document, *, allow_effort_text=False):
    """Validate optional triage/classification metadata on a report or delivery."""
    if "posture" in document and document["posture"] not in POSTURES:
        raise ValueError(f"posture must be one of {sorted(POSTURES)}")
    if "work_type" in document and document["work_type"] not in WORK_TYPES:
        raise ValueError(f"work_type must be one of {sorted(WORK_TYPES)}")
    if "domain" in document and document["domain"] not in DOMAINS:
        raise ValueError(f"domain must be one of {sorted(DOMAINS)}")
    if "impact" in document and document["impact"] not in IMPACT_LEVELS:
        raise ValueError(f"impact must be one of {sorted(IMPACT_LEVELS)}")
    if "impact_note" in document:
        if "impact" not in document:
            raise ValueError("impact_note needs impact")
        note = document["impact_note"]
        if not isinstance(note, str) or not note.strip() or len(note) > 300:
            raise ValueError("impact_note must be nonempty text of at most 300 characters")
    if "effort_minutes" in document:
        minutes = document["effort_minutes"]
        if type(minutes) is not int or not 0 <= minutes <= 1440:
            raise ValueError("effort_minutes must be an integer from 0 to 1440")
    if allow_effort_text and "effort" in document:
        effort = document["effort"]
        if not isinstance(effort, str) or not effort.strip() or len(effort) > 80:
            raise ValueError("effort must be nonempty text of at most 80 characters")
    if "deadline" in document:
        parse_timestamp(document["deadline"], "deadline")
    validate_structured_brief(document)


def validate_structured_brief(document):
    """Validate optional structured spine ({what, why, call}) and compact stats ([{label, value}])."""
    if "spine" in document and document["spine"] is not None:
        spine = document["spine"]
        if not isinstance(spine, dict) or not {"what", "why"} <= spine.keys() or spine.keys() - {"what", "why", "call"}:
            raise ValueError("spine requires 'what' and 'why' and accepts optional 'call'")
        for key in ("what", "why"):
            val = spine.get(key)
            if not isinstance(val, str) or not val.strip() or len(val) > 400:
                raise ValueError(f"spine.{key} must be nonempty text of at most 400 characters")
        if "call" in spine and spine["call"] is not None:
            call = spine["call"]
            if not isinstance(call, str) or not call.strip() or len(call) > 400:
                raise ValueError("spine.call must be nonempty text of at most 400 characters")
    if "stats" in document and document["stats"] is not None:
        stats = document["stats"]
        if not isinstance(stats, list) or len(stats) > 6:
            raise ValueError("stats must be a list of at most 6 {label, value} items")
        for index, entry in enumerate(stats):
            if not isinstance(entry, dict) or set(entry.keys()) != {"label", "value"}:
                raise ValueError(f"stats[{index}] requires label and value")
            if not isinstance(entry["label"], str) or not entry["label"].strip() or len(entry["label"]) > 60:
                raise ValueError(f"stats[{index}].label must be nonempty text of at most 60 characters")
            if not isinstance(entry["value"], str) or not entry["value"].strip() or len(entry["value"]) > 80:
                raise ValueError(f"stats[{index}].value must be nonempty text of at most 80 characters")


_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9$\"'(])")


def extract_primary_decision(document):
    """Extract normalized clickable decision payload from an operation report document, if present."""
    if not isinstance(document, dict):
        return None
    decisions = document.get("decisions")
    if not isinstance(decisions, list) or not decisions:
        return None
    # The first decision this page takes the answer to. One that names a Ribbon Field ask is answered in that ask.
    first = next((entry for entry in decisions if not (isinstance(entry, dict) and entry.get("ask"))), None)
    if not isinstance(first, dict) or not first.get("question"):
        return None
    options = []
    for opt in first.get("options") or []:
        if not isinstance(opt, dict) or not opt.get("label"):
            continue
        options.append({
            "label": opt["label"],
            "recommended": bool(opt.get("recommended")),
            "summary": opt.get("summary"),
            "upside": opt.get("upside"),
            "downside": opt.get("downside"),
        })
    return {
        "question": first["question"],
        "recommendation": first.get("recommendation"),
        "why": first.get("why"),
        "reversibility": first.get("reversibility"),
        "reversibility_note": first.get("reversibility_note"),
        "confidence": first.get("confidence"),
        "confidence_basis": first.get("confidence_basis"),
        "if_wrong": first.get("if_wrong"),
        "options": options,
    }


def extract_surprisal_diff(document, previous_document=None):
    """Extract concise changes and metric deltas for multi-version items (05 · Surprisal Diff)."""
    if not isinstance(document, dict):
        return None
    changes = []
    for item in document.get("changes") or []:
        if isinstance(item, dict) and item.get("text"):
            changes.append({"text": item["text"], "direction": item.get("direction", "neutral")})
    metric_deltas = []
    if isinstance(previous_document, dict):
        prev_by_label = {
            m.get("label"): m.get("value")
            for m in (previous_document.get("metrics") or [])
            if isinstance(m, dict) and m.get("label")
        }
        for m in (document.get("metrics") or [])[:8]:
            if not isinstance(m, dict) or not m.get("label"):
                continue
            label, val = m["label"], str(m.get("value") or "")
            prev_val = prev_by_label.get(label)
            if prev_val is not None and str(prev_val) != val:
                metric_deltas.append({"label": label, "previous": str(prev_val), "current": val})
    if not changes and not metric_deltas:
        return None
    return {"changes": changes[:5], "metric_deltas": metric_deltas[:6]}


def derive_spine(item, *, kind, document=None):
    """Return a normalized {what, why, call} Spine for any report or delivery (explicit or synthesized)."""
    explicit = item.get("spine") or (document.get("spine") if isinstance(document, dict) else None)
    primary = item.get("primary_decision") or extract_primary_decision(document)
    default_call = (
        item.get("recommended_default")
        if kind == "delivery"
        else (primary.get("recommendation") if primary else None)
    )
    if not default_call and isinstance(document, dict) and document.get("needs_you"):
        first_need = document["needs_you"][0]
        if isinstance(first_need, dict) and first_need.get("action"):
            default_call = first_need["action"]
    if isinstance(explicit, dict) and explicit.get("what") and explicit.get("why"):
        # What the item asks is stated once, by its decision. A separately written call can drift from it.
        return {
            "what": explicit["what"].strip(),
            "why": explicit["why"].strip(),
            "call": (default_call or explicit.get("call") or "").strip() or None,
        }
    summary = (item.get("summary") or "").strip()
    sentences = [s.strip() for s in _SENTENCE_SPLIT.split(summary) if s.strip()] if summary else []
    what = sentences[0] if sentences else (item.get("title") or "").strip()
    impact_note = (item.get("impact_note") or "").strip()
    if impact_note:
        why = impact_note
    elif len(sentences) > 1:
        why = " ".join(sentences[1:]).strip()
    else:
        subject = (item.get("subject") or "").strip()
        why = subject if subject and subject.lower() not in {"operator", "status"} else ""
    return {
        "what": what,
        "why": why or None,
        "call": (default_call or "").strip() or None,
    }


def _unit_minutes(value, unit):
    unit = unit.lower()
    if unit.startswith("h"):
        return value * 60.0
    if unit.startswith("s"):
        return value / 60.0
    return value


def parse_effort_minutes(value):
    """Parse a human effort string such as '2 min', '10-15m', or '1.5 hours' into whole minutes."""
    if type(value) is int and value >= 0:
        return min(value, 1440)
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    total = 0.0
    matched = False
    consumed = []
    for match in _RANGE_DURATION.finditer(text):
        consumed.append((match.start(), match.end()))
        # Use the upper bound of a range so time-available filters (e.g. <= 5m) stay honest.
        total += _unit_minutes(float(match.group(2)), match.group(3))
        matched = True
    for match in _SINGLE_DURATION.finditer(text):
        if any(start <= match.start() < end for start, end in consumed):
            continue
        total += _unit_minutes(float(match.group(1)), match.group(2))
        matched = True
    if not matched:
        return None
    return max(1, min(1440, round(total)))


def count_words(*texts):
    total = 0
    for item in texts:
        if isinstance(item, str) and item:
            total += len(item.split())
    return total


def estimate_read_minutes(*texts):
    words = count_words(*texts)
    if words <= 0:
        return 1
    return max(1, round(words / WORDS_PER_MINUTE))


def _collect_strings(value, out):
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, list):
        for item in value:
            _collect_strings(item, out)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key in {"source", "observed_at", "generated_at", "received_at", "at", "end", "start", "due",
                       "link", "location", "ask", "timezone", "freshness_minutes"}:
                continue
            _collect_strings(item, out)


def earliest_deadline(candidates):
    """Return the earliest valid timezone-aware ISO timestamp from candidates, or None."""
    best_parsed = None
    best_raw = None
    for candidate in candidates:
        if not isinstance(candidate, str) or not candidate.strip():
            continue
        try:
            parsed = parse_timestamp(candidate)
        except ValueError:
            continue
        if best_parsed is None or parsed < best_parsed:
            best_parsed = parsed
            best_raw = candidate.strip()
    return best_raw


def compute_report_timing(document):
    """Compute read_minutes, effort_minutes, total_minutes, and deadline for a report document."""
    texts = []
    for key in ("title", "subject", "summary", "decisions", "needs_you", "changes", "notices", "actions", "sections", "plan_diffs"):
        if key in document:
            _collect_strings(document[key], texts)
    read_minutes = estimate_read_minutes(*texts)
    if type(document.get("effort_minutes")) is int:
        effort_minutes = document["effort_minutes"]
    else:
        parsed_efforts = []
        for group in ("needs_you", "decisions"):
            for item in document.get(group, []):
                minutes = parse_effort_minutes(item.get("effort"))
                if minutes is not None:
                    parsed_efforts.append(minutes)
        effort_minutes = sum(parsed_efforts) if parsed_efforts else 0
    deadline = document.get("deadline")
    if not deadline:
        due_candidates = [item.get("due") for group in ("needs_you", "decisions") for item in document.get(group, [])]
        deadline = earliest_deadline(due_candidates)
    return {
        "read_minutes": read_minutes,
        "effort_minutes": effort_minutes,
        "total_minutes": max(1, read_minutes + effort_minutes),
        "deadline": deadline,
    }


def compute_delivery_timing(document, body=None):
    """Compute read_minutes, effort_minutes, total_minutes, and deadline for a delivery."""
    texts = [document.get("title"), document.get("summary"), document.get("recommended_default"), body]
    for _, plan in document_plans(document):
        _collect_strings(plan, texts)
    decision = document.get("decision")
    if isinstance(decision, dict):
        texts.append(decision.get("question"))
        texts.extend(decision.get("options") or [])
    read_minutes = estimate_read_minutes(*texts)
    if type(document.get("effort_minutes")) is int:
        effort_minutes = document["effort_minutes"]
    else:
        effort_minutes = parse_effort_minutes(document.get("effort")) or 0
    deadline = document.get("deadline")
    return {
        "read_minutes": read_minutes,
        "effort_minutes": effort_minutes,
        "total_minutes": max(1, read_minutes + effort_minutes),
        "deadline": deadline,
    }


def infer_impact(*, reversibility=None, state=None, deadline=None, ask_count=0, now=None):
    """Infer impact level conservatively when omitted."""
    if reversibility == "irreversible" or state in {"blocked", "off_track"} or (ask_count and ask_count > 0):
        return "high"
    if deadline:
        try:
            due = parse_timestamp(deadline)
            current = now or datetime.now(timezone.utc)
            if (due - current).total_seconds() <= 48 * 3600:
                return "high"
        except ValueError:
            pass
    return "medium"


def attach_plan_summary(record, document):
    counts = plan_counts(plan for _, plan in document_plans(document))
    if counts:
        record["plan_summary"] = "Change plan · " + " · ".join(counts)


def enrich_operation(operation, *, document=None, now=None):
    """Attach the author's labels, impact, timing, deadline, the primary decision and the spine to an operation dict."""
    timing = compute_report_timing(document) if document else None
    read_minutes = operation.get("read_minutes") or (timing["read_minutes"] if timing else estimate_read_minutes(operation.get("title"), operation.get("subject"), operation.get("summary")))
    effort_minutes = operation.get("effort_minutes") if type(operation.get("effort_minutes")) is int else (timing["effort_minutes"] if timing else 0)
    total_minutes = operation.get("total_minutes") or max(1, read_minutes + effort_minutes)
    deadline = operation.get("deadline") or (timing["deadline"] if timing else None)
    # Labels are the author's own. An item without them shows none; nothing is guessed from its words.
    work_type = operation.get("work_type")
    domain = operation.get("domain")
    impact = operation.get("impact") or infer_impact(
        state=operation.get("state"),
        deadline=deadline,
        ask_count=operation.get("ask_count") or 0,
        now=now,
    )
    primary_decision = operation.get("primary_decision") or extract_primary_decision(document)
    stats = operation.get("stats") or (document.get("stats") if isinstance(document, dict) else None)
    if not stats and isinstance(document, dict) and document.get("metrics"):
        stats = [
            {"label": m["label"], "value": str(m["value"])}
            for m in document["metrics"][:4]
            if isinstance(m, dict) and m.get("label") and m.get("value") is not None
        ] or None
    enriched = {
        **operation,
        "work_type": work_type,
        "domain": domain,
        "impact": impact,
        "impact_note": operation.get("impact_note"),
        "read_minutes": read_minutes,
        "effort_minutes": effort_minutes,
        "total_minutes": total_minutes,
        "deadline": deadline,
        "primary_decision": primary_decision,
        "stats": stats,
    }
    if document:
        attach_plan_summary(enriched, document)
    enriched["spine"] = derive_spine(enriched, kind="operation", document=document)
    return enriched


def enrich_delivery(delivery, *, body=None, now=None):
    """Attach the author's labels, impact, timing, deadline and the spine to a delivery dict."""
    if delivery.get("read_minutes") and delivery.get("total_minutes"):
        read_minutes = delivery["read_minutes"]
        effort_minutes = delivery.get("effort_minutes") if type(delivery.get("effort_minutes")) is int else 0
        total_minutes = delivery["total_minutes"]
        deadline = delivery.get("deadline")
    else:
        timing = compute_delivery_timing(delivery, body=body)
        read_minutes = timing["read_minutes"]
        effort_minutes = timing["effort_minutes"]
        total_minutes = timing["total_minutes"]
        deadline = timing["deadline"]
    work_type = delivery.get("work_type")
    domain = delivery.get("domain")
    impact = delivery.get("impact") or infer_impact(
        reversibility=delivery.get("reversibility"),
        deadline=deadline,
        now=now,
    )
    enriched = {
        **delivery,
        "work_type": work_type,
        "domain": domain,
        "impact": impact,
        "impact_note": delivery.get("impact_note"),
        "read_minutes": read_minutes,
        "effort_minutes": effort_minutes,
        "total_minutes": total_minutes,
        "deadline": deadline,
    }
    attach_plan_summary(enriched, delivery)
    enriched["spine"] = derive_spine(enriched, kind="delivery")
    return enriched


def is_snooze_active(triage, *, now=None):
    """True when a triage record is a snooze whose wake time has not yet passed."""
    if not isinstance(triage, dict) or triage.get("type") != "snoozed":
        return False
    until = triage.get("snooze_until")
    if not until:
        return False
    try:
        return parse_timestamp(until) > (now or datetime.now(timezone.utc))
    except ValueError:
        return False


def _plain(value):
    """Text as compared between versions: spacing and letter case never make an ask new."""
    return " ".join(str(value).split()).casefold()


def report_ask(document):
    """What an operation report asks of the owner, or None when it asks nothing.

    A report asks something when it lists a decision or an action that needs
    him. Everything else in a report is information. A decision or an action
    that names a Ribbon Field ask (`ask`) is that ask: it waits, is counted and
    is answered there, once, so the report does not ask it a second time.
    """
    if not isinstance(document, dict):
        return None
    here = lambda entry: isinstance(entry, dict) and not entry.get("ask")
    decisions = [entry for entry in document.get("decisions") or [] if here(entry) and entry.get("question")]
    needs = [entry for entry in document.get("needs_you") or [] if here(entry) and entry.get("action")]
    if not decisions and not needs:
        return None
    return {
        "decisions": [{
            "question": entry["question"],
            "recommended": entry.get("recommendation"),
            "options": [option["label"] for option in entry.get("options") or []
                        if isinstance(option, dict) and option.get("label")],
        } for entry in decisions],
        "needs": [entry["action"] for entry in needs],
    }


def delivery_ask(document):
    """What a delivery asks of the owner, or None when it only reports."""
    if not isinstance(document, dict):
        return None
    decision = document.get("decision") if isinstance(document.get("decision"), dict) else None
    recommended = document.get("recommended_default")
    if not decision and not recommended:
        return None
    return {
        "decisions": [{
            "question": decision.get("question") if decision else None,
            "recommended": recommended,
            "options": [option for option in (decision.get("options") or []) if isinstance(option, str)] if decision else [],
        }],
        "needs": [],
    }


def ask_fingerprint(ask):
    """A short stable name for what an item asks. Two versions with the same fingerprint ask the same thing."""
    if ask is None:
        return None
    normalized = {
        "decisions": [{
            "question": _plain(entry.get("question") or ""),
            "recommended": _plain(entry.get("recommended") or ""),
            "options": sorted(_plain(option) for option in entry.get("options") or []),
        } for entry in ask.get("decisions") or []],
        "needs": sorted(_plain(action) for action in ask.get("needs") or []),
    }
    encoded = json.dumps(normalized, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:20]


def response_return_time(response, *, asks=False):
    """The owner's return date, including dated deferrals written as legacy Later."""
    if not isinstance(response, dict):
        return None
    try:
        if response.get("type") == "snoozed":
            return parse_timestamp(response.get("snooze_until")).isoformat()
        if response.get("type") == "later" and asks:
            return (parse_timestamp(response.get("at")) + LATER_RETURNS_AFTER).isoformat()
    except ValueError:
        pass
    return None


def standing_response(response, *, latest, ask, asked, now=None):
    """The owner's response while it still stands, otherwise None.

    One rule covers reports and deliveries: a response stands until the item
    asks something it did not ask when he responded. `latest` is the newest
    version, `ask` the fingerprint of what it asks, and `asked` the fingerprint
    of what the item asked on the version he responded to.

    Two responses also end by themselves. A reply waits for the agent and ends
    when the agent publishes again. "Not now" ends at its date. A record from
    before "Not now" replaced "Later" is read as "Not now" for one week after
    it was set aside, so nothing stays deferred without a date.
    """
    if not isinstance(response, dict) or response.get("type") not in TRIAGE_TYPES:
        return None
    current = now or datetime.now(timezone.utc)
    kind, same_version = response["type"], response.get("version") == latest
    if kind == "waiting":
        return response if same_version else None
    if not same_version and ask is not None and ask != asked:
        return None
    if kind == "snoozed":
        return response if is_snooze_active(response, now=current) else None
    if kind == "later":
        if ask is None:
            return None                              # a saved read; see saved_from_later
        try:
            until = parse_timestamp(response.get("at")) + LATER_RETURNS_AFTER
        except ValueError:
            return None
        return {**response, "type": "snoozed", "snooze_until": until.isoformat()} if until > current else None
    return response


def saved_from_later(response, ask):
    """When an earlier "Later" on an item that asks nothing was recorded: such an item is a saved read."""
    if isinstance(response, dict) and response.get("type") == "later" and ask is None:
        return response.get("at")
    return None


def place_item(*, kind, asks, response, latest, unread, state=None, withdrawn=False):
    """Where an item stands on the review page: one of PLACES.

    `response` is the standing response (see standing_response). An approval
    or a written answer settles the version it was given on. When the agent
    then publishes a version that asks nothing, that version is news and is
    read like any other report. Closing an item keeps it closed.
    """
    if withdrawn:
        return "closed"
    if response:
        kind_of_response = response["type"]
        if kind_of_response == "waiting":
            return "with_agent"
        if kind_of_response == "snoozed":
            return "not_now"
        answered_earlier_version = (kind_of_response in {"accepted", "answered"}
                                    and response.get("version") != latest and not asks)
        if not answered_earlier_version:
            return "closed"
    if asks:
        return "needs_response"
    if kind == "operation" and state in ONGOING_STATES:
        return "ongoing"
    return "unread_report" if unread else "closed"
