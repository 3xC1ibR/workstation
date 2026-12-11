#!/usr/bin/env python3
"""Measure retained local subscription activity and provider quota observations."""
from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
from zoneinfo import ZoneInfo

PROVIDER_NAMES = {"codex": "OpenAI Codex", "claude": "Anthropic Claude", "antigravity": "Google Antigravity",
                  "muse": "Meta Muse", "kimi": "Kimi"}
PROVIDERS = tuple(PROVIDER_NAMES)
DAY = 86400
TOKEN_FIELDS = ("uncached_input", "cache_read", "cache_write", "output", "reasoning")
TIME_ZONE = "America/Chicago"
SAFE_LABEL = re.compile(r"^[a-zA-Z0-9._ /+:·()\-]{1,100}$")


def label(value, default="Unknown"):
    return value if isinstance(value, str) and SAFE_LABEL.fullmatch(value) else default


def epoch(value):
    if type(value) in (int, float):
        return float(value) if 0 < value < 100_000_000_000 else None
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.timestamp() if parsed.tzinfo else None
        except ValueError:
            return None
    return None


def iso(value, zone=timezone.utc):
    return datetime.fromtimestamp(value, zone).isoformat(timespec="seconds") if value else None


def number(value):
    return value if type(value) is int and value >= 0 else None


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()[:24]


def object_value(value):
    return value if isinstance(value, dict) else {}


@contextmanager
def database(path):
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("BEGIN")
        yield connection
    finally:
        connection.close()


def table_exists(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()


@dataclass(frozen=True)
class Meter:
    provider: str
    source: str
    native: str
    record: str
    observed: float
    model: str
    workspace: str
    uncached_input: int | None
    cache_read: int | None
    cache_write: int | None
    output: int | None
    reasoning: int | None = None
    cache_write_1h: int | None = None
    access: str = "Unverified"
    turn: str = ""
    parent: str = ""
    origin: str = ""
    request_aggregate: bool = False


@dataclass(frozen=True)
class Window:
    provider: str
    pool: str
    name: str
    observed: float
    reset: float | None
    used: float | None
    source: str
    plan: str
    stale: bool = False
    minutes: int | None = None
    account: str = ""
    state: str = "observed"


@contextmanager
def transcript(path):
    if path.suffix != ".zst":
        with path.open("rb") as stream:
            yield stream
        return
    executable = shutil.which("zstd")
    if not executable:
        raise OSError("zstd is required for compressed rollouts")
    with subprocess.Popen([executable, "-dc", "--", str(path)], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process:
        try:
            yield process.stdout
        except BaseException:
            process.kill()
            raise
        if process.wait():
            raise OSError("Compressed rollout could not be decoded")


def records(stream, audit, markers):
    for position, line in enumerate(stream, 1):
        if not any(marker in line[:384] for marker in markers):
            continue
        try:
            row = json.loads(line)
        except ValueError:
            audit["invalid candidate records"] += 1
            continue
        if isinstance(row, dict):
            yield position, row


def source_files(root, patterns, cutoff, audit):
    if not root.is_dir():
        audit["missing roots"] += 1
        return []
    paths = sorted({path for pattern in patterns for path in root.rglob(pattern)})
    selected = []
    for path in paths:
        try:
            if cutoff is not None and path.stat().st_mtime < cutoff:
                audit["files before modification-time gate"] += 1
            else:
                selected.append(path)
        except OSError:
            audit["unreadable files"] += 1
    audit["files found"] += len(paths)
    audit["files selected"] += len(selected)
    return selected


def relative_window(provider, pool, title, observed, reset, used, source, plan,
                    stale=False, minutes=None, account=""):
    if type(used) not in (int, float) or not 0 <= used <= 100:
        used = None
    title = label(title)
    minutes = number(minutes)
    if not minutes:
        minutes = 10080 if "weekly" in title.lower() else 300 if "5-hour" in title.lower() else None
    return Window(provider, label(pool), label(title), observed, epoch(reset), used,
                  source, label(plan), stale, minutes, account)


def codex_windows(payload, observed, account):
    limits = object_value(payload.get("rate_limits"))
    pool = label(limits.get("limit_id"), "codex")
    for slot in ("primary", "secondary"):
        data = object_value(limits.get(slot))
        if not data:
            continue
        length = number(data.get("window_minutes"))
        title = {300: "5-hour", 10080: "Weekly"}.get(length, slot.title())
        if pool != "codex":
            title = f"{pool} · {title}"
        yield relative_window("codex", f"{pool}:{slot}", title, observed, data.get("resets_at"),
                              data.get("used_percent"), "Codex rollout", limits.get("plan_type"),
                              minutes=length, account=account)


COUNTERS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens", "total_tokens")


def codex_meter(last, total, previous, includes_reasoning, audit):
    if total and total == previous:
        audit["unchanged cumulative counters"] += 1
        return None
    counts = {key: number(last.get(key)) for key in COUNTERS}
    if previous and all(number(total.get(key)) is not None and number(previous.get(key)) is not None
                        for key in COUNTERS):
        delta = {key: total[key] - previous[key] for key in COUNTERS}
        if all(value >= 0 for value in delta.values()):
            # A cumulative increment can span multiple requests. Price only
            # rows known to be single requests and never put a gap in one turn.
            expected = dict(counts)
            if includes_reasoning is False and expected["output_tokens"] is not None:
                expected["output_tokens"] += expected["reasoning_output_tokens"] or 0
            if delta != counts and delta != expected:
                audit["request and cumulative increment disagree"] += 1
        else:
            audit["counter reset"] += 1
    raw_input, cache_read, output, reasoning, raw_total = (counts[key] for key in COUNTERS)
    if raw_input is None or output is None:
        return None
    if includes_reasoning is False or (raw_total is not None and reasoning
                                       and raw_total == raw_input + output + reasoning):
        output += reasoning or 0
    uncached = raw_input - cache_read if cache_read is not None and cache_read <= raw_input else None
    if uncached is None and cache_read is not None:
        audit["invalid cache split"] += 1
        cache_read = None
    return uncached, cache_read, 0, output, reasoning


def scan_codex(paths, metadata, begin, end, audit):
    meters, windows = [], []
    sessions, inherited = set(), set()
    markers = (b'"session_meta"', b'"turn_context"', b'"token_count"', b'"model_reroute"')
    preferred = {str(value["rollout_path"]) for value in metadata.values()}
    parents = {}
    for path in sorted(paths, key=lambda p: (str(p) not in preferred, p.suffix == ".zst", p)):
        native = model = workspace = turn = parent = account = ""
        source_type, plan, previous, metadata_time, history_boundary = "", None, {}, None, None
        file_meters, file_windows = [], []
        try:
            with transcript(path) as stream:
                for position, record in records(stream, audit, markers):
                    payload = object_value(record.get("payload"))
                    kind = record.get("type")
                    stamp = epoch(record.get("timestamp"))
                    if kind == "session_meta":
                        if native:
                            continue
                        native = payload.get("id") or ""
                        if not isinstance(native, str) or not native or native in sessions:
                            if native in sessions:
                                audit["duplicate rollout copies"] += 1
                            break
                        saved = metadata.get(native, {})
                        model = label(saved.get("model"))
                        workspace = payload.get("cwd") or saved.get("cwd") or ""
                        parent = (payload.get("forked_from_id") or payload.get("forked_from")
                                  or payload.get("parent_thread_id") or "")
                        parent = parent if isinstance(parent, str) else ""
                        metadata_time = epoch(payload.get("timestamp")) or stamp
                        history_boundary = number(payload.get("subagent_history_start_ordinal"))
                        if isinstance(payload.get("history_base"), dict):
                            history_boundary = number(payload["history_base"].get("end_ordinal_exclusive"))
                        identity = payload.get("creator_account_id") or saved.get("creator_account_id")
                        account = digest(identity) if isinstance(identity, str) else ""
                        source_type = payload.get("model_provider") or saved.get("model_provider") or ""
                        continue
                    if not native or stamp is None or stamp >= end:
                        continue
                    if kind == "turn_context":
                        model = label(payload.get("model"), model or "Unknown")
                        turn = payload.get("turn_id") or ""
                        workspace = payload.get("cwd") or workspace
                        continue
                    event = payload.get("type")
                    if event == "model_reroute":
                        model = label(payload.get("to_model") or payload.get("to"), model or "Unknown")
                    if kind != "event_msg" or event != "token_count":
                        continue
                    plan = object_value(payload.get("rate_limits")).get("plan_type") or plan
                    info = object_value(payload.get("info"))
                    total = object_value(info.get("total_token_usage"))
                    last = object_value(info.get("last_token_usage"))
                    if stamp < begin:
                        if total:
                            previous = total
                        continue
                    ordinal = number(record.get("ordinal"))
                    copied = bool(parent and ((history_boundary is not None and ordinal is not None
                                               and ordinal < history_boundary)
                                              or (metadata_time is not None and stamp < metadata_time)))
                    if copied:
                        if total:
                            previous = total
                        audit["copied fork observations excluded"] += 1
                        continue
                    file_windows.extend(codex_windows(payload, stamp, account))
                    if not last:
                        if total:
                            previous = total
                        continue
                    counts = codex_meter(last, total, previous, info.get("last_usage_includes_reasoning"), audit)
                    if total:
                        previous = total
                    if counts is None or not any(counts):
                        continue
                    signature = digest(json.dumps([stamp, last], sort_keys=True))
                    membership = ("Subscription indicated" if plan in {"pro", "plus", "team", "business", "enterprise", "edu"} and source_type == "openai"
                                  else "Other endpoint" if source_type and source_type != "openai"
                                  else "Unverified")
                    file_meters.append(Meter("codex", "Codex rollout", native, signature, stamp, model,
                                             workspace, *counts, access=membership, turn=turn, parent=parent))
        except (OSError, ValueError, TypeError):
            audit["unreadable or incomplete rollouts"] += 1
        if native and native not in sessions:
            sessions.add(native)
            parents[native] = parent
            meters.extend(file_meters)
            windows.extend(file_windows)
    events = {(item.native, item.record) for item in meters}
    for item in meters:
        ancestor = item.parent
        visited = {item.native}
        while ancestor and ancestor not in visited:
            if (ancestor, item.record) in events:
                inherited.add((item.native, item.record))
                break
            visited.add(ancestor)
            ancestor = parents.get(ancestor)
    audit["duplicate ancestor observations excluded"] += len(inherited)
    audit["sessions read"] = len(sessions)
    return [item for item in meters if (item.native, item.record) not in inherited], windows


def claude_cache_write(usage):
    details = object_value(usage.get("cache_creation"))
    hour = number(details.get("ephemeral_1h_input_tokens"))
    short = number(details.get("ephemeral_5m_input_tokens"))
    total = number(usage.get("cache_creation_input_tokens"))
    if total == 0:
        return 0, 0
    if total is None and hour is not None and short is not None:
        return hour + short, hour
    return total, hour if hour is not None and short is not None and hour + short == total else None


def scan_claude(paths, begin, end, audit):
    candidates, windows = {}, []
    for path in paths:
        try:
            with transcript(path) as stream:
                for position, row in records(stream, audit, (b'"assistant"',)):
                    if row.get("type") != "assistant":
                        continue
                    stamp = epoch(row.get("timestamp"))
                    if stamp is None or not begin <= stamp < end:
                        continue
                    limit = object_value(row.get("quotaLimits"))
                    limit_type = limit.get("rateLimitType")
                    if limit.get("status") == "rejected" and limit_type in {
                            "five_hour", "seven_day", "seven_day_overage_included"}:
                        window = relative_window("claude", limit_type, {
                            "five_hour": "5-hour", "seven_day": "Weekly",
                            "seven_day_overage_included": "Weekly with overage",
                        }[limit_type], stamp, limit.get("resetsAt"), None, "Claude project log", "Unknown")
                        windows.append(replace(window, state="rejected"))
                    message = object_value(row.get("message"))
                    usage = object_value(message.get("usage"))
                    model = label(message.get("model"))
                    if not usage or model == "<synthetic>" or message.get("model") == "<synthetic>":
                        continue
                    event = message.get("id")
                    if not isinstance(event, str) or not event:
                        audit["usage records without a message identifier"] += 1
                        continue
                    native = row.get("sessionId") or path.stem
                    write, hour = claude_cache_write(usage)
                    details = object_value(usage.get("output_tokens_details"))
                    reasoning = number(details.get("thinking_tokens"))
                    if reasoning is None:
                        reasoning = number(usage.get("reasoning_output_tokens"))
                    meter = Meter("claude", "Claude project log", native, event, stamp, model, row.get("cwd") or "",
                                  number(usage.get("input_tokens")), number(usage.get("cache_read_input_tokens")),
                                  write, number(usage.get("output_tokens")), reasoning, hour)
                    if not any(getattr(meter, field) for field in TOKEN_FIELDS):
                        continue
                    # Earliest serialization identifies the original session. Later
                    # serializations can carry the terminal streaming usage counters.
                    rank = (not not message.get("stop_reason"), meter.output or 0,
                            sum(getattr(meter, field) is not None for field in TOKEN_FIELDS))
                    old = candidates.get(event)
                    if old:
                        audit["repeated message serializations"] += 1
                        first, best, best_rank = old
                        first = min((first, meter), key=lambda item: (item.observed, item.native))
                        if rank > best_rank:
                            best, best_rank = meter, rank
                    else:
                        first, best, best_rank = meter, meter, rank
                    candidates[event] = first, best, best_rank
        except (OSError, TypeError, ValueError):
            audit["unreadable or incomplete project logs"] += 1
    return ([replace(best, native=first.native, workspace=first.workspace, observed=first.observed)
             for first, best, _ in candidates.values()], windows)


def protobuf_varint(payload, offset):
    value = 0
    for shift in range(0, 64, 7):
        if offset >= len(payload):
            break
        byte = payload[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, offset
    raise ValueError("Incomplete protobuf integer")


def protobuf_fields(payload):
    offset = 0
    while offset < len(payload):
        tag, offset = protobuf_varint(payload, offset)
        number, wire_type = divmod(tag, 8)
        if not number:
            raise ValueError("Invalid protobuf field number")
        if wire_type == 0:
            value, offset = protobuf_varint(payload, offset)
        elif wire_type == 2:
            length, offset = protobuf_varint(payload, offset)
            value = payload[offset : offset + length]
            offset += length
        elif wire_type in (1, 5):
            value = None
            offset += 8 if wire_type == 1 else 4
        else:
            raise ValueError("Unsupported protobuf wire type")
        if offset > len(payload):
            raise ValueError("Truncated protobuf field")
        yield number, wire_type, value


def _generation_usage(payload):
    step_indices = []
    generation = ()
    for number, wire_type, value in protobuf_fields(memoryview(payload)):
        if number == 1 and wire_type == 2:
            generation = value
        elif number == 2 and wire_type == 2:
            offset = 0
            while offset < len(value):
                index, offset = protobuf_varint(value, offset)
                step_indices.append(index)
        elif number == 2 and wire_type == 0:
            step_indices.append(value)
    for number, wire_type, value in protobuf_fields(generation):
        if number == 4 and wire_type == 2:
            counters = {field: count for field, kind, count in protobuf_fields(value) if kind == 0}
            break
    else:
        return (), None

    # Field names are declared in the installed agy protobuf descriptor.
    # Requiring the output split to reconcile guards against a changed layout.
    input_tokens = counters.get(2, 0)
    output_tokens = counters.get(3, 0)
    cache_read_tokens = counters.get(5, 0)
    thinking_tokens = counters.get(9, 0)
    response_tokens = counters.get(10, 0)
    if not any((input_tokens, cache_read_tokens, output_tokens)):
        return (), None
    if thinking_tokens + response_tokens != output_tokens:
        return (), None
    return step_indices, (input_tokens, cache_read_tokens, output_tokens, thinking_tokens)


def read_reasoning_usage(database_path: Path) -> dict[int, tuple[int, int, int, int]]:
    """Return step index to (uncached input, cache read, output, thinking).

    Match the first three counters against the transcript before using the
    reasoning counter. Total output already includes thinking.
    """
    if not database_path.is_file():
        return {}
    results = {}
    ambiguous_steps = set()
    with database(database_path) as connection:
        for (payload,) in connection.execute("SELECT data FROM gen_metadata WHERE length(data) <= 1000000"):
            try:
                steps, counters = _generation_usage(payload)
            except (TypeError, ValueError):
                continue
            if counters is None:
                continue
            for step in steps:
                previous = results.setdefault(step, counters)
                if previous != counters:
                    ambiguous_steps.add(step)
    for step in ambiguous_steps:
        results.pop(step, None)
    return results


def antigravity_workspace(path, native):
    base = path.parents[4] / "conversations" / native
    try:
        value = object_value(json.loads(base.with_suffix(".meta").read_text())).get("cwd")
        if isinstance(value, str):
            return value
    except (OSError, ValueError):
        pass
    metadata = base.with_suffix(".db")
    if not metadata.is_file():
        return ""
    try:
        with database(metadata) as db:
            row = db.execute("SELECT data FROM trajectory_metadata_blob WHERE id='main'").fetchone()
        if not row or not isinstance(row[0], bytes) or len(row[0]) > 1_000_000:
            return ""
        candidates = {value.decode() for field, kind, value in protobuf_fields(row[0])
                      if field == 7 and kind == 2 and value.startswith(b"/")}
        return candidates.pop() if len(candidates) == 1 else ""
    except (IndexError, OSError, ValueError, sqlite3.Error):
        return ""


def scan_antigravity(sources, begin, end, audit):
    meters = {}
    for source, paths in sources.items():
        for path in paths:
            if len(path.parents) < 4 or path.parent.parent.name != ".system_generated" or path.parents[3].name != "brain":
                continue
            native = path.parents[2].name
            workspace = antigravity_workspace(path, native)
            try:
                reading = read_reasoning_usage(path.parents[4] / "conversations" / f"{native}.db")
            except (OSError, sqlite3.Error):
                audit["unavailable reasoning databases"] += 1
                reading = {}
            try:
                with transcript(path) as stream:
                    for _, row in records(stream, audit, (b'"PLANNER_RESPONSE"', b'"CHECKPOINT"')):
                        is_model = row.get("source") == "MODEL" and row.get("type") == "PLANNER_RESPONSE"
                        is_checkpoint = row.get("source") == "SYSTEM" and row.get("type") == "CHECKPOINT"
                        if not is_model and not is_checkpoint:
                            continue
                        stamp, step = epoch(row.get("created_at")), number(row.get("step_index"))
                        if stamp is None or not begin <= stamp < end or step is None:
                            continue
                        model = label(row.get("model")) if is_model else "System checkpoint"
                        meter = Meter("antigravity", source, native, str(step), stamp, model, workspace,
                                      number(row.get("input_tokens")), number(row.get("cache_read_tokens")),
                                      0, number(row.get("output_tokens")))
                        if not any(getattr(meter, field) for field in TOKEN_FIELDS):
                            continue
                        counts = reading.get(step) if is_model else None
                        if counts:
                            if counts[:3] == (meter.uncached_input, meter.cache_read, meter.output):
                                meter = replace(meter, reasoning=counts[3])
                                audit["reasoning counters reconciled"] += 1
                            else:
                                audit["reasoning counters disagreed with transcript"] += 1
                        key = (native, step, is_model)
                        if key in meters:
                            audit["repeated native steps"] += 1
                        else:
                            meters[key] = meter
            except (OSError, TypeError, ValueError):
                audit["unreadable or incomplete transcripts"] += 1
    return list(meters.values())


KIMI_WIRE_COUNTERS = ("inputOther", "inputCacheRead", "inputCacheCreation", "output")
KIMI_LEGACY_COUNTERS = ("input_other", "input_cache_read", "input_cache_creation", "output")


def kimi_model(value):
    name = label(value).casefold().removeprefix("kimi-code/")
    return {"k2.8 preview": "kimi-for-coding", "kimi-k2.8-preview": "kimi-for-coding",
            "k2.7 code highspeed": "kimi-for-coding-highspeed"}.get(name, name if name != "unknown" else "Unknown")


def kimi_journal(path, begin, end, audit):
    modern = path.parent.parent.name == "agents"
    session = path.parents[2] if modern else path.parent
    agent = path.parent.name if modern else "main"
    try:
        state = object_value(json.loads((session / "state.json").read_text()))
    except (OSError, ValueError):
        state = {}
    native = session.name
    workspace = state.get("cwd") if isinstance(state.get("cwd"), str) else ""
    measurements = []
    fork_boundary = False
    with path.open("rb") as stream:
        if modern:
            header = object_value(json.loads(next(stream, b"")))
            if header.get("type") != "metadata" or header.get("protocol_version") != "1.5":
                audit["unsupported wire version"] += 1
                return []
        for position, row in records(stream, audit, (b'"usage.record"', b'"forked"') if modern else (b'"StatusUpdate"',)):
            if modern:
                if row.get("type") == "forked" and row.get("agentId") == agent:
                    fork_boundary = True
                    measurements.clear()
                    continue
                if (row.get("type") != "usage.record" or row.get("agentId") != agent
                        or row.get("usageScope") not in {"turn", "session"}):
                    continue
                stamp = row.get("time")
                observed = epoch(stamp / 1000) if type(stamp) in (int, float) else None
                model = row.get("model")
                usage, keys = object_value(row.get("usage")), KIMI_WIRE_COUNTERS
                identity = f"{native}:{agent}:{position}:{stamp}"
                source = "Kimi Code wire 1.5"
            else:
                message = object_value(row.get("message"))
                if message.get("type") != "StatusUpdate":
                    continue
                detail = object_value(message.get("payload"))
                if not detail.get("token_usage"):
                    continue
                observed = epoch(row.get("timestamp"))
                model = detail.get("model") or row.get("model")
                usage, keys = object_value(detail.get("token_usage")), KIMI_LEGACY_COUNTERS
                message_id = detail.get("message_id")
                identity = (f"legacy:{message_id}" if isinstance(message_id, str) and message_id
                            else f"{native}:{position}:{observed}")
                source = "Kimi CLI legacy wire"
            if observed is None:
                audit["requests missing valid timestamps"] += 1
                continue
            if not begin <= observed < end:
                continue
            counters = tuple(number(usage.get(key)) for key in keys)
            if not any(counters):
                audit["requests without measured usage"] += 1
                continue
            measurements.append(Meter("kimi", source, native, identity, observed, kimi_model(model),
                                      workspace, *counters))
    if state.get("forkedFrom") and not fork_boundary and modern:
        audit["fork journals missing their boundary"] += 1
        return []
    return measurements


def scan_kimi(paths, begin, end, audit):
    measured = {}
    for path in sorted(paths):
        try:
            for meter in kimi_journal(path, begin, end, audit):
                prior = measured.get(meter.record)
                if prior is not None:
                    audit["duplicate requests"] += 1
                    if prior.workspace or not meter.workspace:
                        continue
                measured[meter.record] = meter
        except (OSError, ValueError):
            audit["unreadable journals"] += 1
    audit["metered requests"] = len(measured)
    return list(measured.values())


def scan_muse(path, begin, end, audit):
    """Use timestamped Ribbon Field completions and exclude cumulative observations."""
    if not path.is_file():
        audit["missing database"] += 1
        return []
    meters = {}
    with database(path) as db:
        if not table_exists(db, "thread_usage_samples"):
            audit["missing usage table"] += 1
            return []
        for row in db.execute("""
            SELECT thread_id,native_id,event_id,model,observed_at,totals_json
            FROM thread_usage_samples
            WHERE provider='muse' AND kind='delta' AND scope='direct' AND source_key='muse:completions'
              AND observed_at>=? AND observed_at<?
            ORDER BY observed_at,thread_id
        """, (begin, end)):
            try:
                usage = object_value(json.loads(row["totals_json"]))
            except ValueError:
                audit["invalid completion counters"] += 1
                continue
            cache, write, incoming = (number(usage.get(key)) for key in
                                      ("cached_input_tokens", "cache_write_input_tokens", "input_tokens"))
            uncached = incoming - cache - write if None not in (cache, write, incoming) else None
            identity = f"{row['native_id']}:{row['event_id']}"
            if identity in meters:
                audit["duplicate requests"] += 1
                continue
            meters[identity] = Meter("muse", "Ribbon Field Muse completion", row["native_id"], identity,
                                     row["observed_at"], label(row["model"]), "", number(uncached), cache, write,
                                     number(usage.get("output_tokens")), number(usage.get("reasoning_output_tokens")),
                                     parent=row["thread_id"])
    audit["metered requests"] = len(meters)
    return list(meters.values())


def quota_packet(packet, source):
    packet = object_value(packet)
    provider = packet.get("provider")
    observed = epoch(packet.get("observed_at")) or epoch(packet.get("checked_at"))
    if provider not in PROVIDERS or observed is None:
        return []
    return [relative_window(provider, row.get("id"), row.get("label"), observed, row.get("resets_at"),
                            row.get("used_percent"), source, packet.get("plan"),
                            bool(packet.get("stale")) or packet.get("state") != "ready")
            for row in packet.get("windows", []) if isinstance(row, dict)]


def antigravity_cli_windows(packet, observed):
    data = object_value(object_value(packet.get("command")).get("data"))
    for group in data.get("groups", []):
        for row in group.get("buckets", []):
            remaining = row.get("remaining_fraction")
            used = 100 * (1 - remaining) if type(remaining) in (int, float) else None
            length = str(row.get("window", ""))
            pool = label(row.get("id"))
            pool_name = "Gemini" if pool.startswith("gemini") else "Claude and GPT" if pool.startswith("3p") else pool
            title = f"{pool_name} · {'Weekly' if 'weekly' in pool else '5-hour' if '5h' in pool else length}"
            yield relative_window("antigravity", pool, title, observed, row.get("reset_time"), used,
                                  "Antigravity CLI", data.get("tier"))


def refresh_windows(audit, refresh_ribbon=True):
    windows = []
    if refresh_ribbon:
        for provider in PROVIDERS:
            try:
                response = subprocess.run(["agent-coord", "thread", "provider-limits", "--client", provider,
                                           "--wait", "30"], capture_output=True, check=True, timeout=38)
                packet = object_value(json.loads(response.stdout))
                result = object_value(packet.get("result")).get("provider")
                windows.extend(quota_packet(result, "Ribbon Field live"))
                if not result:
                    audit[f"{provider} live responses unavailable"] += 1
            except (OSError, subprocess.SubprocessError, ValueError):
                audit[f"{provider} live reads failed"] += 1
    try:
        response = subprocess.run(["agy", "usage", "--json"], capture_output=True, check=True, timeout=30)
        windows.extend(antigravity_cli_windows(json.loads(response.stdout), datetime.now(timezone.utc).timestamp()))
    except (OSError, subprocess.SubprocessError, ValueError):
        audit["Antigravity CLI live reads failed"] += 1
    return windows


def configured_project(workspace, domain, project_root):
    path = Path(workspace) if isinstance(workspace, str) else Path()
    domain = label(domain)
    try:
        parts = path.relative_to(project_root).parts
    except ValueError:
        parts = ()
    if parts:
        if parts[0] in {"apps", "personal-apps"}:
            if len(parts) > 1 and parts[1] == "quizlet":
                return "quizlet", domain
            return "personal-apps", label(parts[1]) if len(parts) > 1 else domain
        if parts[0] in {"agent-coord", "agent-coord-web"}:
            return "agent-coord", domain
        if parts[0] in {".agent-os", "agent-os", "agent-os-core"}:
            return "agent-os", domain
        if parts[0] in {"holdco", "quizlet"}:
            return parts[0], domain
        if parts[0] not in {"tmp", "out", ".archive", ".dormant"}:
            return "other", domain if domain != "Unknown" else label(parts[0])
    aliases = {"ribbon field": "agent-coord", "agent-coord": "agent-coord", "holdco": "holdco",
               "quizlet": "quizlet", "personal-apps": "personal-apps", "agent-os": "agent-os"}
    return aliases.get(domain.lower(), "other" if workspace else "unknown"), domain


def activity_origin(native_origin, scheduled, workspace, project_root):
    if scheduled or native_origin == "schedule":
        return "Standing/proactive"
    if native_origin == "user":
        return "User-initiated"
    if configured_project(workspace, "", project_root)[0] == "agent-os":
        return "Standing/proactive workspace"
    if native_origin in ("coordination", "dispatch"):
        return "Coordination/dispatch"
    return "Unknown"


def load_ribbon(path, begin, end, source_audit):
    threads, native_threads, turns, windows = {}, {}, defaultdict(list), []
    if not path.exists():
        source_audit["missing database"] = 1
        return threads, native_threads, turns, windows, {}
    with database(path) as db:
        for row in db.execute("""SELECT w.thread_id, COALESCE(NULLIF(w.project_cwd,''), n.cwd,
                    b.cwd, p.root, '') AS cwd, w.domain, COALESCE(b.client,s.client) AS provider
                    FROM work_threads w LEFT JOIN browser_sessions b USING(thread_id)
                    LEFT JOIN sessions s ON w.thread_id=s.session_id
                    LEFT JOIN work_projects p ON p.id=w.project_id
                    LEFT JOIN thread_organization o USING(thread_id)
                    LEFT JOIN named_projects n ON n.id=o.project_id"""):
            threads[row["thread_id"]] = dict(row)
        for provider in ("claude", "antigravity", "kimi", "muse"):
            if not table_exists(db, provider + "_sessions"):
                continue
            columns = "native_id" if provider == "claude" else "native_id,native_session_id"
            for row in db.execute(f"SELECT thread_id,{columns} FROM {provider}_sessions"):
                for identifier in tuple(row)[1:]:
                    if identifier:
                        native_threads[provider, identifier] = row["thread_id"]
        turn_query = """SELECT t.thread_id,t.turn_id,t.status,t.started_at,t.completed_at, n.origin,
                    EXISTS (SELECT 1 FROM scheduled_prompt_runs s WHERE s.thread_id=t.thread_id
                        AND s.turn_id=t.turn_id) AS scheduled,
                    EXISTS (SELECT 1 FROM thread_checkpoints c WHERE c.thread_id=t.thread_id
                        AND c.turn_id=t.turn_id AND c.phase='finished' AND c.created_at < ?) AS finished
                    FROM thread_turns t LEFT JOIN turn_notification_context n
                    ON n.thread_id=t.thread_id AND n.turn_key=t.turn_id
                    WHERE t.started_at < ? AND COALESCE(t.completed_at, ?) >= ?
                    ORDER BY t.thread_id,t.started_at,t.turn_seq"""
        for row in db.execute(turn_query, (end, end, end, begin)):
            turns[row["thread_id"]].append(dict(row))
        for name in ("thread_usage_samples", "thread_usage_baselines", "thread_usage_context",
                     "thread_usage_epochs", "thread_turns", "browser_sessions", "work_threads",
                     "scheduled_prompt_runs", "thread_checkpoints", "turn_notification_context"):
            source_audit[name] = db.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
        cohorts = [dict(row) for row in db.execute("""SELECT provider,scope,kind,coverage, count(*) AS records,
                   count(DISTINCT native_id) AS native_sessions, min(observed_at) AS first_observed,
                   max(observed_at) AS last_observed FROM thread_usage_samples GROUP BY 1,2,3,4""")]
        snapshots = {row["native_id"]: json.loads(row["totals_json"]) for row in db.execute(
            """SELECT native_id,totals_json FROM thread_usage_samples
               WHERE provider='codex' AND scope='direct' AND kind='snapshot'
               AND coverage='complete' AND observed_at >= ? AND observed_at < ?
               ORDER BY observed_at""", (begin, end))}
        source_audit["sample cohorts"] = cohorts
        if table_exists(db, "app_control_requests"):
            for row in db.execute("""SELECT result_json FROM app_control_requests
                                    WHERE operation='provider-limits' AND status='completed'
                                    AND updated_at >= ? AND created_at < ?""", (begin, end)):
                try:
                    packet = object_value(json.loads(row[0] or "null"))
                    windows.extend(quota_packet(packet.get("provider"), "Ribbon Field receipt"))
                except (ValueError, TypeError):
                    source_audit["invalid quota receipts"] = source_audit.get("invalid quota receipts", 0) + 1
    return threads, native_threads, turns, windows, snapshots


def codex_metadata(root):
    path = root / "state_5.sqlite"
    if not path.is_file():
        return {}
    with database(path) as db:
        available = {row[1] for row in db.execute("PRAGMA table_info(threads)")}
        columns = ("id", "rollout_path", "model", "cwd", "model_provider", "creator_account_id", "updated_at")
        selection = ",".join(name if name in available else f"NULL AS {name}" for name in columns)
        return {row["id"]: dict(row) for row in db.execute(f"SELECT {selection} FROM threads")} if available else {}


def scan_ramble(path, begin, end, project_root, audit):
    """Read known ephemeral Codex calls whose native rollouts are not retained."""
    if not path.is_file():
        audit["missing database"] += 1
        return []
    meters = []
    with database(path) as db:
        for row in db.execute("""SELECT id,started_at,purpose,model,source,counts,coverage FROM calls
                    WHERE provider='codex' AND started_at >= ? AND started_at < ?
                    ORDER BY started_at,id""", (begin, end)):
            ephemeral = row["source"] in {"Triage audit", "Recovered triage audit", "Fast-call trace"}
            ephemeral = ephemeral or (row["source"] == "live"
                                      and row["purpose"] in {"chat", "chat_prime", "smart_dictation"})
            if not ephemeral:
                audit["calls with unverified rollout overlap"] += 1
                continue
            try:
                counts = object_value(json.loads(row["counts"]))
            except (TypeError, ValueError):
                audit["invalid usage rows"] += 1
                continue
            supplied, cached = (number(counts.get(key)) for key in ("input_tokens", "cached_input_tokens"))
            if supplied is None or cached is None or cached > supplied:
                uncached = cached = None
            else:
                uncached = supplied - cached
            origin = ("User-initiated" if row["purpose"] in {"chat", "smart_dictation", "reply"}
                      else "Application automation")
            meters.append(Meter("codex", "Ramble ephemeral calls", row["id"], row["id"], row["started_at"],
                                label(row["model"]), str(project_root / "apps/ramble"), uncached, cached, 0,
                                number(counts.get("output_tokens")), number(counts.get("reasoning_output_tokens")),
                                origin=origin, request_aggregate=True))
            audit[label(row["coverage"])] += 1
    return meters


def audit_local_codex(state, audit):
    previous = state / "agent-coord/usage-investigations"
    for path in sorted(previous.glob("*/evidence.json")):
        try:
            if path.stat().st_size > 128 * 1024 * 1024:
                continue
            records = object_value(json.loads(path.read_text())).get("quotas")
        except (OSError, ValueError):
            continue
        if isinstance(records, list):
            audit["prior Codex exports audited"] += 1
            audit["prior exported quota observations overlap native rollouts"] += len(records)
    try:
        log = (state / "codex-usage-watch/watch.log").read_text()
        audit["one-time Codex watcher peak"] = max(
            (float(match) for match in re.findall(r"(?m)^.* fired at (\d+(?:\.\d+)?)$", log)), default=0)
        audit["one-time Codex watcher quota observations"] = len(re.findall(
            r"(?m)^\d\d-\d\d \d\d:\d\d \d+(?:\.\d+)?$", log))
    except OSError:
        pass


def classify_meter(item, threads, native_threads, turn_indexes, project_root):
    thread_id = native_threads.get((item.provider, item.native), item.native)
    if thread_id not in threads and item.parent in threads:
        thread_id = item.parent
    thread = threads.get(thread_id, {})
    workspace = thread.get("cwd") or item.workspace
    project, domain = configured_project(workspace, thread.get("domain"), project_root)
    starts, candidates, by_id = turn_indexes.get(thread_id, ((), (), {}))
    turn = by_id.get(item.turn)
    if not turn:
        index = bisect_right(starts, item.observed + 2) - 1
        if index >= 0:
            latest = candidates[index]
            if latest["completed_at"] is None or item.observed <= latest["completed_at"] + 2:
                turn = latest
    origin = item.origin or activity_origin(turn["origin"] if turn else None, turn["scheduled"] if turn else False,
                                            workspace, project_root)
    return project, domain, origin, digest(thread_id)


def calendar_start(moment):
    return moment.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def make_periods(end, zone, windows, billing):
    local = datetime.fromtimestamp(end, zone)
    periods = [{"id": "rolling-7", "title": "Rolling seven days", "start": end - 7 * DAY, "end": end},
               {"id": "rolling-30", "title": "Rolling 30 days", "start": end - 30 * DAY, "end": end},
               {"id": "calendar-month", "title": "Calendar month to date",
                "start": calendar_start(local).timestamp(), "end": end}]
    for provider, item in sorted(billing.items()):
        start, stop = epoch(item.get("start")), epoch(item.get("end"))
        if provider not in PROVIDERS or not start or not stop or not start < end <= stop:
            raise ValueError("Billing configuration must identify an active provider cycle with offset-aware start and end")
        periods.append({"id": f"billing-{provider}", "title": f"{PROVIDER_NAMES[provider]} billing cycle to date",
                        "start": start, "end": end, "provider": provider, "cycle_end": stop,
                        "cost": item.get("cost"), "evidence": item.get("evidence")})
    # A quota window comparison uses recorded local activity in the same time
    # interval. Scoped pools still display all local activity for the provider.
    for row in windows:
        if (row.reset and row.minutes and row.reset > end and row.reset - row.minutes * 60 < end
                and not row.stale and end - row.observed <= 900):
            periods.append({"id": f"quota-{row.provider}-{row.source}-{row.pool}",
                            "title": f"{PROVIDER_NAMES[row.provider]} · {row.name} · {row.source}",
                            "start": row.reset - row.minutes * 60, "end": end,
                            "provider": row.provider, "pool": row.pool, "cycle_end": row.reset})
    return periods


def currency_rates(path):
    return json.loads(path.read_text(), parse_float=Decimal)


def api_value(meter, rates):
    if any(getattr(meter, key) is None for key in TOKEN_FIELDS[:4]):
        return None, None
    model = kimi_model(meter.model) if meter.provider == "kimi" else meter.model
    if meter.provider == "antigravity":
        model = re.sub(r"-(?:xhigh|high|medium|low|minimal)$", "", model)
    schedule = rates["models"].get(model)
    if schedule is None:
        # Accept only dated versions of a model with an explicitly verified rate.
        schedule = rates["models"].get(re.sub(r"-\d{8}$", "", model))
    if schedule is None:
        return None, None
    input_tokens = meter.uncached_input + meter.cache_read + meter.cache_write
    price = schedule["standard"]
    if schedule.get("threshold") is not None and input_tokens > schedule["threshold"]:
        if meter.request_aggregate:
            return None, None
        price = schedule["extended"]
    uncached, read, output, short, hour = map(Decimal, price)
    total = meter.uncached_input * uncached + meter.cache_read * read + meter.output * output
    if meter.cache_write_1h is None:
        lower = total + meter.cache_write * min(short, hour)
        upper = total + meter.cache_write * max(short, hour)
    else:
        lower = upper = total + (meter.cache_write - meter.cache_write_1h) * short + meter.cache_write_1h * hour
    return lower / 1_000_000, upper / 1_000_000


def summarize_windows(windows, end, begin):
    available = [window for window in set(windows) if begin <= window.observed <= end]
    session_readings = defaultdict(list)
    historical = defaultdict(list)
    for window in sorted(available, key=lambda row: (row.observed, row.provider, row.pool, row.account, row.source,
                                                      row.reset or 0, -1 if row.used is None else row.used)):
        if window.source not in ("Codex rollout", "Claude project log"):
            session_readings[window.provider, window.pool, window.source].append(window)
        # Account-free command receipts and direct CLI reads are intentionally
        # treated as separate sources. A percentage with no reset is undated.
        if window.reset and (window.used is not None or window.state == "rejected") and not window.stale and window.observed < window.reset:
            historical[window.provider, window.pool, window.source, window.account, window.reset].append(window)
    current = []
    for (_, _, _), observations in sorted(session_readings.items()):
        current.append(observations[-1])
    # A live read and its journal receipt refer to the same cache. Keep the
    # freshest of the two per bucket, with the direct read preferred on a tie.
    combined = {}
    for row in current:
        key = row.provider, row.pool, "Antigravity CLI" if row.source == "Antigravity CLI" else "Ribbon Field"
        previous = combined.get(key)
        if previous is None or (row.observed, row.source == "Ribbon Field live") > (
                previous.observed, previous.source == "Ribbon Field live"):
            combined[key] = row
    historical_rows = []
    clusters = []
    for key, observations in sorted(historical.items()):
        if clusters and key[:-1] == clusters[-1][0][:-1] and key[-1] - clusters[-1][0][-1] <= 60:
            clusters[-1][1].extend(observations)
        else:
            clusters.append((key, observations[:]))
    for _, observations in clusters:
        observations.sort(key=lambda row: (row.observed, row.reset))
        last = observations[-1]
        if last.reset <= end:
            peak = max((row.used for row in observations if row.used is not None), default=None)
            historical_rows.append({"window": asdict(last), "first": observations[0].observed,
                                    "observations": len({(row.observed, row.used) for row in observations}),
                                    "peak": peak, "maximum_headroom": 100 - peak if peak is not None else None,
                                    "last_sample_seconds_before_reset": last.reset - last.observed})
    return list(combined.values()), historical_rows


def contribution(bucket, meter, values):
    bucket["records"] += 1
    for key in TOKEN_FIELDS:
        count = getattr(meter, key)
        bucket[key] += count or 0
        if count is None:
            bucket[f"{key}_missing"] += 1
    if values[0] is not None:
        bucket["priced_records"] += 1
        bucket["value_low"] += values[0]
        bucket["value_high"] += values[1]
        if meter.access != "Other endpoint":
            bucket["comparison_low"] += values[0]
            bucket["comparison_high"] += values[1]
    return bucket


def turn_activity(turns, threads, periods, project_root, zone):
    result = {period["id"]: defaultdict(lambda: defaultdict(lambda: [set(), 0, 0]))
              for period in periods}
    event_records = []
    for thread, entries in sorted(turns.items()):
        info = threads.get(thread, {})
        project, domain = configured_project(info.get("cwd"), info.get("domain"), project_root)
        if info.get("provider") not in PROVIDERS:
            continue
        for turn in entries:
            origin = activity_origin(turn["origin"], turn["scheduled"], info.get("cwd"), project_root)
            end = turn["completed_at"]
            finished = bool(turn["finished"] and turn["status"] == "completed")
            event_records.append({"thread": digest(thread), "turn": digest(turn["turn_id"]),
                                  "provider": info.get("provider"), "project": project, "domain": domain,
                                  "origin": origin, "started": turn["started_at"], "completed": end,
                                  "status": turn["status"], "finished_checkpoint": finished})
            for period in periods:
                if period.get("provider") and period["provider"] != info.get("provider"):
                    continue
                start, stop = period["start"], period["end"]
                started = turn["started_at"]
                if started is not None and start <= started < stop:
                    day = iso(started, zone)[:10]
                    result[period["id"]][day][origin][0].add(thread)
                if end is not None and start <= end < stop and turn["status"] == "completed":
                    day = iso(end, zone)[:10]
                    bucket = result[period["id"]][day][origin]
                    bucket[0].add(thread)
                    bucket[1] += 1
                    bucket[2] += finished
    return {period: {day: {origin: [len(values[0]), values[1], values[2]]
                            for origin, values in sorted(entries.items())}
                     for day, entries in sorted(days.items())}
            for period, days in result.items()}, event_records


def read_ledger(path, new_windows):
    if not path:
        return new_windows
    import fcntl

    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(path, os.O_CREAT | os.O_APPEND | os.O_RDWR, 0o600)
    with os.fdopen(descriptor, "a+", encoding="utf-8") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.seek(0)
        saved = set()
        for line in stream:
            try:
                saved.add(Window(**json.loads(line)))
            except (ValueError, TypeError):
                continue
        for window in new_windows:
            if window not in saved:
                stream.write(json.dumps(asdict(window), sort_keys=True) + "\n")
                saved.add(window)
    return sorted(saved, key=lambda window: (window.observed, window.provider, window.pool, window.source))


def aggregate(meters, rates, periods, threads, native_threads, turns, root):
    indexes = {}
    for thread, candidates in turns.items():
        selected = [turn for turn in candidates if turn["started_at"] is not None]
        indexes[thread] = ([turn["started_at"] for turn in selected], selected,
                           {turn["turn_id"]: turn for turn in candidates})
    groupings = {"provider/model": lambda record: (record["provider"], record["model"]),
                 "project/domain": lambda record: (record["project"], record["domain"]),
                 "origin": lambda record: (record["origin"],),
                 "provider": lambda record: (record["provider"],),
                 "access": lambda record: (record["provider"], record["access"])}
    groups = {period["id"]: {name: defaultdict(Counter) for name in groupings} for period in periods}
    records = []
    for meter in sorted(meters, key=lambda item: (item.observed, item.provider, item.native, item.record)):
        project, domain, origin, thread = classify_meter(meter, threads, native_threads, indexes, root)
        record = {key: getattr(meter, key) for key in ("provider", "source", "observed", "model", "access",
                                                       *TOKEN_FIELDS, "cache_write_1h")}
        record.update(project=project, domain=domain, origin=origin, thread=thread,
                      native_session=digest(meter.native), record=digest(meter.record))
        values = api_value(meter, rates)
        record.update(api_value_low=values[0], api_value_high=values[1])
        if values[0] is not None:
            basis = rates["models"].get(meter.model, {}).get("basis")
            if basis:
                record["api_rate_basis"] = basis
        records.append(record)
        for period in periods:
            if not period["start"] <= meter.observed < period["end"]:
                continue
            if period.get("provider") and period["provider"] != meter.provider:
                continue
            for name, key in groupings.items():
                contribution(groups[period["id"]][name][key(record)], meter, values)
    for period in periods:
        period["groups"] = {name: [{"key": key, **values} for key, values in sorted(buckets.items())]
                            for name, buckets in groups[period["id"]].items()}
    return records


def reconciliation(meters, snapshots, meters_begin):
    by_thread = defaultdict(Counter)
    earliest = {}
    for meter in meters:
        if meter.source != "Codex rollout":
            continue
        earliest[meter.native] = min(earliest.get(meter.native, meter.observed), meter.observed)
        if meter.uncached_input is not None:
            by_thread[meter.native]["input_tokens"] += meter.uncached_input + meter.cache_read
        if meter.output is not None:
            by_thread[meter.native]["output_tokens"] += meter.output
    joined = snapshots.keys() & by_thread.keys()
    equal = sum(all(snapshots[key].get(field) == by_thread[key][field]
                    for field in ("input_tokens", "output_tokens")) for key in joined)
    preperiod = sum(epoch_number < meters_begin for epoch_number in earliest.values())
    return {"retained_codex_snapshots": len(snapshots), "joined_codex_sessions": len(joined),
            "exact_input_output_matches": equal, "sessions_with_allowance_lookback": preperiod,
            "interpretation": "Ribbon Field stores cumulative snapshots, often with different capture endpoints and inherited history."}


def meter_coverage(meters):
    coverage = {}
    for meter in meters:
        row = coverage.setdefault(meter.source, {"first": meter.observed, "last": meter.observed, "records": 0})
        row["first"] = min(row["first"], meter.observed)
        row["last"] = max(row["last"], meter.observed)
        row["records"] += 1
    return coverage


def encode(value):
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"Unsupported JSON type {type(value).__name__}")


def write_file(path, write):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            write(stream)
            stream.flush()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def write_json(path, data):
    write_file(path, lambda stream: stream.write((json.dumps(data, indent=2, sort_keys=True,
                                                            default=encode) + "\n").encode()))


def write_lines(path, data):
    def write(stream):
        with gzip.GzipFile(filename="", fileobj=stream, mode="wb", mtime=0) as compressed:
            for row in data:
                compressed.write((json.dumps(row, sort_keys=True, default=encode) + "\n").encode())
    write_file(path, write)


def format_tokens(bucket, field):
    missing, seen = bucket.get(f"{field}_missing", 0), bucket.get("records", 0)
    if not seen or missing == seen:
        return "Unavailable"
    return f"{bucket.get(field, 0):,}" + (f" ({missing:,} missing)" if missing else "")


def format_value(lower, upper):
    if lower is None:
        return "Unavailable"
    if lower == upper:
        return f"${lower:,.2f}"
    return f"${lower:,.2f}–${upper:,.2f}"


def period_value(period):
    providers = period["groups"]["provider"]
    if not any(row.get("priced_records") for row in providers):
        return None, None
    return tuple(sum((row.get(key, 0) for row in providers), Decimal(0))
                 for key in ("comparison_low", "comparison_high"))


def markdown_table(lines, headings, rows):
    lines.extend(["", "| " + " | ".join(headings) + " |", "| " + " | ".join(["---"] * len(headings)) + " |"])
    for row in rows:
        lines.append("| " + " | ".join(str(value).replace("|", "&#124;").replace("\n", " ") for value in row) + " |")
    lines.append("")


def latest_quota_rows(current, end, zone):
    rows = []
    for row in current:
        observed, reset, used = row["observed"], row["reset"], row["used"]
        age = end - observed
        stale = row["stale"] or age > 900 or (reset and reset <= end)
        rows.append([PROVIDER_NAMES[row["provider"]], row["name"], row["source"],
                     f"{used:.2f}%" if used is not None else "Unavailable",
                     f"{100 - used:.2f}%" if used is not None else "Unavailable",
                     iso(reset, zone) or "Unavailable", iso(observed, zone), "Stale" if stale else "Current"])
    return rows


def report_markdown(data, zone):
    end = data["as_of"]
    periods = data["periods"]
    week = period_value(periods[0])
    value = period_value(periods[1])
    price = data["monthly_cost"]
    exhausted = {row["window"]["provider"] for row in data["past_quota"]
                 if row["peak"] == 100 or row["window"]["state"] == "rejected"}
    pressure = (", ".join(PROVIDER_NAMES[provider] for provider in sorted(exhausted))
                + " reached a recorded limit in an earlier window.") if exhausted else ""
    multiple = (f"{value[0] / price:.2f}×" if value[0] == value[1]
                else f"{value[0] / price:.2f}–{value[1] / price:.2f}×") if value[0] is not None else "Unavailable"
    lines = ["# Subscription utilization", "",
             f"Observation cutoff **{iso(end, zone)}** ({zone.key}).",
             f"The 30-day local workload with published rates has **{format_value(*value)}** in standard API-equivalent token value, "
             f"or **{multiple}** the **${price:,.2f}** stated monthly subscription cost.",
             f"The seven-day workload has **{format_value(*week)}** in API-equivalent token value."
             + (f" That is **{week[0] / (price * 7 / 30):.2f}×** the seven-day share of a 30-day fee."
                if week[0] is not None and week[0] == week[1] else ""),
             "The comparison includes locally observed usage whose funding source is unverified. It measures replacement value at published rates. "
             "Actual spend, incremental savings, and the share funded by each allowance require billing records.",
             "K2.8 Preview uses the published K2.7 Code standard API rate as a replacement estimate.", "",
             pressure,
             "## Current provider quota", "",
             "Remaining is 100% minus the recorded percentage. It describes the observation time. Blank or elapsed reset data cannot establish final headroom."]
    markdown_table(lines, ["Provider", "Pool", "Source", "Used", "Remaining", "Resets", "Observed", "Freshness"],
                   latest_quota_rows(data["current_quota"], end, zone))
    lines.extend(["The Antigravity CLI and Ribbon Field report separate authenticated views. A missing Gemini row in Ribbon Field leaves that view incomplete. "
                  "The third-party pool may show 0% with no active reset time.", "",
                  "## Observed prior resets", "",
                  "Rows show the highest observed use and the last pre-reset sample. Peak-derived remaining is an upper bound on unused headroom "
                  "for a stable window. Nearby reset timestamps can be adjusted by the provider. The full evidence retains source and timestamps."])
    historical = sorted(data["past_quota"], key=lambda item: (item["window"]["reset"], item["peak"] or 0), reverse=True)
    markdown_table(lines, ["Provider", "Pool", "Source", "Reported reset", "Observed peak", "Maximum headroom", "Last observed", "Time before reset"], (
        [PROVIDER_NAMES[row["window"]["provider"]], row["window"]["name"], row["window"]["source"],
         iso(row["window"]["reset"], zone), f"{row['peak']:.2f}%" if row["peak"] is not None else "Unavailable",
         f"{row['maximum_headroom']:.2f}%" if row["maximum_headroom"] is not None else "Unavailable",
         f"{row['window']['used']:.2f}%" if row["window"]["used"] is not None else "Limit rejected",
         f"{row['last_sample_seconds_before_reset'] / 60:,.0f} min"] for row in historical[:18]))
    lines.extend(["A past provider reset with a recorded 100% reading is evidence the pool reached capacity in that window. "
                  "A low last reading with a long sampling gap leaves final utilization unknown.", "",
                  "## Weekly, monthly, and current-window activity", "",
                  "Input columns are disjoint. Add uncached input, cache reads, and cache writes for total input. Reasoning is a disclosed subset of output. "
                  "For current scoped quotas, the table shows all local activity for the provider during the named time interval. "
                  "Rolling periods are 168 and 720 elapsed hours. Calendar month is measured in the reporting time zone."])
    markdown_table(lines, ["Period", "Provider", "Uncached input", "Cache read", "Cache write", "Output",
                           "Reasoning", "API equivalent"], (
        [period["title"], PROVIDER_NAMES[row["key"][0]], *(format_tokens(row, field) for field in TOKEN_FIELDS),
         format_value(row.get("value_low"), row.get("value_high"))]
        for period in periods[:3] for row in period["groups"]["provider"]))
    missing = [PROVIDER_NAMES[p] for p in PROVIDERS if not any(period["id"] == f"billing-{p}" for period in periods)]
    if missing:
        lines.extend(["", f"Verified billing-cycle boundaries are unavailable for {', '.join(missing)}. "
                      "The 30-day comparison uses the stated bundle cost. Monthly credit-grant balances, interactive monthly percent, "
                      "and the amounts paid by provider remain unobserved."])
    for period in periods:
        lines.extend(["", "### " + period["title"], "",
                      f"{iso(period['start'], zone)} through {iso(period['end'], zone)} (end exclusive)."])
        if period.get("cost") is not None:
            amount = Decimal(str(period["cost"]))
            amount_value = period_value(period)
            ratio = (f"{amount_value[0] / amount:.2f}–{amount_value[1] / amount:.2f}×"
                     if amount and amount_value[0] is not None else "Unavailable")
            lines.append(f"Verified cycle fee ${amount:,.2f}. Recorded value to date divided by the full cycle fee is {ratio}.")
        for dimension in ("provider/model", "project/domain", "origin", "access"):
            if dimension == "access" and period.get("pool"):
                continue
            rows = period["groups"][dimension]
            lines.extend(["", "#### " + {"provider/model": "Provider and model", "project/domain": "Project and domain",
                                           "origin": "Turn origin", "access": "Funding evidence"}[dimension]])
            if not rows:
                lines.extend(["", "No metered local records in this interval."])
                continue
            if dimension == "project/domain":
                rows = sorted(rows, key=lambda row: (-row.get("value_high", 0), row["key"]))
                if len(rows) > 32:
                    lines.extend(["", "The 32 highest priced groups are shown. The full groups are in the dataset."])
                    rows = rows[:32]
            markdown_table(lines, ["Group", "Meter records", "Uncached input", "Cache read", "Cache write",
                                   "Output", "Reasoning", "API equivalent", "Priced records"], (
                [" / ".join(PROVIDER_NAMES.get(part, part) for part in row["key"]), f"{row['records']:,}",
                 *(format_tokens(row, field) for field in TOKEN_FIELDS),
                 format_value(row.get("value_low"), row.get("value_high")), f"{row.get('priced_records', 0):,}"]
                for row in rows))

    lines.extend(["## Ribbon Field activity and completed deliverables", "",
                  "Each Chicago date counts distinct Ribbon Field threads with a turn start or a completed turn. "
                  "A completed deliverable proxy is a completed turn with at least one finished checkpoint, counted once per turn. "
                  "Native work outside Ribbon Field has incomplete task provenance. Multiple origin classes may touch the same thread on one day."])
    markdown_table(lines, ["Date", "Origin", "Threads touched", "Completed turns", "Finished-checkpoint turns"], (
        (day, origin, *measures) for day, origins in data["activity"]["rolling-30"].items()
        for origin, measures in origins.items()))

    recon = data["reconciliation"]
    lines.extend(["## Source coverage and verification", "", "### Sources used for accounting", "",
                  "- Codex request counters come from active and archived rollout JSONL and Zstandard archives. "
                  "Repeated cumulative frames and inherited fork frames are excluded where identified. "
                  "Request and session cumulative counters are audited separately. Ramble supplies separate ephemeral Codex calls "
                  "whose turn counters are absent from rollouts. These counts use their recorded call timestamps.",
                  "- Claude project messages include native sidechains. Message IDs collapse repeated streaming serializations. "
                  "Cache writes use the recorded lifetime where present. Claude Max usage comes from the provider endpoint via Ribbon Field.",
                  "- Antigravity reads both Ribbon Field ACP and native CLI logs. Cache reads are separately metered. "
                  "Matching conversation-database counters can recover reasoning as a subset of output. "
                  "Where no exact matching step and counters are available, reasoning remains unknown. "
                  "System checkpoint counters are retained under their own model label at an unavailable price.",
                  "- Ribbon Field supplies projects, domains, turn origin and finished checkpoints. A recorded user or schedule event establishes origin. "
                  "The Agent OS workspace is a separate inferred category. Unresolved turns remain unknown.",
                  "- A prior Codex export and an expired one-time Codex limit watcher provide secondary evidence from the same rollouts. "
                  "Their counters are excluded from additive totals.",
                  "- Kimi and Muse usage samples are inventoried alongside the three providers. Their usage is outside the ${cost} comparison."
                  .replace("{cost}", f"{price:,.0f}"), "",
                  f"Ribbon Field has {recon['joined_codex_sessions']:,} Codex sessions with both period activity and a complete cumulative snapshot. "
                  f"Of these, {recon['exact_input_output_matches']:,} match the scanned input and output totals exactly. "
                  "Lifetime counters can include earlier events or end at different capture times.",
                  "Independent raw-log scans cross-check the aggregate. The report records file inventories, missing counter fields, duplicate exclusions, "
                  "source cohort types, and unmatched endpoints in the dataset.", "",
                  "### Retained event coverage"])
    markdown_table(lines, ["Source", "First measured", "Last measured", "Records"], (
        [source, iso(row["first"], zone), iso(row["last"], zone), f"{row['records']:,}"]
        for source, row in sorted(data["meter_coverage"].items())))
    lines.extend(["### Valuation and scope", "",
                  f"Rates were verified on {data['rate_date']}. Published standard API rates are applied at request level, including documented "
                  "long-context tiers and Claude cache lifetimes. Paid speed, geography, credits, storage, provider tools, taxes, and discounts "
                  "are excluded from this standard-rate comparison. Unpriced records remain in token counts where observed.",
                  "Codex rollouts indicate a signed-in plan where quota tags are present. Local Claude and Antigravity token counters generally lack a "
                  "verified link to the invoice account or the allowance that funded a request. Provider limits may include activity on other devices, "
                  "shared product pools, purchased credits, or weights that are unavailable in local logs.", "",
                  "### Additional monthly benefits", "",
                  "Eligible ChatGPT Pro and Claude Max users may have separate API credit grants tied to billing cycles. Their balances "
                  "and eligibility require the linked billing consoles. Interactive pool percentages cannot establish grant usage.", ""])
    for title, url in data["sources"].items():
        lines.append(f"- [{title}]({url})")
    lines.extend(["", "### Reproduction", "",
                  "- [Run summary and source audit](summary.json)",
                  "- [Normalized token records](token_records.jsonl.gz)",
                  "- [Ribbon Field activity records](activity_records.jsonl.gz)",
                  "- [Quota observations](quota_observations.jsonl.gz)",
                  "- [Generator and schedule instructions](../../workstation/docs/subscription-utilization.md)", ""])
    return "\n".join(lines)


def make_status(data, zone):
    weekly, rolling = data["periods"][:2]
    comparison = period_value(rolling)
    latest = latest_quota_rows(data["current_quota"], data["as_of"], zone)

    def compact_reset(reset):
        if reset == "Unavailable":
            return "Unavailable"
        return datetime.fromisoformat(reset).strftime("%b %d %H:%M")

    # The principal quota values should be readable on a phone without
    # scrolling the detailed source table horizontally.
    compact_quota = []
    weekly_quota = []
    for provider, pool, source, used, _, reset, _, freshness in latest:
        if pool.startswith("Claude and GPT"):
            continue
        short_name = provider.split()[-1]
        if provider == "Google Antigravity":
            short_name = "Antigravity"
        compact_quota.append([f"{short_name} {pool.replace(' · ', ' ')}", used, compact_reset(reset)])
        if pool in {"Weekly", "Gemini · Weekly"} and freshness == "Current":
            weekly_quota.append(f"{short_name} {used}")

    highlighted = []
    for key in ("rolling-7", "rolling-30", "calendar-month"):
        period = next(item for item in data["periods"] if item["id"] == key)
        values = period_value(period)
        highlighted.append({"label": period["title"] + " API equivalent", "value": format_value(*values),
                            "detail": "Published standard rates for priced local records"})
    def measure_rows(period, dimension):
        return [[" / ".join(PROVIDER_NAMES.get(part, part) for part in item["key"]),
                 *(format_tokens(item, field) for field in TOKEN_FIELDS),
                 format_value(item.get("value_low"), item.get("value_high"))]
                for item in period["groups"][dimension]]

    token_columns = ["Group", "Uncached input", "Cache read", "Cache write", "Output", "Reasoning", "API equivalent"]
    recent_resets = sorted(data["past_quota"], key=lambda item: item["window"]["reset"], reverse=True)
    reset_rows = [[PROVIDER_NAMES[item["window"]["provider"]], item["window"]["name"],
                   iso(item["window"]["reset"], zone), "Limit rejected" if item["peak"] is None else f"{item['peak']:.0f}%",
                   f"{item['last_sample_seconds_before_reset'] / 60:,.0f} min"]
                  for item in recent_resets[:8]]
    daily = data["activity"]["rolling-30"]
    activity_rows = [[day, origin, *map(str, counts)] for day, origins in daily.items()
                     for origin, counts in origins.items()]
    level = "moderate" if comparison[0] is not None else "low"
    multiple = (f"{comparison[0] / data['monthly_cost']:.2f}×" if comparison[0] is not None and
                comparison[0] == comparison[1] else "See valuation range")
    return {"title": "Subscription utilization", "subject": "Local AI subscriptions",
            "generated_at": iso(data["as_of"]), "timezone": zone.key, "work_type": "standing",
            "domain": "infra", "impact": "medium",
            "summary": f"Thirty days of priced local activity total {format_value(*comparison)} at published API rates, with a K2.7 Code replacement estimate for K2.8 Preview. "
                       "Live quota shows which pools have room today. Invoice-cycle utilization needs account billing evidence.",
            "state": {"level": "done", "label": "Local workload and provider quotas measured", "confidence": level,
                      "confidence_basis": "Native event counters and provider quota responses with incomplete billing attribution"},
            "spine": {"what": "The report measures tokens, standard API value, and live quotas for five AI providers.",
                      "why": "Past resets and current headroom show where paid capacity is being used.",
                      "call": "Use the live pools for near-term allocation. Verify invoice dates before comparing full billing cycles."},
            "stats": [{"label": "30-day value / monthly fee", "value": multiple}],
            "metrics": highlighted,
            "changes": [{"text": "Established a baseline from native provider histories and live quota reads."}],
            "actions": [{"action": "Retain weekly, monthly, and pre-reset observations using the proposed schedule",
                         "owner": "Reporting operation", "status": "Proposed"}],
            "notices": ([{"title": "Latest weekly quota used", "text": ", ".join(weekly_quota) + "."}]
                        if weekly_quota else []) +
                       [{"title": "Billing coverage", "text": "Interactive quotas reset independently of billing. Provider renewal dates, "
                         "plan charges, and credit balances remain unverified."}],
            "sections": [
                {"title": "Current provider quotas", "columns": ["Pool", "Used", "Reset"],
                 "rows": compact_quota,
                 "text": "Reset times are in the report time zone. See the detailed readings for sources and freshness."},
                {"title": "Quota source details", "columns": ["Provider", "Pool", "Source", "Used", "Remaining",
                                                               "Reset", "Observed", "Freshness"],
                 "rows": latest, "collapsed": True},
                {"title": "Prior quota pressure", "text": "Percentages are observed peaks. The last sample can precede reset.",
                 "columns": ["Provider", "Pool", "Reported reset", "Observed evidence", "Last sample lead"],
                 "rows": reset_rows},
                {"title": "Rolling seven days by provider", "columns": token_columns,
                 "rows": measure_rows(weekly, "provider")},
                {"title": "Rolling 30 days by provider", "columns": token_columns,
                 "rows": measure_rows(rolling, "provider")},
                {"title": "Calendar month by provider", "columns": token_columns,
                 "rows": measure_rows(data["periods"][2], "provider")},
                {"title": "Rolling 30 days by model", "columns": token_columns,
                 "rows": measure_rows(rolling, "provider/model"), "collapsed": True},
                {"title": "Rolling 30 days by project and domain", "columns": token_columns,
                 "rows": measure_rows(rolling, "project/domain"), "collapsed": True},
                {"title": "Rolling 30 days by origin", "columns": token_columns,
                 "rows": measure_rows(rolling, "origin"), "collapsed": True},
                {"title": "Threads and completed work by day",
                 "text": "A finished-checkpoint turn is evidence of a deliverable. The count can include more than one turn per assignment.",
                 "columns": ["Date", "Origin", "Threads touched", "Completed turns", "Finished-checkpoint turns"],
                 "rows": activity_rows, "collapsed": True},
                {"title": "What the valuation includes",
                 "text": "Public standard API rates applied to every priced local request. The monthly fee is the stated bundle estimate. "
                         "Where local logs cannot identify the billing source, the value remains a workload comparison."}],
            "sources": [{"label": "Full local report and dataset", "location": data["report_path"]},
                        *({"label": title, "location": url} for title, url in data["sources"].items())]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    home = Path.home()
    ribbon_dir = home / ".local/state/agent-coord"
    parser.add_argument("--output", type=Path)
    parser.add_argument("--as-of", help="Observation cutoff with explicit UTC offset")
    parser.add_argument("--timezone", default=TIME_ZONE)
    parser.add_argument("--monthly-cost", default="600", type=Decimal)
    parser.add_argument("--billing-config", type=Path, help="Verified per-provider invoice cycle boundaries and fee")
    parser.add_argument("--rates", type=Path, default=Path(__file__).with_name("subscription_api_rates.json"))
    parser.add_argument("--projects", type=Path, default=Path("/opt/projects"))
    parser.add_argument("--ribbon", type=Path, default=ribbon_dir / "state.sqlite3")
    parser.add_argument("--auxiliary-state", type=Path, default=home / ".local/state")
    parser.add_argument("--codex", type=Path, default=home / ".codex")
    parser.add_argument("--claude", type=Path, default=home / ".claude")
    parser.add_argument("--kimi-code", type=Path,
                        default=Path(os.environ.get("KIMI_CODE_HOME") or home / ".kimi-code").expanduser())
    parser.add_argument("--kimi", type=Path, default=home / ".kimi", help="Legacy Kimi CLI directory")
    parser.add_argument("--antigravity-ribbon", type=Path, default=ribbon_dir / "providers/antigravity")
    parser.add_argument("--antigravity-native", type=Path, default=home / ".gemini/antigravity-cli")
    parser.add_argument("--refresh-quota", action="store_true", help="Read signed-in provider quota through Ribbon Field and Antigravity CLI")
    parser.add_argument("--quota-ledger", type=Path, help="Optional local ledger of successful quota observations")
    parser.add_argument("--quota-only", action="store_true", help="Capture provider samples in the ledger without scanning transcripts")
    parser.add_argument("--all-files", action="store_true", help="Disable modification-time gate for complete archive replay")
    args = parser.parse_args(argv)
    if args.monthly_cost <= 0:
        parser.error("--monthly-cost must be positive")
    if args.quota_only and (not args.quota_ledger or not args.refresh_quota):
        parser.error("--quota-only requires --quota-ledger and --refresh-quota")
    if not args.output and not args.quota_only:
        parser.error("--output is required to generate a report")
    if args.refresh_quota and args.as_of:
        parser.error("--refresh-quota records live data and requires a current cutoff")
    audit = defaultdict(Counter)
    live = refresh_windows(audit["live requests"]) if args.refresh_quota else []
    end = epoch(args.as_of) if args.as_of else datetime.now(timezone.utc).timestamp()
    if end is None:
        parser.error("--as-of requires a valid timestamp with an explicit UTC offset")
    recent = read_ledger(args.quota_ledger, live)
    if args.quota_only:
        if not live:
            parser.exit(1, "No quota observations were retrieved.\n")
        print(f"Read {len(live)} quota observations.")
        return
    zone = ZoneInfo(args.timezone)
    billing = json.loads(args.billing_config.read_text()) if args.billing_config else {}
    baseline_periods = make_periods(end, zone, (), billing)
    begin = min(period["start"] for period in baseline_periods)
    usage_begin = begin - 2 * DAY
    gate = None if args.all_files else usage_begin
    threads, native_threads, turns, receipts, snapshots = load_ribbon(args.ribbon, usage_begin, end, audit["Ribbon Field"])
    retained = codex_metadata(args.codex)
    selected_paths = source_files(args.codex / "sessions", ("*.jsonl", "*.jsonl.zst"), gate, audit["Codex rollout"])
    selected_paths += source_files(args.codex / "archived_sessions", ("*.jsonl", "*.jsonl.zst"), gate,
                                  audit["Codex archive"])
    indexed = {Path(value["rollout_path"]) for value in retained.values() if value["rollout_path"]
               and (value["updated_at"] or 0) >= usage_begin}
    selected_paths = set(selected_paths)
    indexed_present = {path for path in indexed if path.is_file()}
    audit["Codex index"]["recent paths contributed outside file scan"] = len(indexed_present - selected_paths)
    audit["Codex index"]["recent unavailable paths"] = len(indexed - indexed_present)
    codex, codex_limits = scan_codex(selected_paths | indexed_present, retained, usage_begin, end, audit["Codex rollout"])
    ramble = scan_ramble(args.auxiliary_state / "ramble/usage.sqlite3", usage_begin, end, args.projects,
                         audit["Ramble ledger"])
    audit_local_codex(args.auxiliary_state, audit["Codex secondary records"])
    claude, claude_limits = scan_claude(source_files(args.claude / "projects", ("*.jsonl",), gate, audit["Claude project log"]),
                        usage_begin, end, audit["Claude project log"])
    antigravity_sources = {"Antigravity ACP": source_files(args.antigravity_ribbon, ("transcript.jsonl",), gate,
                                                          audit["Antigravity ACP"]),
                           "Antigravity CLI": source_files(args.antigravity_native, ("transcript.jsonl",), gate,
                                                          audit["Antigravity CLI"])}
    antigravity = scan_antigravity(antigravity_sources, usage_begin, end, audit["Antigravity native"])
    kimi_paths = source_files(args.kimi_code / "sessions", ("wire.jsonl",), gate, audit["Kimi Code"])
    kimi_paths += source_files(args.kimi / "sessions", ("wire.jsonl",), gate, audit["Kimi legacy"])
    kimi = scan_kimi(set(kimi_paths), usage_begin, end, audit["Kimi requests"])
    muse = scan_muse(args.ribbon, usage_begin, end, audit["Muse completions"])
    windows = {row for row in (*codex_limits, *claude_limits, *receipts, *recent) if usage_begin <= row.observed <= end}
    current, past = summarize_windows(windows, end, usage_begin)
    periods = make_periods(end, zone, current, billing)
    rates = currency_rates(args.rates)
    meters = codex + ramble + claude + antigravity + kimi + muse
    records = aggregate(meters, rates, periods, threads, native_threads, turns, args.projects)
    activity, activity_records = turn_activity(turns, threads, periods, args.projects, zone)
    args.output.mkdir(parents=True, exist_ok=True, mode=0o700)
    data = {"schema_version": 1, "as_of": end, "timezone": args.timezone, "monthly_cost": args.monthly_cost,
            "periods": periods, "activity": activity, "current_quota": [asdict(row) for row in current],
            "past_quota": past, "source_audit": audit, "meter_coverage": meter_coverage(meters),
            "rate_date": rates["verified_date"],
            "provider_rate_dates": rates.get("provider_verified_dates", {}),
            "report_path": str((args.output / "report.md").resolve()),
            "reconciliation": reconciliation(codex, snapshots, begin),
            "sources": {**rates["sources"],
                        "ChatGPT and Codex account limits": "https://help.openai.com/en/articles/20001625-understanding-chatgpt-and-codex-usage-limits",
                        "ChatGPT Pro API credits": "https://help.openai.com/en/articles/20001626-api-credits-benefit-for-eligible-chatgpt-subscriptions",
                        "Claude Max API credits": "https://support.claude.com/en/articles/17154008-monthly-api-credits-for-max-ultra-and-team-plans",
                        "Antigravity plans": "https://antigravity.google/docs/plans/",
                        "Antigravity CLI quota command": "https://antigravity.google/docs/cli/commands/usage/"}}
    write_lines(args.output / "token_records.jsonl.gz", records)
    write_lines(args.output / "activity_records.jsonl.gz", activity_records)
    write_lines(args.output / "quota_observations.jsonl.gz",
                sorted((asdict(row) for row in windows), key=lambda row: json.dumps(row, sort_keys=True)))
    write_json(args.output / "summary.json", data)
    write_json(args.output / "status.json", make_status(data, zone))
    write_file(args.output / "report.md", lambda stream: stream.write(report_markdown(data, zone).encode()))
    print(args.output / "report.md")


if __name__ == "__main__":
    main()
