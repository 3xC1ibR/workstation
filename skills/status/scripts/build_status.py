#!/usr/bin/env python3
"""Validate a status document and build a portable HTML report with in-page responses."""
from __future__ import annotations

import argparse
import base64
from datetime import datetime
import html
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from report_checks import validate_plan_diffs
from status_fields import validate_fields
from report_blocks import Blocks, METRIC_NUMBERS, TOP_LEVEL, render_plan_diffs, validate_blocks, validate_metric_numbers
from triage_metadata import DOMAINS, IMPACT_LEVELS, METADATA_FIELDS, STRUCTURED_BRIEF_FIELDS, WORK_TYPES, compute_report_timing, report_ask, validate_metadata


FIELDS = {
    "links": ({"label", "location"}, set()),
    "notices": ({"title", "text"}, set()),
    "metrics": ({"label", "value"}, {"detail", "source", "observed_at", "freshness_minutes"} | METRIC_NUMBERS),
    "actions": ({"action", "owner"}, {"reason", "status", "source"}),
    "sections": ({"title"}, {"text", "columns", "rows", "source", "observed_at", "freshness_minutes", "collapsed", "plan_diff", "plan_diffs"}),
    "sources": ({"label", "location"}, {"observed_at"}),
}


def timestamp(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timestamps must include a timezone")
    return parsed


def check_fields(record, required, optional, location):
    if not isinstance(record, dict):
        raise ValueError(f"{location} must be an object")
    missing = required - record.keys()
    extra = record.keys() - required - optional
    if missing or extra:
        raise ValueError(f"{location}: missing {sorted(missing)}; unknown {sorted(extra)}. "
                         "Represent additional information in sections or notices.")


def validate(document):
    required = {"title", "subject", "generated_at", "summary"}
    check_fields(document, required, set(FIELDS) | TOP_LEVEL | METADATA_FIELDS | STRUCTURED_BRIEF_FIELDS | {"timezone", "response_fields"}, "report")
    validate_fields(document.get("response_fields", []))
    validate_metadata(document)
    for key in required | ({"timezone"} & document.keys()):
        if not isinstance(document[key], str) or not document[key].strip():
            raise ValueError(f"{key} must be nonempty text")
    timestamp(document["generated_at"])
    ZoneInfo(document.get("timezone", "UTC"))
    for collection, (required_fields, optional) in FIELDS.items():
        records = document.get(collection, [])
        if not isinstance(records, list):
            raise ValueError(f"{collection} must be a list")
        for index, record in enumerate(records):
            location = f"{collection}[{index}]"
            check_fields(record, required_fields, optional, location)
            for key, value in record.items():
                if key in {"columns", "rows", "collapsed", "freshness_minutes", "plan_diff", "plan_diffs"} | METRIC_NUMBERS:
                    continue
                if key == "value" and value is None:
                    continue
                if not isinstance(value, str):
                    raise ValueError(f"{location}.{key} must be text")
            for key in required_fields - {"value"}:
                if not record[key].strip():
                    raise ValueError(f"{location}.{key} cannot be empty")
            if "observed_at" in record:
                timestamp(record["observed_at"])
            if "freshness_minutes" in record:
                value = record["freshness_minutes"]
                if type(value) is not int or value < 0:
                    raise ValueError(f"{location}.freshness_minutes must be a nonnegative integer")
            if "collapsed" in record and type(record["collapsed"]) is not bool:
                raise ValueError(f"{location}.collapsed must be boolean")
            if "columns" in record or "rows" in record:
                columns, rows = record.get("columns"), record.get("rows")
                if not isinstance(columns, list) or not columns or not all(isinstance(c, str) and c for c in columns):
                    raise ValueError(f"{location}.columns must be a nonempty text list")
                if not isinstance(rows, list) or any(not isinstance(row, list) or len(row) != len(columns)
                        or not all(isinstance(cell, str) for cell in row) for row in rows):
                    raise ValueError(f"{location}.rows must match the columns and contain text cells")
            if collection == "sections":
                if not (record.get("text") or "columns" in record or "plan_diff" in record or record.get("plan_diffs")):
                    raise ValueError(f"{location} requires text, a table or a plan diff")
            if collection == "metrics":
                validate_metric_numbers(record, location)
    validate_blocks(document)
    validate_plan_diffs(document)


def escape(value):
    return html.escape("Unknown" if value is None else str(value), quote=True)


MARKDOWN_ADDRESS = re.compile(r"\[([^\]\n]+)\]\((https?://[^\s<>\"')\]]+|agentcoord://[^\s<>\"')\]]+)\)")
WEB_ADDRESS = re.compile(r"(https?://[^\s<>\"')\]]+)")
NUMBERED_LINE = re.compile(r"\s*(\d{1,2}[.)])\s+(.*)\Z")


def _linked_bare(value):
    """Escaped text with its bare web addresses made into links."""
    parts = []
    for index, part in enumerate(WEB_ADDRESS.split(value)):
        if index % 2 == 0:
            parts.append(escape(part))
            continue
        address = part.rstrip(".,;:")
        shown = escape(address).replace("/", "/<wbr>").replace(":/<wbr>/<wbr>", "://")     # a long address breaks after a slash
        parts.append(f'<a href="{escape(address)}" rel="noreferrer noopener">{shown}</a>{escape(part[len(address):])}')
    return "".join(parts)


def linked(value):
    """Escaped text with Markdown `[label](https://...)` and bare web addresses made into links."""
    output = []
    cursor = 0
    for match in MARKDOWN_ADDRESS.finditer(value):
        output.append(_linked_bare(value[cursor:match.start()]))
        label, address = match.group(1), match.group(2)
        attrs = "" if address.startswith("agentcoord://") else ' rel="noreferrer noopener"'
        output.append(f'<a href="{escape(address)}"{attrs}>{escape(label)}</a>')
        cursor = match.end()
    output.append(_linked_bare(value[cursor:]))
    return "".join(output)


def prose(value):
    """The author's text for a `text` block: addresses linked, and each numbered line set as a step with a hanging indent."""
    output, plain = [], []
    for line in value.split("\n"):
        step = NUMBERED_LINE.match(line)
        if step:
            if plain:
                output.append(linked("\n".join(plain)))
                plain = []
            output.append(f'<span class="step"><span>{escape(step.group(1))}</span><span>{linked(step.group(2))}</span></span>')
        else:
            plain.append(line)
    if plain:
        output.append(linked("\n".join(plain)))
    return "".join(output)


def response_script(document, connection):
    assets = Path(__file__).resolve().parents[1] / "assets"
    configuration = json.dumps({"fields": document["response_fields"], "connection": connection}, ensure_ascii=True).replace("<", "\\u003c")
    return ("(() => {\nconst embeddedConfiguration = " + configuration + ";\n" +
            "\n".join((assets / name).read_text() for name in ("controls.js", "responses.js", "report.js")) + "\n})();")


def response_policy(document, connection):
    """Content policy for a portable report: only its exact embedded script may run."""
    digest = base64.b64encode(hashlib.sha256(response_script(document, connection).encode()).digest()).decode()
    origin = " ".join(["'self'"] + ([urlsplit(connection["url"]).scheme + "://" + urlsplit(connection["url"]).netloc] if connection else []))
    return (f"default-src 'none'; script-src 'sha256-{digest}'; style-src 'unsafe-inline'; img-src data:; "
            f"connect-src {origin}; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def render(document, connection=None, *, page=None, previous=None):
    """Build the report sheet.

    Without `page` the result is a portable file with its style and response
    editor embedded. The Status service passes `page` (base path, navigation
    markup, markup to place under the header, and a configuration object) to
    serve the same sheet with shared assets and its own navigation. Its
    `after_responses` markup holds the sandboxed frame of an interactive
    document, placed after the assessment, notices, metrics and response
    fields; its `resolve` function keeps source addresses on this host inside
    the page. `previous` lists earlier versions of the same operation, newest
    first; measures use them for their trend and their value last time.
    """
    validate(document)
    generated = timestamp(document["generated_at"])
    zone = ZoneInfo(document.get("timezone", "UTC"))

    def time_text(value, full=True):
        local = timestamp(value).astimezone(zone)
        clock = f"{local.hour % 12 or 12}:{local:%M} {local:%p}"
        if full:
            return f"{local:%b} {local.day}, {local.year}, {clock} {local:%Z}"
        # Inside the report the header already states the year and timezone.
        year = "" if local.year == generated.astimezone(zone).year else f", {local.year}"
        return f"{local:%b} {local.day}{year}, {clock}"

    def provenance(record):
        parts = []
        if record.get("source"):
            parts.append(escape(record["source"]))
        observed = record.get("observed_at")
        if observed:
            parts.append(escape(time_text(observed, full=False)))
        state = ""
        if "freshness_minutes" in record:
            if not observed:
                state = "Observation time unknown"
            else:
                age = (generated - timestamp(observed)).total_seconds()
                if age < -60:
                    state = "Observed after the report: verify clock"
                elif age > record["freshness_minutes"] * 60:
                    state = "Stale"
        if state:
            parts.append(f'<span class="freshness">{escape(state)}</span>')
        return '<div class="provenance">' + " · ".join(parts) + "</div>" if parts else ""

    def table(section):
        if "columns" not in section:
            return ""
        if not section["rows"]:
            return '<p class="empty">No records available.</p>'
        # A table of two columns wraps at phone width; wider tables scroll sideways under their first column.
        pair = len(section["columns"]) <= 2
        # A column is given room for its longest cell, so a scrolling table never wraps to a word a line.
        longest = [max(len(row[index]) for row in section["rows"]) for index in range(len(section["columns"]))]
        classes = ["" if pair or index == 0 or length <= 20 else ' class="text-column"' if length > 70 else ' class="phrase-column"'
                   for index, length in enumerate(longest)]
        heading = "".join(f'<th scope="col"{classes[index]}>{escape(column)}</th>' for index, column in enumerate(section["columns"]))
        rows = "".join("<tr>" + "".join(f"<td{classes[index]}>{linked(cell)}</td>" for index, cell in enumerate(row)) + "</tr>" for row in section["rows"])
        if pair:
            return f'<div class="table-region table-region-narrow"><table class="table-pair"><thead><tr>{heading}</tr></thead><tbody>{rows}</tbody></table></div>'
        return (f'<div class="table-region" tabindex="0" role="region" aria-label="{escape(section["title"])}">'
                f'<table><thead><tr>{heading}</tr></thead><tbody>{rows}</tbody></table></div>')

    def source_link(location):
        address = urlsplit(location)
        if address.scheme in {"http", "https"} and address.netloc:
            destination = page["resolve"](location) if page and page.get("resolve") else None
            return f'<a href="{escape(destination or location)}" rel="noreferrer">{escape(location)}</a>'
        return f"<code>{escape(location)}</code>"

    def link(location):
        """A link the author gave: web and Ribbon Field addresses open; a local path is shown to copy."""
        if location.startswith("agentcoord://"):
            return f'<a href="{escape(location)}">{escape(location)}</a>'
        return source_link(location)

    def named_link(label, location):
        address = urlsplit(location)
        if location.startswith("agentcoord://"):
            return f'<a href="{escape(location)}">{escape(label)}</a>'
        if address.scheme in {"http", "https"} and address.netloc:
            destination = page["resolve"](location) if page and page.get("resolve") else None
            opening = "" if destination else ' target="_blank"'
            return f'<a href="{escape(destination or location)}"{opening} rel="noreferrer noopener">{escape(label)}</a>'
        destination = page["resolve"](location) if page and page.get("resolve") else None
        if destination:
            return f'<a href="{escape(destination)}" rel="noreferrer">{escape(label)}</a>'
        return f'{escape(label)} <code>{escape(location)}</code>'

    blocks = Blocks(document, escape=escape, prose=prose, time_text=time_text, provenance=provenance, link=link,
                    generated=generated, zone=zone, previous=previous)
    assets = Path(__file__).resolve().parents[1] / "assets"
    # One quiet line under the title: the subject, then when the observations were assembled. A long subject folds away.
    # A served page is rendered when it is read, so it can leave out the current year; a portable file states it.
    current = bool(page) and generated.astimezone(zone).year == datetime.now(zone).year
    assembled = f'As of {escape(time_text(document["generated_at"], full=not current))} {escape(generated.astimezone(zone).strftime("%Z")) if current else ""}'.rstrip()
    subject = f'<p class="sheet-meta"><span class="subject">{escape(document["subject"])}</span><span>{assembled}</span></p>'
    if len(document["subject"]) > 100:
        subject = (f'<details class="subject-details"><summary>{escape(document["subject"][:60])}… (show the full subject)</summary>'
                   f'<p class="subject">{escape(document["subject"])}</p></details><p class="sheet-meta"><span>{assembled}</span></p>')
    if page:
        from review_pages import pwa_head
        base = escape(page["base"])
        head = (pwa_head(base) + f'<link rel="stylesheet" href="{base}/tokens.css"><link rel="stylesheet" href="{base}/style.css">'
                f'<link rel="stylesheet" href="{base}/review.css">'
                + "".join(f'<script src="{base}/{escape(name)}" defer></script>' for name in page["scripts"]))
    else:
        head = f'<style>{(assets / "tokens.css").read_text()}{(assets / "style.css").read_text()}</style>'
    root = (f' data-base="{escape(page["base"])}"' + (' data-sheet="true"' if page.get("sheet") else "")) if page else ""
    state_markup = blocks.state(include_confidence=False)
    confidence_markup = blocks.state_confidence()
    meta_source = {**compute_report_timing(document), **document, **(page.get("meta") or {} if page else {})}
    meta_parts = []
    if meta_source.get("domain") in DOMAINS:
        meta_parts.append(f'<span>{escape(DOMAINS[meta_source["domain"]])}</span>')
    meta_parts.append(f'<span>{assembled}</span>')
    is_brief = document.get("posture") == "brief"
    if meta_source.get("deadline"):
        try:
            meta_parts.append(f'<span><span class="tone-attention">Due {escape(time_text(meta_source["deadline"], full=False))}</span></span>')
        except ValueError:
            pass
    if is_brief and document.get("decisions"):
        meta_parts.append('<a class="decision-jump" href="#operation-decisions">Decision ↓</a>')
    header_meta = f'<p class="sheet-meta">{"".join(meta_parts)}</p>'
    spine_doc = document.get("spine")
    stats_html = ""
    if document.get("stats"):
        chips = "".join(
            f'<div class="spine-stat"><dt>{escape(s["label"])}</dt><dd>{escape(s["value"])}</dd></div>'
            for s in document["stats"] if isinstance(s, dict) and s.get("label") and s.get("value") is not None
        )
        if chips:
            stats_html = f'<dl class="spine-stats">{chips}</dl>'
    if isinstance(spine_doc, dict) and spine_doc.get("what") and spine_doc.get("why"):
        spine_rows = [
            f'<div class="spine-row"><dt>What</dt><dd>{prose(spine_doc["what"])}</dd></div>',
            f'<div class="spine-row"><dt>Why</dt><dd>{prose(spine_doc["why"])}</dd></div>',
        ]
        # A report that asks something states its call once, in the decision or the action below; a separately
        # written call can drift from it.
        if spine_doc.get("call") and not (document.get("decisions") or document.get("needs_you")):
            spine_rows.append(f'<div class="spine-row spine-row-call"><dt>Call</dt><dd>{prose(spine_doc["call"])}</dd></div>')
        assessment_markup = f'<section class="spine-section assessment" aria-label="At a glance"><dl class="spine-card">{"".join(spine_rows)}</dl>{stats_html}</section>'
    else:
        assessment_markup = f'<p class="assessment text">{prose(document["summary"])}</p>{stats_html}'
    primary_links = ""
    if document.get("links"):
        items = "".join(f'<li>{named_link(entry["label"], entry["location"])}</li>' for entry in document["links"])
        primary_links = f'<nav class="primary-links" aria-label="Key links"><ul class="primary-link-list">{items}</ul></nav>'
    icon = '<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns=\'http://www.w3.org/2000/svg\' viewBox=\'0 0 32 32\'%3E%3Crect width=\'32\' height=\'32\' rx=\'7\' fill=\'%232c56c4\'/%3E%3Ccircle cx=\'16\' cy=\'16\' r=\'6\' fill=\'%23ffffff\'/%3E%3C/svg%3E">'
    sheet_class = "sheet sheet-brief" if is_brief else "sheet"
    output = [f'<!doctype html><html lang="en"{root}><head><meta charset="utf-8">'
              f'<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
              f'<title>{escape(document["title"])}</title>{icon}{head}</head><body><main>',
              page["navigation"] if page else "",
              f'<article class="{sheet_class}"><header class="sheet-header"><h1>{escape(document["title"])}</h1>{state_markup}{header_meta}</header>',
              # The opening: what needs the reader and the assessment lead; on a wide page the measures stand beside them.
              '<div class="sheet-opening"><div class="sheet-lead">']
    response_mount = '<section id="item-response" class="response-panel{}" aria-label="Your response" hidden></section>'
    asks_here = report_ask(document) is not None
    if is_brief:
        # A brief introduces an unfamiliar subject: overview and primary links lead, then full written context and
        # options, with the single decision placed after the reader has the facts.
        output.append(assessment_markup)
        output.append(primary_links)
        output.append(blocks.changes())
        for notice in document.get("notices", []):
            output.append(f'<aside class="notice"><h2>{escape(notice["title"])}</h2><p class="text">{prose(notice["text"])}</p></aside>')
    else:
        # At-a-glance Spine leads first, then actionable tasks/decisions and recent changes.
        output.append(assessment_markup)
        output.append(primary_links)
        output.append(render_plan_diffs(document))
        output.append(blocks.needs_you())
        output.append(blocks.decisions())
        # The served page draws the response here when the report asks something; a report with a decision draws it
        # beside that decision instead. A report that asks nothing is read first, so its response follows the report.
        output.append(response_mount.format("") if page and asks_here else "")
        output.append(blocks.changes())
        for notice in document.get("notices", []):
            output.append(f'<aside class="notice"><h2>{escape(notice["title"])}</h2><p class="text">{prose(notice["text"])}</p></aside>')
        # The operation's asks follow the current work: open asks stand as rows, closed asks fold behind one control.
        output.append(page.get("after_current_work", "") if page else "")
        output.append(f'<footer class="report-context">{confidence_markup}{subject}</footer>')
    output.append('</div>')
    metric_details = []
    if document.get("metrics"):
        output.append(f'<aside class="measures-panel" aria-label="Measures"><h2 class="measures-heading">{blocks.measures_heading()}</h2><dl class="metrics">')
        for metric in document["metrics"]:
            detail = f'<dd class="detail text">{escape(metric["detail"])}</dd>' if metric.get("detail") else ""
            source = f'<dd>{provenance(metric)}</dd>' if provenance(metric) else ""
            value_class = "value qualitative" if len(str(metric["value"] or "")) > 18 else "value"
            output.append(f'<div class="metric"><dt>{escape(metric["label"])}</dt><dd class="{value_class}">{escape(metric["value"])}</dd>'
                          f'{blocks.metric_extras(metric)}</div>')
            if detail or source:
                metric_details.append(f'<div><dt>{escape(metric["label"])}</dt>{detail}{source}</div>')
        output.append('</dl></aside>')
    output.append('</div>')
    # After the opening come the evidence, the response fields, and the written sections. An interactive document
    # presents the same work, so beside one the written parts are kept and folded behind a single control.
    evidence, fields, written = [], [], []
    if metric_details:
        evidence.append('<section class="metric-evidence"><h2 class="section-heading">Measure details</h2>'
                        f'<dl>{"".join(metric_details)}</dl></section>')
    # The shape of the work: its phases, its calendar, its parallel lanes, and its numbers over time.
    evidence.extend([blocks.phases(), blocks.timeline(), blocks.workstreams(), blocks.charts()])
    if document.get("response_fields"):
        fields.append('<section id="status-response-fields"><h2 class="section-heading">Your responses</h2>'
                      '<noscript><p>Enable JavaScript to edit and save responses in this page.</p><dl class="response-questions">')
        for field in document["response_fields"]:
            fields.append(f'<dt>{escape(field["label"])}{" · Required" if field.get("required") else ""}</dt>'
                          f'<dd class="text">{escape(field.get("help", ""))}</dd>')
            if field["type"] == "choice":
                fields.append(f'<dd class="text">Choices: {escape(" / ".join(field["options"]))}</dd>')
        fields.append('</dl></noscript></section>')
    if document.get("actions"):
        written.append('<section><h2 class="section-heading">Next actions</h2><ol class="actions">')
        for action in document["actions"]:
            reason = f'<p class="text">{prose(action["reason"])}</p>' if action.get("reason") else ""
            status = action.get("status", "status not stated")
            state = ("settled" if status.lower().startswith(("done", "complete", "finished", "closed", "cancel"))
                     else "blocked" if "block" in status.lower() else "open")
            written.append(f'<li data-status="{state}"><p class="action-title">{escape(action["action"])}</p>'
                           f'<p class="action-owner">{escape(action["owner"])} · <span class="action-status">{escape(status)}</span></p>'
                           f'{reason}{provenance(action)}</li>')
        written.append('</ol></section>')
    for section_index, section in enumerate(document.get("sections", [])):
        heading = escape(section["title"])
        if section.get("collapsed"):
            written.append(f'<details><summary>{heading}</summary>')
        else:
            written.append(f'<section><h2 class="section-heading">{heading}</h2>')
        text = f'<p class="text">{prose(section["text"])}</p>' if section.get("text") else ""
        written.append(f'{text}{table(section)}{render_plan_diffs(section, nested=True, prefix=f"sections[{section_index}].")}{provenance(section)}')
        written.append('</details>' if section.get("collapsed") else '</section>')
    if document.get("sources"):
        if is_brief and len(document["sources"]) <= 8:
            items = "".join(f'<li>{named_link(source["label"], source["location"])}{provenance(source)}</li>'
                            for source in document["sources"])
            sources_html = f'<section class="brief-sources"><h2 class="section-heading">References</h2><ul class="link-list">{items}</ul></section>'
        else:
            rows = "".join(f'<div class="source"><p>{escape(source["label"])}</p>{source_link(source["location"])}{provenance(source)}</div>'
                           for source in document["sources"])
            sources_html = f'<details><summary>Sources</summary>{rows}</details>'
        if not is_brief:
            written.append(sources_html)
    else:
        sources_html = ""
    embedded = page.get("after_responses") if page else ""
    if is_brief:
        # Context and options come first (never hidden behind a disclosure), then any supplementary interactive view,
        # then the single decision/response block, then references and provenance.
        output.extend(written + evidence + fields)
        if embedded:
            output.append(embedded)
        output.append(render_plan_diffs(document))
        output.append(blocks.needs_you())
        output.append(blocks.decisions())
        output.append(response_mount.format("") if page and asks_here else "")
        output.append(page.get("after_current_work", "") if page else "")
        if sources_html:
            output.append(sources_html)
        output.append(f'<footer class="report-context">{confidence_markup}{subject}</footer>')
    elif embedded:
        folded = "\n".join(part for part in evidence + written if part)
        output.extend(fields)
        output.append(embedded)
        if folded:
            from review_pages import written_report
            output.append(written_report(folded))
    else:
        output.extend(evidence + fields + written)
    output.append(response_mount.format(" response-after") if page and not asks_here else "")
    output.append('</article>')
    if page:
        configuration = json.dumps(page["configuration"], ensure_ascii=True).replace("<", "\\u003c")
        output.append(f'<script type="application/json" id="status-configuration">{configuration}</script>')
    output.append('</main>')
    if document.get("response_fields") and not page:
        output.append('<script>' + response_script(document, connection) + '</script>')
    output.append('</body></html>')
    return "\n".join(output)


def previous_versions(document, *, workspace, agent=None, thread_id=None, operation=None, root=None, limit=20):
    """Earlier versions of the operation this document will join, newest first, as validated documents."""
    from status_store import StatusError, StatusReports, operation_identity
    origin = {"workspace": str(workspace), "agent": agent or None, "thread_id": thread_id or None}
    if operation:
        origin["operation"] = operation
    identity = operation_identity({"origin": origin, "title": document["title"]})
    reports = StatusReports(root)
    try:
        versions = next((o["versions"] for o in reports.operations()["operations"] if o["id"] == identity), [])
    except (StatusError, OSError):
        return []
    documents = []
    for version in versions[:limit]:
        try:
            earlier = reports.document(version["id"])
        except (StatusError, OSError, ValueError):
            continue
        if earlier is not None:
            documents.append(earlier)
    return documents


def _print_report_checks(blocking, advisory, *, forced=False):
    if blocking:
        heading = ("Report checks (blocking issues overridden with --force; see references/decision-packet.md and references/briefing.md):"
                   if forced else
                   "Report checks FAILED (blocking; fix before publishing or pass --force; see references/decision-packet.md and references/briefing.md):")
        print(heading, file=sys.stderr)
        for line in blocking:
            print(f"- [BLOCKING] {line}", file=sys.stderr)
    if advisory:
        print("Report checks (advisory; see references/decision-packet.md and references/briefing.md):", file=sys.stderr)
        for line in advisory:
            print(f"- {line}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("document", type=Path)
    parser.add_argument("--output", type=Path, help="Output HTML path (required unless --check is set)")
    parser.add_argument("--workspace", default=os.getcwd(), help="Origin workspace shown in the shared Status inbox")
    parser.add_argument("--agent", help="Stable agent name, when known")
    parser.add_argument("--provider", help="Producing provider, when known")
    parser.add_argument("--thread-id", default=os.environ.get("AGENT_COORD_SESSION_ID") or os.environ.get("CODEX_THREAD_ID"))
    parser.add_argument("--operation", help="Stable operation key; later reports with the same key become new versions of one living report. "
                        "Defaults to the workspace with the agent name, then the conversation.")
    parser.add_argument("--brief", action="store_true", help="Render and validate as a context-first Brief (explanation and options precede the single decision)")
    parser.add_argument("--no-register", action="store_true", help="Build a preview or test fixture without adding it to the inbox")
    parser.add_argument("--check", action="store_true", help="Validate and run report checks without writing HTML or registering")
    parser.add_argument("--force", action="store_true", help="Build and publish despite blocking report checks (explain why in the conversation)")
    parser.add_argument("--viewer-url", default=os.environ.get("AGENT_STATUS_URL", "http://127.0.0.1:8766"), help="Local Status service used by the portable page's response editor")
    from register_status import add_interactive_arguments, inbox_directory, interactive_arguments, register
    from item_marks import add_withhold_arguments, publication_withhold
    add_interactive_arguments(parser)
    add_withhold_arguments(parser)
    args = parser.parse_args()
    if not args.check and args.output is None:
        parser.error("the following arguments are required: --output")
    if args.no_register and (args.interactive or args.embed):
        parser.error("--interactive and --embed belong to the registered report; they have no effect with --no-register.")
    try:
        withhold = publication_withhold(args)
        if withhold is not None and args.no_register:
            raise ValueError("--withhold requires a registered report.")
        document = json.loads(args.document.read_text(encoding="utf-8"))
        if args.brief:
            document["posture"] = "brief"
        validate(document)
        previous = [] if args.no_register else previous_versions(
            document, workspace=args.workspace, agent=args.agent, thread_id=args.thread_id, operation=args.operation)
    except (ValueError, KeyError, OSError) as error:
        parser.error(str(error))
    from report_checks import check_report_gates
    blocking, advisory = check_report_gates(document, operation=bool(args.operation or previous))
    if args.check:
        _print_report_checks(blocking, advisory, forced=False)
        if not blocking and not advisory:
            print("Report checks passed.")
        sys.exit(2 if blocking else 0)
    if blocking and not args.force:
        _print_report_checks(blocking, advisory, forced=False)
        sys.exit(2)
    try:
        result = render(document, previous=previous)
    except (ValueError, KeyError, OSError) as error:
        parser.error(str(error))
    _print_report_checks(blocking, advisory, forced=args.force)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(result, encoding="utf-8")
    print(args.output.resolve())
    if not args.no_register:
        try:
            identifier = register(document, result, workspace=args.workspace, agent=args.agent,
                                  provider=args.provider, thread_id=args.thread_id, viewer_url=args.viewer_url,
                                  operation=args.operation, withhold=withhold, **interactive_arguments(args, inbox_directory()))
        except (ValueError, OSError) as error:
            parser.error(str(error))
        if document.get("response_fields"):
            from response_access import connection
            result = render(document, connection(inbox_directory(), identifier, args.viewer_url), previous=previous)
            args.output.write_text(result, encoding="utf-8")
        print(f"Status inbox receipt: {identifier}")
        # Lead with the address that opens on every device; the address on this Mac is the fallback.
        from status_server import DEFAULT_PORT, saved_public_url
        public, local = saved_public_url(inbox_directory()), f"http://127.0.0.1:{DEFAULT_PORT}/reports/{identifier}"
        if public:
            print(f"Review page: {public}/reports/{identifier}")
            print(f"Review page (this Mac only): {local}")
        else:
            print(f"Review page: {local}")


if __name__ == "__main__":
    main()
