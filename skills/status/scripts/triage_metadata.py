"""Shared metadata schema, timing estimates, fallback inference, and unified triage helpers.

Used by both status reports (operations) and proactive deliveries so the review
page can group, filter, and prioritize all work uniformly while preserving full
backwards compatibility with earlier records that omit these optional fields.
"""
from __future__ import annotations

from datetime import datetime, timezone
import re

WORK_TYPES = {
    "staff_work": "Staff work",
    "prototype": "Prototype",
    "exploratory": "Exploratory",
    "standing": "Standing",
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
OPERATION_TRIAGE_ACTIONS = {"accept", "answer", "absorb", "later", "snooze", "dismiss", "hold", "reopen"}
DELIVERY_ACTIONS = {"read", "accept", "answer", "absorb", "later", "snooze", "dismiss", "discuss", "hold", "reopen"}
METADATA_FIELDS = {"work_type", "domain", "impact", "impact_note", "effort_minutes", "deadline"}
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
    first = decisions[0]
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
        return {
            "what": explicit["what"].strip(),
            "why": explicit["why"].strip(),
            "call": (explicit.get("call") or default_call or "").strip() or None,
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
    for key in ("title", "subject", "summary", "decisions", "needs_you", "changes", "notices", "actions", "sections"):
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


def _match_any(haystack, patterns):
    return any(re.search(pattern, haystack) for pattern in patterns)


_DOMAIN_RULES = (
    # Match concrete project/topic identifiers first so incidental words ("travel networks",
    # "$10 trial", or agent name "proactive-daily-agent") never hijack the domain.
    ("learning", (
        r"\bmandarin\b", r"\bitalki\b", r"\btone tutor\b", r"\bchinese\b", r"\banki\b",
        r"\blearning\b", r"\bflashcard", r"\blanguage study\b",
    )),
    ("income", (
        r"\bholdco\b", r"\brevenue\b", r"\b1099\b", r"\be-?invoice\b", r"\binvoice\b",
        r"\bbilling\b", r"\baws bill\b", r"\bapi credits?\b", r"\bmoney\b", r"\bcareer\b",
        r"\bconsulting\b", r"\bapify\b", r"\bpricing\b", r"\bstripe\b", r"\bclient\b",
        r"\bcoding gate\b", r"\bmake \$", r"\bshopping agents?\b",
    )),
    ("research", (
        r"\bconjecture\b", r"\bood\b", r"\bframing\b", r"\bsociety of mind\b", r"\bsom-playground\b",
        r"\bcombinatorics\b", r"\bspectral\b", r"\bcoding theory\b", r"\bnumber theory\b",
        r"\bexpmath\b", r"\bopen-?kernel\b", r"\bkernel-challenge\b", r"\bdisproof\b",
        r"\btheorem\b", r"\blinguistics\b", r"\bwhere the words\b", r"\bmath\b",
        r"\bchaos-?bench\b", r"\bempirical\b", r"\bbenchmark\b", r"\bwidth-two\b",
        r"\bresearch\b",
    )),
    ("infra", (
        r"\bribbon field\b", r"\bagent-?coord\b", r"\bstoic\b", r"\bramble\b", r"\bcanvas browser\b",
        r"\bwatchdog\b", r"\bdisk and memory\b", r"\bmemory guardian\b", r"\bvoice gate\b",
        r"\btailscale\b", r"\bcutover\b", r"\bsemantic memory\b", r"\bantigravity\b",
        r"\bresponsiveness\b", r"\brefactor", r"\barchitecture audit\b", r"\bci\b",
        r"\bbacklog sweep\b", r"\br2-?compatible\b", r"\bartifacts? storage\b",
    )),
    ("meta", (
        r"\bproactive agent\b", r"\bstanding systems?\b", r"\bstatus skill\b", r"\bstatus response\b",
        r"\bdecision packet", r"\bagent report", r"\breplies owed\b", r"\bholiday lab\b",
        r"\bradical agency\b", r"\bthermal field\b", r"\bworkflow\b", r"\bflourishing\b",
        r"\bsteward\b", r"\bcapability\b",
    )),
    ("life", (
        r"\balyssa\b", r"\bcharlie\b", r"\bthanksgiving\b", r"\bchristmas\b", r"\bchicago\b",
        r"\bsan francisco\b", r"\bbernal\b", r"\bsublet\b", r"\btravel\b", r"\bpeople\b",
        r"\bpersonal\b", r"\bgrocery\b", r"\bbedside\b", r"\bmorning edition\b", r"\bnetumscan\b",
        r"\bflight\b", r"\bhotel\b", r"\bapartment\b", r"\bdinner\b", r"\bhappenings\b",
    )),
)

_CATEGORY_DOMAIN = {
    "money": "income",
    "career": "income",
    "income": "income",
    "learning": "learning",
    "travel": "life",
    "people": "life",
    "life": "life",
    "personal": "life",
    "health": "life",
    "research": "research",
    "capability": "meta",
    "meta": "meta",
    "standing system": "meta",
    "tools": "infra",
    "projects": "infra",
    "infra": "infra",
}

_PROTOTYPE_PATTERNS = (
    r"\bprototype\b", r"\bplayground\b", r"\bdemo\b", r"\bpreview\b",
    r"\bholiday lab\b", r"\bsom-playground\b",
)
_EXPLORATORY_PATTERNS = (
    r"\bconjecture\b", r"\baudit\b", r"\bood lab\b", r"\bmeta[- ]research\b",
    r"\blinguistics\b", r"\bwhere the words\b", r"\binvestigation\b", r"\bexperiment\b",
    r"\bfindings\b", r"\bdisproof\b", r"\bsurvey\b", r"\bexploratory\b",
    r"\bchaos-?bench\b", r"\bempirical failure\b",
)
_STANDING_PATTERNS = (
    r"\bhealth\b", r"\boperational status\b", r"\bwork status\b", r"\bportfolio status\b",
    r"\bdecember portfolio\b", r"\bbacklog sweep\b", r"\bstanding\b", r"\bmonitor\b",
    r"\bupdate and agent activity\b", r"\binterface implementation status\b",
)
_GENERIC_AGENTS = {"proactive-agent", "proactive-daily-agent", "rook"}


def infer_domain(*, title="", subject="", category="", operation="", agent="", workspace="", key="", summary=""):
    """Deterministically infer one of the 6 fixed domains from item identity before generic fallbacks."""
    # Pass 1: explicit item identity (title, subject, operation key, delivery key)
    primary = " ".join(str(x) for x in (title, subject, operation, key) if x).lower()
    for domain, patterns in _DOMAIN_RULES:
        if _match_any(primary, patterns):
            return domain
    # Pass 2: specific workspace path or non-generic agent name
    agent_text = "" if (agent or "").strip().lower() in _GENERIC_AGENTS else (agent or "")
    context = " ".join(str(x) for x in (workspace, agent_text) if x).lower()
    for domain, patterns in _DOMAIN_RULES:
        if _match_any(context, patterns):
            return domain
    # Pass 3: legacy delivery category
    cat = (category or "").strip().lower()
    if cat in _CATEGORY_DOMAIN:
        return _CATEGORY_DOMAIN[cat]
    # Pass 4: summary text as last resort
    secondary = (summary or "").lower()
    for domain, patterns in _DOMAIN_RULES:
        if _match_any(secondary, patterns):
            return domain
    return "infra"


def infer_work_type(*, kind, title="", subject="", category="", operation="", key="", state=None,
                    has_decision=False, has_recommended_default=False, needs_you_count=0):
    """Deterministically infer work_type for legacy items that omit an explicit value."""
    primary = " ".join(str(x) for x in (title, subject, operation, key) if x).lower()
    if _match_any(primary, _PROTOTYPE_PATTERNS):
        return "prototype"
    if _match_any(primary, _EXPLORATORY_PATTERNS):
        return "exploratory"
    if kind == "delivery":
        if _match_any(primary, _STANDING_PATTERNS) or (category or "").strip().lower() == "standing system":
            return "standing"
        if has_decision or has_recommended_default:
            return "staff_work"
        return "exploratory"
    # Operation report
    if _match_any(primary, _STANDING_PATTERNS):
        return "standing"
    if has_decision and state == "done":
        return "staff_work"
    if has_decision and state not in {"blocked", "off_track", "at_risk", "paused"}:
        return "staff_work"
    return "standing"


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


def enrich_operation(operation, *, document=None, now=None):
    """Attach work_type, domain, impact, timing, deadline, and effective triage to an operation dict."""
    origin = operation.get("origin") or {}
    timing = compute_report_timing(document) if document else None
    read_minutes = operation.get("read_minutes") or (timing["read_minutes"] if timing else estimate_read_minutes(operation.get("title"), operation.get("subject"), operation.get("summary")))
    effort_minutes = operation.get("effort_minutes") if type(operation.get("effort_minutes")) is int else (timing["effort_minutes"] if timing else 0)
    total_minutes = operation.get("total_minutes") or max(1, read_minutes + effort_minutes)
    deadline = operation.get("deadline") or (timing["deadline"] if timing else None)
    work_type = operation.get("work_type") or infer_work_type(
        kind="operation",
        title=operation.get("title", ""),
        subject=operation.get("subject", ""),
        operation=origin.get("operation", ""),
        state=operation.get("state"),
        has_decision=bool(operation.get("decision_count")),
        needs_you_count=operation.get("needs_you_count") or 0,
    )
    domain = operation.get("domain") or infer_domain(
        title=operation.get("title", ""),
        subject=operation.get("subject", ""),
        operation=origin.get("operation", ""),
        agent=origin.get("agent", ""),
        workspace=origin.get("workspace", ""),
        summary=operation.get("summary", ""),
    )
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
    enriched["spine"] = derive_spine(enriched, kind="operation", document=document)
    return enriched


def enrich_delivery(delivery, *, body=None, now=None):
    """Attach work_type, domain, impact, timing, and deadline to a delivery dict."""
    origin = delivery.get("origin") or {}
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
    work_type = delivery.get("work_type") or infer_work_type(
        kind="delivery",
        title=delivery.get("title", ""),
        category=delivery.get("category", ""),
        key=delivery.get("key", ""),
        has_decision=bool(delivery.get("decision")),
        has_recommended_default=bool(delivery.get("recommended_default")),
    )
    domain = delivery.get("domain") or infer_domain(
        title=delivery.get("title", ""),
        category=delivery.get("category", ""),
        key=delivery.get("key", ""),
        agent=origin.get("agent", ""),
        workspace=origin.get("workspace", ""),
        summary=delivery.get("summary", ""),
    )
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
