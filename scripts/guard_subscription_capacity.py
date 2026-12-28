#!/Users/walle/.pyenv/versions/3.12.7/bin/python3
"""Route useful unattended work before paid subscription capacity expires."""
from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time
import uuid

import check_local_compute_headroom as headroom
from report_subscription_utilization import DAY, digest, epoch, iso, quota_packet

HOME = Path.home()
STATE = HOME / ".local/state/subscription-capacity"
BANK = HOME / ".local/state/token-utilization/banked_resets.json"
DATABASE = HOME / ".local/state/agent-coord/state.sqlite3"
AGENTS = Path("/opt/projects/.agent-os/agents")
QUEUE = AGENTS / "marshall/queue.json"
TASKS = HOME / ".agents/skills/stoic/scripts/tasks.py"
PYTHON = "/Users/walle/.pyenv/versions/3.12.7/bin/python3"
SERVICE = "subscription-capacity-guard"
COORD = str(HOME / ".local/bin/agent-coord")
HOUR = 3600
PROVIDERS = ("codex", "claude", "antigravity", "muse")
MAXIMUM_READING_AGE = 600
# Final stage first. Never issue catch-up wakes for missed stages.
STAGES = {"long": ((2 * HOUR, 5), (12 * HOUR, 10)),
          "short": ((45 * 60, 30),),
          "bank": ((2 * HOUR, 1), (12 * HOUR, 1), (72 * HOUR, 1))}
ROLES = ("marshall", "singleton")


def replace_json(path, value):
    pending = path.with_suffix(".pending")
    with pending.open("w") as stream:
        json.dump(value, stream, sort_keys=True, indent=2, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(pending, path)


class Unavailable(Exception):
    """Only constant diagnostic codes may enter the failure ledger."""


def command(*arguments):
    read_limits = arguments[1:3] == ("thread", "provider-limits")
    for attempt in range(3):
        try:
            result = subprocess.run(arguments, capture_output=True, text=True, timeout=45 if read_limits else 25,
                                    env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        except subprocess.TimeoutExpired:
            raise Unavailable("timeout") from None
        if result.returncode == 0:
            return result.stdout
        diagnostic = (result.stderr + result.stdout).lower()
        busy = result.returncode == 75 or any(term in diagnostic for term in (
            "busy", "locked", "lock timeout", "temporarily unavailable", "handover", "runtime maintenance"))
        if not busy and not (read_limits and result.returncode == 2 and attempt == 0):
            raise Unavailable(f"exit_{result.returncode}")
        if attempt < 2:
            time.sleep(0.5 * 2**attempt)
    raise Unavailable("busy")


def lookup(query, parameters):
    with closing(sqlite3.connect(f"{DATABASE.as_uri()}?mode=ro", uri=True, timeout=3)) as connection:
        return connection.execute(query, parameters).fetchone()


def resolve(role):
    address = command(PYTHON, "-B", str(AGENTS / "shared/standing_agents.py"), role).strip()
    if not address:
        raise Unavailable("role_vacant")
    # An idle provider process can have ended while its app thread is
    # still open. Use the app's inbox eligibility and respect user input.
    now = time.time()
    ready = lookup("""
        SELECT 1 FROM sessions s JOIN work_threads t ON t.thread_id=s.session_id
        JOIN browser_sessions b ON b.thread_id=s.session_id
        LEFT JOIN browser_inbox_wake w ON w.thread_id=s.session_id
        WHERE s.session_id=? AND s.turn_active=0
        AND t.attention!='archived' AND t.quiet=0 AND COALESCE(t.snoozed_until,0)<=?
        AND COALESCE(w.paused,0)=0 AND COALESCE(w.dispatching,0)=0
        AND COALESCE(w.retry_at,0)<=?
        AND NOT EXISTS (SELECT 1 FROM browser_message_queue WHERE thread_id=s.session_id)
        AND NOT EXISTS (SELECT 1 FROM thread_close_requests WHERE thread_id=s.session_id
            AND status IN ('queued','closing'))
        AND NOT EXISTS (SELECT 1 FROM asks WHERE session_id=s.session_id AND status='open' AND blocking=1)
        AND NOT EXISTS (SELECT 1 FROM messages WHERE recipient_session_id=s.session_id
            AND classification='action_required' AND delivered_at IS NULL AND suppressed_at IS NULL)
        """, (address, now, now))
    return address if ready else None


@dataclass(frozen=True)
class Capacity:
    provider: str
    pool: str
    kind: str
    deadline: int
    remaining: float
    observed: float
    identity: str
    unused_percent: float | None = None

    def stage(self, now):
        seconds = self.deadline - now
        if seconds <= 0 or (self.kind != "bank" and not -60 <= now - self.observed <= MAXIMUM_READING_AGE):
            return None
        for lead, minimum in STAGES[self.kind]:
            if seconds <= lead:
                return lead if self.remaining >= minimum else None
        return None


def window_kind(window):
    name = window.name.lower()
    if window.minutes == 10080 or "monthly" in name or window.pool in ("weekly", "seven_day", "monthly_total"):
        return "long"
    if window.minutes == 300 or window.pool in ("five_hour", "current") or "5 hours" in name:
        return "short"
    return None


def group(window):
    if window.provider == "antigravity":
        return window.pool.split("-")[0]
    if window.provider == "codex":
        return window.pool.split(":")[0]
    return window.provider


def read_packet(provider, request):
    response = json.loads(command(COORD, "thread", "provider-limits", "--client", provider,
                                  "--request-id", request, "--wait", "30"))
    if response.get("status") != "completed":
        raise Unavailable("unconfirmed")
    packet = response["result"]["provider"]
    if not isinstance(packet, dict) or not packet:
        raise Unavailable("invalid_provider")
    return packet


def limits(provider, now, packet):
    if packet.get("provider") != provider:
        raise Unavailable("wrong_provider")
    if packet.get("state") in ("sign_in_required", "unsupported"):
        raise Unavailable(packet["state"])
    observed = epoch(packet.get("observed_at")) or epoch(packet.get("checked_at"))
    if packet.get("state") != "ready":
        raise Unavailable("provider_not_ready")
    if packet.get("stale"):
        raise Unavailable("provider_marked_stale")
    if not observed:
        raise Unavailable("missing_observation_time")
    if observed > now + 60:
        raise Unavailable("observation_in_future")
    if now - observed > MAXIMUM_READING_AGE:
        raise Unavailable("observation_expired")
    if not isinstance(packet.get("windows"), list):
        raise Unavailable("invalid_windows")
    windows = quota_packet(packet, "Ribbon Field")
    readings = []
    for window in windows:
        kind = window_kind(window)
        if (not kind or not window.reset or window.used is None or window.pool == "Unknown"
                or window.pool == "monthly_code"):
            continue
        # A model-specific allowance cannot bypass its general cap. An
        # exhausted sibling model, however, does not block a general pool.
        relevant = [other for other in windows if group(other) == group(window)
                    and (other == window or other.pool in ("five_hour", "seven_day", "monthly_total")
                         or (provider != "claude" and other.pool != "monthly_code"))
                    and (not other.reset or other.reset > now)]
        # Unknown usage can also mean Muse reported over 100%. Never
        # interpret an unreadable shared cap as available capacity.
        available = min([100 - window.used] + [0 if other.used is None else 100 - other.used
                                               for other in relevant])
        if kind == "short":
            # Conserve longer allowances when using a short window.
            if any(window_kind(other) == "long" and (other.used is None or other.used >= 85)
                   for other in relevant):
                available = 0
        # Keep provider-supplied arbitrary strings out of logs and prompts.
        pool = window.pool if window.pool in {
            "codex:primary", "codex:secondary", "seven_day", "five_hour", "weekly:Fable",
            "seven_day_opus", "seven_day_sonnet", "weekly", "current", "monthly_total",
            "gemini-weekly", "gemini-5h", "3p-weekly", "3p-5h"
        } else digest(window.pool)
        readings.append(Capacity(provider, pool, kind, round(window.reset), round(available, 4),
                                 observed, pool, round(100 - window.used, 4)))
    return readings


def bank_record(record, now):
    provider, quantity, expiry = record["provider"], record["quantity"], epoch(record["expires_at"])
    if provider not in PROVIDERS or type(quantity) is not int or quantity < 0 or not expiry:
        raise Unavailable("invalid_record")
    label = record["label"]
    identity = digest(json.dumps([record.get("id"), None if record.get("id") else label]))
    pool = label if label in ("Full reset", "Fable reset") else "banked reset"
    return Capacity(provider, pool, "bank", round(expiry), quantity, now, "bank-" + identity)


def ready(item, now):
    if not isinstance(item, dict):
        return False
    if (item.get("status", "pending") not in ("pending", "ready", "queued", "open")
            or item.get("responsibility", "agent") != "agent" or item.get("ready") is False
            or any(item.get(field) for field in ("held", "blocked", "blocked_by", "requires_approval"))):
        return False
    for field in ("reminder", "not_before", "deferred_until"):
        if item.get(field) and (epoch(item[field]) or float("inf")) > now:
            return False
    title = str(item.get("title", "")).strip().lower()
    if title.startswith("post-freeze:") and now < epoch("2026-12-17T00:00:00-06:00"):
        return False
    return not title.startswith(("blocked:", "waiting:"))


def workloads(queue, tasks, now):
    counts = dict.fromkeys(ROLES, 0)
    active = queue.get("in_flight", [])
    waiting = queue.get("queued_after_in_flight", [])
    queued = queue.get("unattended_queue", [])
    if not all(isinstance(items, list) for items in (active, waiting, queued, tasks)):
        raise Unavailable("invalid_work_list")
    # An assignment can also be listed in Stoic while it waits in the queue.
    if active:
        active = active + waiting
    else:
        queued = queued + waiting
    occupied = {entry.get("repository") for entry in active if isinstance(entry, dict)}
    titles = {entry.get("title") for entry in active if isinstance(entry, dict)}
    titles.update(entry for entry in active if isinstance(entry, str))
    assigned = {entry["task_id"] for entry in active if isinstance(entry, dict) and entry.get("task_id")}
    for item in queued:
        if isinstance(item, str):
            item = {"title": item}
        if (ready(item, now) and any(str(item.get(field) or "").strip() for field in ("title", "task_id", "prompt"))
                and item.get("task_id") not in assigned
                and (not item.get("repository") or item["repository"] not in occupied)
                and (not item.get("title") or item["title"] not in titles)):
            counts["marshall"] += 1
    for task in tasks:
        role = str(task.get("assignee_role")).lower()
        role = {"engineering chief of staff": "marshall", "portfolio director": "singleton"}.get(role, role)
        if (role in counts and task.get("responsibility") == "agent" and task.get("status") == "pending"
                and str(task.get("title") or "").strip() and task["title"] not in titles and task.get("id") not in assigned
                and ready(task, now)):
            counts[role] += 1
    return counts


def host():
    metrics, errors = headroom.measure()
    result = headroom.evaluate("heavy-build", metrics, errors=errors)
    swap = metrics.get("swap") or {}
    parallel = (result["admitted"] and metrics["memory_free_percent"] >= 35
                and swap["used_percent"] <= 75 and (not swap["total_bytes"] or swap["free_bytes"] >= 2 * headroom.GIB))
    return {"admitted": result["admitted"], "parallel": parallel, "reasons": result["reasons"],
            "memory_free_percent": metrics["memory_free_percent"], "swap_used_percent": swap.get("used_percent")}


def instruction(role, batch):
    assignment = ("Follow agents/marshall/unattended_compute_protocol.md. Recheck the unattended queue "
                  "and agent-owned Marshall tasks across Walle. Select ready engineering work."
                  if role == "marshall" else
                  "Follow Singleton's charter and preflight. Recheck agent-owned Singleton tasks. "
                  "Select ready HoldCo work only. Respect capital and compute limits.")
    return ("Automatic subscription capacity check. Before planning use the bitter-lesson skill. "
            + assignment + " " + " ".join(batch) +
            " Recheck live provider-limits, models, host headroom and deadlines before dispatch. "
            "Use only the indicated subscriptions for useful authorized work. Preserve interactive headroom. "
            "For banked resets verify remaining inventory in ~/.local/state/token-utilization/banked_resets.json, "
            "use existing entitlements only when needed and authorized, and reconcile confirmed use. "
            "No purchases, paid overage, approvals, user interruptions or filler. Respect code freezes, "
            "one writer per repository and other active workers. Use quiet self-closing workers "
            "and instruct each to use the bitter-lesson skill before planning. "
            "If nothing qualifies, stop. Always finish with agent-coord turn silent.")


def initial_state():
    return {"version": 1, "deliveries": {}, "pending": {}, "windows": {}}


class Guard:
    def __init__(self, directory, apply):
        self.directory = directory
        self.apply = apply
        self.sender = os.getenv("AGENT_COORD_SESSION_ID") or os.getenv("CODEX_THREAD_ID")
        self.state = initial_state()
        self.report = {"mode": "apply" if apply else "dry_run", "errors": [], "actions": [],
                       "providers": {}, "windows": []}

    def failure(self, operation, error):
        self.report["errors"].append({"operation": operation, "time": iso(time.time()),
                                      "status": str(error) if isinstance(error, Unavailable) else type(error).__name__})

    def attempt(self, operation, function, fallback=None):
        try:
            return function()
        except Exception as error:
            self.failure(operation, error)
            return fallback

    def save(self):
        if self.apply:
            replace_json(self.directory / "state.json", self.state)

    def reconcile(self):
        # The CLI commits its request and message together. Check for a receipt
        # even when the original role has moved or the stage has already ended.
        for request, intent in list(self.state["pending"].items()):
            row = lookup("SELECT message_id FROM message_requests WHERE sender_session_id=? AND request_id=?",
                         (intent["sender"], request))
            if row:
                self.confirm(request, row[0])
            else:
                del self.state["pending"][request]

    def confirm(self, request, message_id):
        intent = self.state["pending"].pop(request)
        for key in intent["keys"]:
            self.state["deliveries"].setdefault(key, {})[intent["role"]] = {
                "message_id": message_id, "sent": intent["time"]}
        self.save()

    def submit(self, role, target, batch, now):
        keys = sorted(batch)
        if not self.apply:
            self.report["actions"].append({"role": role, "stages": keys, "status": "would_send"})
            return
        request = "subscription-capacity-" + digest(json.dumps([self.sender, role, target, keys]))
        self.state["pending"][request] = {"sender": self.sender, "role": role, "keys": keys, "time": now}
        self.save()
        message = instruction(role, [batch[key] for key in keys])
        result = json.loads(command(COORD, "send", "--full", "--session", target, "--classification",
                                    "action_required", "--no-reply-required", "--request-id", request, message))
        if (result.get("request_id") != request or result.get("recipient_session_id") != target
                or result.get("sender_session_id") != self.sender or type(result.get("id")) is not int):
            raise Unavailable("unconfirmed_receipt")
        self.confirm(request, result["id"])
        self.report["actions"].append({"role": role, "stages": keys, "status": "sent", "message_id": result["id"]})

    def collect(self):
        readings = []
        for provider in PROVIDERS:
            operation = "limits/" + provider
            request = str(uuid.uuid4())
            packet = self.attempt(operation, lambda: read_packet(provider, request))
            if packet is None:
                transport_error = self.report["errors"][-1]
                # Under pressure the app can finish while the CLI times out.
                # Only recover the receipt for this exact request.
                def completed_packet():
                    receipt = lookup("""SELECT result_json FROM app_control_requests
                        WHERE request_id=? AND sender_session_id=? AND operation='provider-limits'
                        AND status='completed'""", (request, self.sender))
                    return json.loads(receipt[0])["provider"] if receipt else None

                packet = self.attempt(operation + "/receipt", completed_packet)
                transport_error["receipt_recovered"] = packet is not None
            rows = self.attempt(operation, lambda: limits(provider, time.time(), packet)) if packet is not None else None
            if rows is None:
                self.report["providers"][provider] = self.report["errors"][-1]["status"]
            else:
                readings.extend(rows)
                self.report["providers"][provider] = len(rows)
        records = self.attempt("inventory", lambda: json.loads(BANK.read_text())["banked_resets"], [])
        if not isinstance(records, list):
            self.failure("inventory", Unavailable("invalid_inventory"))
            return readings
        for index, record in enumerate(records):
            item = self.attempt(f"inventory/{index}", lambda: bank_record(record, time.time()))
            if item:
                readings.append(item)
        return readings

    def evaluate(self, readings, now):
        candidates = {}
        history = self.state["windows"]
        for item in readings:
            # Claude expresses some deadlines relative to request time. Retain
            # the first estimate across sub-minute jitter, never across cycles.
            prefix = f"{item.provider}/{item.identity}/"
            deadline = item.deadline
            if item.provider == "claude" and item.kind != "bank":
                for key, previous in history.items():
                    if key.startswith(prefix) and abs(previous["deadline"] - deadline) <= 60:
                        deadline = previous["deadline"]
                        break
            identity = prefix + str(deadline)
            stage = item.stage(now)
            row = {"provider": item.provider, "pool": item.pool, "kind": item.kind,
                   "deadline": deadline, "expires_at": iso(item.deadline), "observed_at": iso(item.observed),
                   "remaining": item.remaining, "stage_minutes": stage // 60 if stage else None}
            if item.unused_percent is not None:
                row["unused_percent"] = item.unused_percent
            self.report["windows"].append(row)
            if item.deadline > now:
                history[identity] = row
            if stage:
                key = f"{identity}/{stage}"
                candidates[key] = item
        # Keep recent pre-reset observations alongside confirmed wakes for audit.
        self.state["windows"] = {key: row for key, row in history.items()
                                 if epoch(row["observed_at"]) > now - 30 * DAY}
        self.state["deliveries"] = {key: roles for key, roles in self.state["deliveries"].items()
                                    if int(key.split("/")[-2]) > now - 30 * DAY}
        return candidates

    def measure_host(self):
        self.report["host"] = host()
        if "required_measurement_unavailable" in self.report["host"]["reasons"]:
            self.failure("headroom", Unavailable("measurement_unavailable"))
        return self.report["host"]["admitted"]

    def route(self, candidates, now):
        queue = self.attempt("engineering_queue", lambda: json.loads(QUEUE.read_text()))
        if queue is None:
            # Without in-flight assignments we cannot rule out duplicate work.
            return "incomplete_check"
        tasks = self.attempt("task_inbox", lambda: json.loads(command(
            PYTHON, "-B", str(TASKS), "inbox", "--format", "json"))["tasks"])
        counts = workloads(queue, [] if tasks is None else tasks, now)
        self.report["ready_work"] = counts
        if not any(counts.values()):
            return "incomplete_check" if tasks is None else "no_ready_work"
        batches = {role: {} for role in ROLES}
        for key, item in candidates.items():
            sent = self.state["deliveries"].get(key, {})
            parallel = (self.report["host"]["parallel"] and item.kind != "bank"
                        and item.remaining >= 35 and all(counts.values()))
            if sent and not parallel:
                continue
            primary = "marshall" if counts["marshall"] else "singleton"
            roles = ROLES if parallel else (primary,)
            for role in roles:
                if role in sent:
                    continue
                deadline, stage = map(int, key.split("/")[-2:])
                # Deterministic text keeps retries identical when percentages change.
                description = "banked reset expires" if item.kind == "bank" else "allowance resets"
                batches[role][key] = (f"{item.provider} {item.pool} {description} at {iso(deadline)} "
                                      f"({stage // 60} minute stage).")
        for role, batch in batches.items():
            if not batch:
                continue
            target = self.attempt("resolve/" + role, lambda: resolve(role))
            if not target:
                continue
            # A first dispatch or slow task lookup may have consumed the reserve.
            if not self.measure_host():
                if not self.report["actions"]:
                    return "host_pressure"
                break
            if role == "singleton" and counts["marshall"] and not self.report["host"]["parallel"]:
                continue
            # Collection, task lookup and a previous send can take time.
            # Recheck the actual stage immediately before each submission.
            current = time.time()
            batch = {key: text for key, text in batch.items()
                     if candidates[key].stage(current) == int(key.rsplit("/", 1)[1])}
            if batch:
                self.attempt("send/" + role, lambda: self.submit(role, target, batch, current))
        if self.report["actions"]:
            return "dispatched" if self.apply else "would_dispatch"
        return "deferred_or_already_sent"

    def run(self):
        state_path = self.directory / "state.json"
        if state_path.exists():
            self.state = json.loads(state_path.read_text())
            if self.state["version"] != 1:
                raise Unavailable("invalid_state_version")
        if self.sender == SERVICE and self.apply:
            if not lookup("SELECT 1 FROM sessions WHERE session_id=? AND ended_at IS NULL", (SERVICE,)):
                command(COORD, "register", "--client", "codex", "--cwd", str(Path(__file__).resolve().parents[1]),
                        "--name", "Subscription capacity guard")
        self.reconcile()
        readings = self.collect()
        unavailable = [name for name, count in self.report["providers"].items() if not isinstance(count, int)]
        self.report["unavailable_providers"] = unavailable
        now = time.time()
        self.report["checked_at"] = iso(now)
        candidates = self.evaluate(readings, now)
        if candidates or not self.apply:
            self.measure_host()
        if not candidates:
            outcome = ("incomplete_check" if unavailable or any(
                error["operation"].startswith("inventory") for error in self.report["errors"])
                else "no_expiring_capacity")
        elif not self.report["host"]["admitted"]:
            outcome = "host_pressure"
        else:
            outcome = self.route(candidates, now)
        self.report["outcome"] = outcome
        submitted = {key for action in self.report["actions"] for key in action["stages"]}
        for key in candidates:
            decision = "deferred_or_already_sent" if submitted and key not in submitted else outcome
            self.state["windows"][key.rsplit("/", 1)[0]]["last_decision"] = decision
        self.save()


def execute(directory, apply):
    guard = Guard(directory, apply)
    try:
        guard.run()
    except Exception as error:
        guard.failure("guard", error)
        guard.report["outcome"] = "failed"
    if apply:
        replace_json(directory / "latest.json", guard.report)
        errors = guard.report["errors"]
        if errors:
            path = directory / "failures.json"
            try:
                prior = json.loads(path.read_text())
            except (FileNotFoundError, ValueError):
                prior = []
            for error in errors:
                previous = next((row for row in prior if row["operation"] == error["operation"]
                                 and row["status"] == error["status"]
                                 and row.get("receipt_recovered") == error.get("receipt_recovered")), None)
                if previous:
                    prior.remove(previous)
                    error = {**error, "first": previous.get("first", previous["time"]),
                             "count": previous.get("count", 1) + 1}
                prior.append(error)
            replace_json(path, prior[-200:])
    return guard.report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--dry-run", action="store_true", help="Live read without waking or saving state (default)")
    mode.add_argument("--status", action="store_true", help="Read the last automatic check without making live calls")
    args = parser.parse_args()
    if args.status:
        try:
            print((STATE / "latest.json").read_text())
        except FileNotFoundError:
            print(json.dumps({"outcome": "no_completed_check"}))
            return 1
        return 0
    if not args.apply:
        report = execute(STATE, False)
        print(json.dumps(report, indent=2))
    else:
        os.umask(0o077)
        STATE.mkdir(parents=True, exist_ok=True)
        with (STATE / "run.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 75
            report = execute(STATE, True)
    return int(report.get("outcome") == "failed")


if __name__ == "__main__":
    raise SystemExit(main())
