"""Checks for status reports and proactive deliveries against the decision-packet contract.

Unambiguous mechanical defects are returned as *blocking* issues (refused by
`build_status.py` and `publish_delivery.py` unless `--force` is passed).
Editorial and structural guidance is returned as *advisory* warnings.
"""
from __future__ import annotations

import re

from report_blocks import PLAN_SYMBOLS, document_plans

TITLE_WORDS = 11
TITLE_HARD_WORDS = 14
SPINE_ROW_WORDS = 26
SPINE_ROW_HARD_WORDS = 38
SUMMARY_WORDS = 60
SUMMARY_HARD_WORDS = 75
DELIVERY_SUMMARY_WORDS = 80
DELIVERY_SUMMARY_HARD_WORDS = 95
TEXT_WORDS = 120
CLOCK = re.compile(r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b|\b\d{1,2}\s?(?:AM|PM|am|pm)\b|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* \d{1,2}\b")
URL_PATTERN = re.compile(r"https?://\S+|agentcoord://\S+")
MARKDOWN_LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
FENCED_CODE = re.compile(r"```.*?```", re.DOTALL)
IDENTIFIER = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"
    r"|\b(?:acct|cus|sub|pi|ch|evt|price|prod|si|pm|tok|sk|pk)_[A-Za-z0-9]{8,}\b"
    r"|\b(?:i|vol|sg|vpc|subnet|ami|snap|eni|igw|rtb|nat)-[0-9a-f]{8,}\b"
    r"|\bcommit\s+[0-9a-f]{7,40}\b"
    r"|\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{8,}\b",
    re.IGNORECASE,
)
STAT_STUFFING = re.compile(r"\([^)]*\d[\d,]*[^)]*,\s*[^)]*\d[\d,]*[^)]*,\s*[^)]*\d[\d,]*[^)]*\)")
FILE_SIZE_NOISE = re.compile(r"[(,]\s*\d+(?:\.\d+)?\s*(?:KB|KiB|bytes)\b")
DISK_MEMORY_TOPIC = re.compile(r"\b(?:disk|memory|ram|storage|bundle|cache|swap|backup)\b", re.IGNORECASE)
UNLINKED_REL_PATH = re.compile(r"(?<![(/A-Za-z0-9_.-])(?:out|opt/projects|skills|scripts|src)/[A-Za-z0-9._/-]{6,}")
REINTRO_HEADING = re.compile(r"(?m)^#{2,3}\s+(?:status|why this exists|executive summary|overview|summary)\s*$", re.IGNORECASE)
FRACTION = re.compile(r"\d[\d,.]*\s*(?:/|of)\s*\$?\d")
DECISION_VERB = re.compile(r"\b(?:choose|decide|pick|select between|whether to)\b", re.IGNORECASE)
SHELL_EATEN_DOLLAR = re.compile(r"\(\s*,|\b(?:The|the|a|an|for|at|of|to)  +[A-Za-z]")
CHAT_REPLY_RESIDUE = re.compile(r'\breply\s+["\'`\u201c]?[a-z0-9_-]{2,24}["\'`\u201d]?\s+to\b|\brespond\s+with\s+["\'`\u201c]', re.IGNORECASE)
REVERSE_DNS_LABEL = re.compile(r"\b(?:com|org|io|net)\.[a-z0-9-]+(?:\.[a-z0-9-]+)+\b")
HEADING = re.compile(r"(?m)^(#{1,3})\s+(.+?)\s*$")
OPTIONS_HEADING = re.compile(r"\b(?:options?|trade-?offs?|alternatives?|decision)\b", re.IGNORECASE)
EXPLAIN_HEADING = re.compile(
    r"\b(?:what (?:was |it |this )?(?:done|built|does|is)|how it works|overview|background|context|summary of what)\b",
    re.IGNORECASE,
)
OPAQUE_SEED_REF = re.compile(r"\bSeed\s+#?\d+\b", re.IGNORECASE)
DRAFT_DIFF_NOISE = re.compile(
    r"\b(?:from\s+(?:draft\s+)?v\d+\s+to\s+v\d+|draft\s+v\d+\s+(?:to|->|→|vs\.?)\s+v\d+|what\s+\w+\s+changed\s+from\s+(?:draft\s+)?v\d+)\b",
    re.IGNORECASE,
)
TITLE_CASE_PHRASE = re.compile(
    r"\b(?:[A-Z][a-z]+(?:-[a-z]+-[A-Z][a-z]+|-[A-Z][a-z]+)?)"
    r"(?:\s+(?:[A-Z][a-z]+(?:-[a-z]+-[A-Z][a-z]+|-[A-Z][a-z]+)?)){2,}\b"
)
STOPWORDS = {"a", "an", "and", "as", "at", "be", "by", "do", "for", "if", "in", "is", "it", "of", "on", "only", "or", "the", "to", "with"}


def words(text):
    return len(text.split())


def validate_plan_diffs(document):
    """Validate every plan, including those inside report sections."""
    for location, plan in document_plans(document):
        if not isinstance(plan, dict) or plan.keys() - {"title", "summary", "changes"}:
            raise ValueError(f"{location} must be an object with changes and optional title and summary")
        for key in ("title", "summary"):
            if key in plan and (not isinstance(plan[key], str) or not plan[key].strip()):
                raise ValueError(f"{location}.{key} must be nonempty text")
        if not isinstance(plan.get("changes"), list) or not plan["changes"]:
            raise ValueError(f"{location}.changes must be a nonempty list")
        for index, row in enumerate(plan["changes"]):
            where = f"{location}.changes[{index}]"
            if not isinstance(row, dict) or row.keys() - {"action", "target", "current", "proposed", "effect", "scope", "owner"}:
                raise ValueError(f"{where} must be a change row with recognized fields")
            action = row.get("action")
            if not isinstance(action, str) or action not in PLAN_SYMBOLS:
                raise ValueError(f"{where}.action must be one of {', '.join(PLAN_SYMBOLS)}")
            required = {"target"}
            if action in ("remove", "modify", "replace"):
                required.add("current")
            if action in ("add", "modify", "replace"):
                required.add("proposed")
            for key in sorted(required | row.keys()):
                if not isinstance(row.get(key), str) or not row[key].strip():
                    raise ValueError(f"{where}.{key} must be nonempty text")


def _check_plan_diffs(document, blocking):
    try:
        validate_plan_diffs(document)
    except ValueError as error:
        blocking.append(str(error))
        return
    for location, plan in document_plans(document):
        header_texts = [plan.get("title", ""), plan.get("summary", "")]
        if any(DRAFT_DIFF_NOISE.search(value) for value in header_texts):
            blocking.append(
                f"{location} describes internal draft/version edits rather than real-world changes. "
                "Every plan_diff row renders with Include/Edit execution controls; omit unpublished v1-to-v2 draft history "
                "and show only the current proposed actions."
            )
        texts = list(header_texts)
        texts.extend(value for row in plan["changes"] for value in row.values())
        if any(IDENTIFIER.search(value) for value in texts):
            blocking.append(f"{location} contains raw identifiers. Use readable names and put identifiers in sources or links.")


def _plain(text):
    # Replace Markdown links with their visible label and URLs with a single word so stripping a URL next to a
    # preposition ("at http://... and") does not leave a double space that falsely triggers SHELL_EATEN_DOLLAR.
    without_code = FENCED_CODE.sub("\n", text or "")
    without_md_links = MARKDOWN_LINK.sub(r"\1", without_code)
    return URL_PATTERN.sub("URL", without_md_links)


def _check_title_and_spine(document, blocking, advisory):
    title = (document.get("title") or "").strip()
    title_w = words(title)
    if title_w > TITLE_HARD_WORDS:
        blocking.append(
            f"title has {title_w} words (hard limit {TITLE_HARD_WORDS}; target {TITLE_WORDS} or fewer): "
            "write a short scan-friendly handle ('Subject: concrete noun or ask'), not a thesis sentence. "
            "Put conclusions in spine.what and spine.call."
        )
    elif title_w > TITLE_WORDS or ";" in title:
        advisory.append(
            f"title has {title_w} words or semicolon-chained clauses; keep titles to {TITLE_WORDS} words or fewer "
            "('Subject: concrete noun or ask') and put the conclusion in spine.what / spine.call."
        )
    spine = document.get("spine")
    if isinstance(spine, dict):
        for key in ("what", "why", "call"):
            val = spine.get(key)
            if not val:
                continue
            w = words(val)
            if w > SPINE_ROW_HARD_WORDS:
                blocking.append(
                    f"spine.{key} has {w} words (hard limit {SPINE_ROW_HARD_WORDS}; target {SPINE_ROW_WORDS} or fewer): "
                    "keep each Spine row to one crisp sentence."
                )
            elif w > SPINE_ROW_WORDS:
                advisory.append(f"spine.{key} has {w} words; aim for {SPINE_ROW_WORDS} words or fewer.")
        if spine.get("what") and spine.get("why") and _near_duplicate(spine["what"], spine["why"]):
            blocking.append(
                "spine.why duplicates spine.what; state what happened in spine.what and why it matters (stake, goal, or tradeoff) in spine.why."
            )
        if STAT_STUFFING.search(spine.get("what") or ""):
            blocking.append(
                "spine.what packs parenthetical telemetry counts; move dataset/run counts into `stats` or `metrics` "
                "so the What sentence reads cleanly."
            )
    if STAT_STUFFING.search(document.get("summary") or ""):
        advisory.append(
            "summary packs parenthetical telemetry counts (e.g. '(X sessions, Y turns, Z messages)'); "
            "move counts into `stats` or `metrics` and keep summary/spine.what focused on what was built or found."
        )


def _significant_tokens(text):
    tokens = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {token for token in tokens if len(token) > 1 and token not in STOPWORDS}


def _near_duplicate(first, second):
    left, right = _significant_tokens(first), _significant_tokens(second)
    if not left or not right:
        return False
    smaller = min(len(left), len(right))
    if smaller < 3:
        return left == right
    return len(left & right) / smaller >= 0.75


def _premature_options_heading(body):
    """Return (options_title, explain_title) if an options/tradeoffs heading precedes an explanation heading."""
    if not body:
        return None
    cleaned = FENCED_CODE.sub("\n", body)
    opt_heading = exp_heading = None
    for match in HEADING.finditer(cleaned):
        if len(match.group(1)) < 2:
            continue
        title = match.group(2)
        if opt_heading is None and OPTIONS_HEADING.search(title):
            opt_heading = (match.start(), title)
        if exp_heading is None and EXPLAIN_HEADING.search(title):
            exp_heading = (match.start(), title)
    if opt_heading and exp_heading and opt_heading[0] < exp_heading[0]:
        return (opt_heading[1], exp_heading[1])
    return None


def _report_text_fields(document):
    fields = [("summary", document["summary"])]
    spine = document.get("spine")
    if isinstance(spine, dict):
        for k in ("what", "why", "call"):
            if spine.get(k):
                fields.append((f"spine.{k}", spine[k]))
    fields.extend((f"notice '{n['title']}'", n["text"]) for n in document.get("notices", []))
    fields.extend((f"section '{s['title']}'", s.get("text", "")) for s in document.get("sections", []))
    fields.extend((f"change {i + 1}", c["text"]) for i, c in enumerate(document.get("changes", [])))
    for i, item in enumerate(document.get("needs_you", [])):
        fields.append((f"needs_you[{i}]", " ".join(item.get(k, "") for k in ("action", "unblocks"))))
    for i, item in enumerate(document.get("decisions", [])):
        parts = [item.get(k, "") for k in ("question", "recommendation", "why", "if_wrong", "unblocks")]
        parts.extend(item.get("assumptions", []))
        for opt in item.get("options", []):
            parts.extend(opt.get(k, "") for k in ("label", "summary", "upside", "downside"))
        fields.append((f"decisions[{i}]", " ".join(parts)))
    for i, lane in enumerate(document.get("workstreams", [])):
        fields.append((f"workstream '{lane['name']}'", " ".join(lane.get(k, "") for k in ("now", "next", "blocker"))))
    for i, action in enumerate(document.get("actions", [])):
        fields.append((f"action {i + 1}", " ".join(action.get(k, "") for k in ("action", "reason", "status"))))
    return fields


def check_report_gates(document, *, operation=False):
    """Return `(blocking, advisory)` check messages for an operation status report."""
    blocking, advisory = [], []
    _check_plan_diffs(document, blocking)
    _check_title_and_spine(document, blocking, advisory)
    summary = document["summary"]
    summary_words = words(summary)
    if summary_words > SUMMARY_HARD_WORDS:
        blocking.append(f"summary has {summary_words} words (hard limit {SUMMARY_HARD_WORDS}; target {SUMMARY_WORDS} or fewer): "
                        "lead with where things stand in one or two plain sentences and move details into blocks.")
    elif summary_words > SUMMARY_WORDS:
        advisory.append(f"summary has {summary_words} words; keep it to {SUMMARY_WORDS} or fewer: where things stand, in one or two "
                        "sentences. Move the rest into blocks.")
    if "state" not in document:
        advisory.append("no state: add state.level (on_track, at_risk, off_track, blocked, paused, done) and a short label so the "
                        "review list shows how the operation stands.")
    prose_blocks = [("summary", summary)] + [(f"notice '{n['title']}'", n["text"]) for n in document.get("notices", [])] + \
                   [(f"section '{s['title']}'", s.get("text", "")) for s in document.get("sections", [])]
    for where, text in prose_blocks[1:]:
        if words(text) > TEXT_WORDS:
            advisory.append(f"{where} has {words(text)} words of prose; turn lists into decisions, needs_you, workstreams, a table, or a "
                            "timeline, and keep prose for interpretation.")
    times = sum(len(CLOCK.findall(text)) for _, text in prose_blocks)
    if times >= 3 and not document.get("timeline"):
        advisory.append(f"prose mentions {times} dates or clock times but there is no timeline; put dated events and scheduled "
                        "checks in timeline.")
    if any(label in (n["title"].lower()) for n in document.get("notices", []) for label in ("needs you", "for you", "your list")) \
            and not document.get("needs_you"):
        advisory.append("a notice lists what the reader must do; move each item into needs_you with its effort and deadline.")
    all_fields = _report_text_fields(document)
    identifiers = sorted({match for _, text in all_fields for match in IDENTIFIER.findall(_plain(text))})
    if identifiers:
        blocking.append(f"prose contains raw identifiers ({', '.join(identifiers[:4])}{'…' if len(identifiers) > 4 else ''}); name "
                        "the thing instead and put identifiers in sources or a link.")
    eaten = [where for where, text in all_fields if SHELL_EATEN_DOLLAR.search(_plain(text))]
    if eaten:
        advisory.append(f"possible missing dollar amount (shell-expanded $variable) in {', '.join(eaten[:3])}; verify every figure.")
    if not document.get("decisions"):
        for item in document.get("needs_you", []):
            if DECISION_VERB.search(item["action"]):
                blocking.append(f"needs_you asks the reader to decide ('{item['action'][:60]}'); move decisions into the decisions "
                                "block with a recommendation, contrastive options, reversibility, and confidence.")
                break
    for index, decision in enumerate(document.get("decisions", [])):
        where = f"decisions[{index}]"
        if not decision.get("options"):
            blocking.append(f"{where} has no options; list at least two options with upside and tradeoff so the reader sees why the "
                            "recommendation beats the realistic alternative.")
        if not decision.get("reversibility") or not decision.get("confidence"):
            blocking.append(f"{where} is missing reversibility or confidence; state both so the reader can calibrate verification effort.")
        if decision.get("reversibility") == "irreversible" and (not decision.get("assumptions") or not decision.get("if_wrong")):
            blocking.append(f"{where} is marked irreversible; state key assumptions and what changes if wrong.")
    for metric in document.get("metrics", []):
        if isinstance(metric.get("value"), str) and FRACTION.search(metric["value"]) and "target" not in metric:
            advisory.append(f"metric '{metric['label']}' reads as progress toward a target; add current and target numbers to draw "
                            "its bar and its trend across versions.")
    for section in document.get("sections", []):
        columns = section.get("columns") or []
        lowered = [column.lower() for column in columns]
        if columns and any(word in lowered for word in ("state", "status")) and any(word in lowered for word in ("owner", "agent", "lane")):
            advisory.append(f"section '{section['title']}' is a table of lanes with owners and states; use workstreams so each "
                            "state is marked.")
    if operation and not document.get("changes"):
        advisory.append("no changes: say what moved since the last version, so a returning reader starts there.")
    if not document.get("decisions") and not document.get("needs_you") and not document.get("actions"):
        advisory.append("neither decisions, needs_you, nor actions: state what happens next and who does it, or say plainly that "
                        "nothing is needed from the reader.")
    is_disk_topic = bool(DISK_MEMORY_TOPIC.search(document.get("title") or ""))
    for section in document.get("sections", []):
        stitle = (section.get("title") or "").strip()
        if document.get("spine") and re.fullmatch(r"(?:status|why this exists|executive summary|overview|summary)", stitle, re.IGNORECASE):
            advisory.append(f"section '{stitle}' repeats the top Spine card; start sections directly with evidence, artifacts, or verification.")
        stext = _plain(section.get("text") or "")
        if not is_disk_topic and FILE_SIZE_NOISE.search(stext):
            advisory.append(f"section '{stitle}' cites raw file byte/KB sizes; omit file-size trivia unless storage size is the subject.")
        bare_paths = UNLINKED_REL_PATH.findall(stext)
        if bare_paths:
            advisory.append(f"section '{stitle}' contains unlinked relative paths ({', '.join(bare_paths[:2])}); link artifacts in `sources` or with full URLs.")
    return blocking, advisory


def check(document, *, operation=False):
    """Return all check messages (blocking + advisory); an empty list means nothing to flag."""
    blocking, advisory = check_report_gates(document, operation=operation)
    return blocking + advisory


def check_delivery_gates(document, body=None):
    """Return `(blocking, advisory)` check messages for a proactive delivery and its Markdown document."""
    blocking, advisory = [], []
    _check_plan_diffs(document, blocking)
    _check_title_and_spine(document, blocking, advisory)
    summary = document.get("summary", "")
    summary_words = words(summary)
    if summary_words > DELIVERY_SUMMARY_HARD_WORDS:
        blocking.append(f"summary has {summary_words} words (hard limit {DELIVERY_SUMMARY_HARD_WORDS}; target {DELIVERY_SUMMARY_WORDS} or fewer): "
                        "keep the summary to plain-English BLUF + bottom line, and put evidence and tradeoffs in --document.")
    elif summary_words > DELIVERY_SUMMARY_WORDS:
        advisory.append(f"summary has {summary_words} words; keep it to {DELIVERY_SUMMARY_WORDS} or fewer (BLUF + bottom line). "
                        "Put evidence and option tradeoffs in --document.")
    recommended = document.get("recommended_default") or ""
    decision = document.get("decision") or {}
    options = decision.get("options") or []
    if decision and not recommended:
        blocking.append("decision has no recommended_default; advise what to do rather than asking an open question.")
    if recommended and options:
        for option in options:
            if _near_duplicate(recommended, option):
                blocking.append(f"decision option '{option[:60]}' duplicates recommended_default; list only distinct alternatives "
                                "(the page already shows recommended_default as the first choice).")
                break
    if (recommended or decision) and (not document.get("reversibility") or not document.get("confidence")):
        blocking.append("delivery asks for a decision without reversibility or confidence; add both so the reader knows whether "
                        "this is a quick two-way door or a one-way commitment (or omit decision/recommended_default for pure exploratory demos).")
    header_texts = [("summary", summary)]
    spine = document.get("spine")
    if isinstance(spine, dict):
        for k in ("what", "why", "call"):
            if spine.get(k):
                header_texts.append((f"spine.{k}", spine[k]))
    if recommended:
        header_texts.append(("recommended_default", recommended))
    if decision.get("question"):
        header_texts.append(("decision.question", decision["question"]))
    for index, option in enumerate(options):
        header_texts.append((f"decision.options[{index}]", option))
    check_texts = list(header_texts)
    if body:
        check_texts.append(("document", body))
    identifiers = sorted({match for _, text in header_texts for match in IDENTIFIER.findall(_plain(text))})
    if identifiers:
        blocking.append(f"delivery header contains raw identifiers ({', '.join(identifiers[:4])}{'…' if len(identifiers) > 4 else ''}); "
                        "name the thing plainly and put raw IDs in the document or links.")
    eaten = [where for where, text in check_texts if SHELL_EATEN_DOLLAR.search(_plain(text))]
    if eaten:
        advisory.append(f"possible missing dollar amount (shell-expanded $variable) in {', '.join(eaten[:3])}; verify every figure.")
    seeds = sorted({match for _, text in header_texts for match in OPAQUE_SEED_REF.findall(_plain(text))})
    if seeds:
        advisory.append(f"delivery header references opaque brainstorm labels ({', '.join(seeds[:4])}); describe what the idea actually "
                        "does in plain words instead of citing internal seed numbers.")
    jargon_phrases = TITLE_CASE_PHRASE.findall(_plain(summary))
    if len(jargon_phrases) >= 3:
        advisory.append(f"summary packs {len(jargon_phrases)} multi-word Title-Case names ({', '.join(jargon_phrases[:3])}); "
                        "explain what the 1-2 main things actually do in plain English before naming components.")
    if body:
        if CHAT_REPLY_RESIDUE.search(_plain(body)):
            blocking.append("document contains chat-reply instructions (e.g. 'Reply \"...\" to approve'); readers respond through "
                            "the page's response panel instead.")
        action_texts = [recommended] + list(options)
        body_lower = body.lower()
        unexplained = sorted({label for text in action_texts for label in REVERSE_DNS_LABEL.findall(text)
                              if label.lower() not in body_lower})
        if unexplained:
            blocking.append(f"recommended_default or options reference targets absent from document ({', '.join(unexplained[:3])}); "
                            "every action the reader approves must be explained and verifiable in the write-up.")
        premature = _premature_options_heading(body)
        if premature:
            advisory.append(f"document places '{premature[0]}' before '{premature[1]}'; explain what was built or found in plain English "
                            "before asking the reader to weigh options.")
        if COMMIT_IN_BODY := re.findall(r"\bcommit\s+[0-9a-f]{7,40}\b", _plain(body), re.IGNORECASE):
            advisory.append(f"document cites raw commit hashes ({', '.join(COMMIT_IN_BODY[:2])}); link the repository or PR instead of citing git SHAs.")
        if not DISK_MEMORY_TOPIC.search(document.get("title") or "") and FILE_SIZE_NOISE.search(_plain(body)):
            advisory.append("document cites file KB/byte sizes (e.g. ', 166 KB)'); omit file-size trivia unless storage size is the subject.")
        if bare_paths := UNLINKED_REL_PATH.findall(_plain(body)):
            advisory.append(f"document contains unlinked relative file paths ({', '.join(bare_paths[:2])}); turn paths into clickable Markdown links `[label](path)` or entries in `links`.")
        if document.get("spine") and (reintro := REINTRO_HEADING.search(FENCED_CODE.sub("\n", body))):
            advisory.append(f"document heading '{reintro.group(0).strip()}' repeats the top Spine card; start `--document` directly at evidence, verification, or tradeoffs.")
    return blocking, advisory


def check_delivery(document, body=None):
    """Return all check messages (blocking + advisory) for a proactive delivery and its Markdown document."""
    blocking, advisory = check_delivery_gates(document, body=body)
    return blocking + advisory

