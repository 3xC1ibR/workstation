"""Low-token Stoic task agenda: park items, read the agent inbox, and record decisions.

Stoic tasks are the source of truth. agreement.responsibility says who is
responsible (user, agent or undetermined); assignee_role names the agent role
that holds a task. Agenda history lives in the task's metadata object.
"""

import argparse
import difflib
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode

from read_context import AuthenticatedAPI, agent_token, http_error

LEADS = {
    "0min": 0,
    "5min": 5,
    "15min": 15,
    "30min": 30,
    "1hour": 60,
    "2hours": 120,
    "1day": 1440,
    "2days": 2880,
    "1week": 10080,
}
HELD_REASONS_LIMIT = 5
HISTORY_LIMIT = 50
MATCH_THRESHOLD = 0.85
PAGE = 200
MAX_TASKS = 2000
IDENTIFIER = re.compile(r"[0-9a-f]{32}")


class UsageError(ValueError):
    """An argument the user can correct; no request was sent."""


def now_utc():
    return datetime.now(timezone.utc)


def iso(moment):
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_time(value, *, now=None):
    """Accept ISO 8601 (naive means local time) or HH:MM for the next local occurrence."""
    now = now or now_utc()
    if re.fullmatch(r"\d{1,2}:\d{2}", value):
        hour, minute = map(int, value.split(":"))
        if hour > 23 or minute > 59:
            raise UsageError(f"Invalid time {value!r}.")
        local = now.astimezone()
        moment = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if moment <= local:
            moment += timedelta(days=1)
        return moment.astimezone(timezone.utc)
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise UsageError(
            f"Invalid time {value!r}; use ISO 8601 (2026-12-09T21:30) or HH:MM."
        ) from None
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return moment.astimezone(timezone.utc)


def parse_moment(value):
    if not value:
        return None
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def reminder_fields(remind, target, due, existing_due, *, now=None):
    """Translate --remind (a lead or a time) into Stoic's due_date and reminder_time."""
    fields = {}
    if due is not None:
        fields["due_date"] = iso(due)
    if remind is not None:
        effective_due = due or existing_due
        if remind in LEADS:
            if effective_due is None:
                raise UsageError(f"--remind {remind} is a lead time; also pass --due.")
            lead = remind
        else:
            moment = parse_time(remind, now=now)
            lead = None
            if effective_due is not None:
                seconds = (effective_due - moment).total_seconds()
                lead = next(
                    (k for k, v in LEADS.items() if abs(v * 60 - seconds) < 1), None
                )
            if lead is None:
                if effective_due is not None and (due is not None or moment < effective_due):
                    raise UsageError(
                        "--remind must be at the due time or "
                        + ", ".join(k for k in LEADS if k != "0min")
                        + " before it. To remind at that exact time, also pass"
                        " --due with the same time."
                    )
                # A reminder at or after the due time moves the due time (a punt).
                fields["due_date"] = iso(moment)
                lead = "0min"
        fields.update(reminder_enabled=True, reminder_time=lead)
    if target is not None:
        fields["reminder_target"] = target
    return fields


STOPWORDS = {
    "a", "an", "and", "the", "to", "of", "for", "on", "in", "at", "about", "with",
    "my", "me", "our", "please", "it", "this", "that", "re",
}


def normalize_title(title):
    return " ".join(re.sub(r"[^\w\s]", " ", title.lower()).split())


def content_words(title):
    words = []
    for word in normalize_title(title).split():
        if word in STOPWORDS:
            continue
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        words.append(word)
    return words


def typo(left, right):
    """Only long, digit-free words may differ, and only by a small edit."""
    if any(c.isdigit() for c in left + right) or min(len(left), len(right)) < 5:
        return False
    return difflib.SequenceMatcher(None, left, right).ratio() >= 0.8


def similarity(left, right):
    """1.0 when both titles name the same item; 0.0 when any content word differs.

    A distinct name, number, date or place makes a different item, so near-equal
    titles such as "Call John" and "Call Jane" are never merged.
    """
    a, b = content_words(left), content_words(right)
    if not a or not b:
        return 0.0
    if sorted(a) == sorted(b):
        return 1.0
    extra_a = [w for w in a if w not in b]
    extra_b = [w for w in b if w not in a]
    if len(extra_a) != len(extra_b) or len(extra_a) > 1:
        return 0.0
    if not typo(extra_a[0], extra_b[0]):
        return 0.0
    return round(difflib.SequenceMatcher(None, " ".join(a), " ".join(b)).ratio(), 3)


def related(title, tasks, limit=3):
    """Open tasks sharing most content words; listed in a creation receipt only."""
    words = set(content_words(title))
    scored = []
    for task in tasks:
        other = set(content_words(task["title"]))
        if words and other:
            overlap = len(words & other) / len(words | other)
            if overlap >= 0.5:
                scored.append((-overlap, task["id"], task["title"]))
    return [{"id": i, "title": t} for _, i, t in sorted(scored)[:limit]]


def best_match(title, tasks):
    scored = sorted(
        ((similarity(title, task["title"]), task["id"], task) for task in tasks),
        key=lambda row: (-row[0], row[1]),
    )
    if scored and scored[0][0] >= MATCH_THRESHOLD:
        return scored[0][2], scored[0][0]
    return None, 0.0


def append_capped(items, entry, limit=HISTORY_LIMIT):
    kept = [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []
    return [*kept, entry][-limit:]


def entries(metadata, key):
    """Convention lists written by other clients may hold malformed entries; skip them."""
    value = metadata.get(key)
    return [entry for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []


def held_count(metadata):
    value = metadata.get("held_count")
    return value if type(value) is int and value >= 0 else 0


def record_hold(metadata, reason, moment):
    metadata["held_count"] = held_count(metadata) + 1
    reasons = entries(metadata, "held_reasons")
    if reasons and reasons[-1].get("reason") == reason:
        reasons[-1] = {**reasons[-1], "at": moment}
    else:
        reasons.append({"at": moment, "reason": reason})
    metadata["held_reasons"] = reasons[-HELD_REASONS_LIMIT:]


def counts(task):
    metadata = task.get("metadata") if isinstance(task.get("metadata"), dict) else {}
    return {
        "mentions": len(entries(metadata, "user_mentions")),
        "punts": sum(1 for s in entries(metadata, "surfaced") if s.get("outcome") == "punted"),
        "held": held_count(metadata),
    }


class TaskClient:
    def __init__(self, api):
        self.api = api

    def call(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        text = self.api.request(method, path, data)
        return json.loads(text) if text else None

    def tasks(self, **query):
        rows, offset = [], 0
        while offset < MAX_TASKS:
            page = self.call(
                "GET",
                "/api/tasks?"
                + urlencode({**query, "limit": PAGE, "offset": offset}, doseq=True),
            )
            rows.extend(page["items"])
            if page.get("next_offset") is None:
                return rows
            offset = page["next_offset"]
        return rows

    def task(self, identity):
        return self.call("GET", "/api/tasks/" + identity)

    def project_id(self, value):
        if IDENTIFIER.fullmatch(value):
            return value
        projects = self.call("GET", "/api/projects?limit=100")
        wanted = normalize_title(value)
        exact = [p for p in projects if normalize_title(p["name"]) == wanted]
        if len(exact) == 1:
            return exact[0]["id"]
        scored = sorted(
            ((similarity(value, p["name"]), p["id"]) for p in projects), reverse=True
        )
        if scored and scored[0][0] >= MATCH_THRESHOLD and (
            len(scored) == 1 or scored[1][0] < scored[0][0]
        ):
            return scored[0][1]
        raise UsageError(f"No single project matches {value!r}; pass its ID.")


def receipt(action, task, **extra):
    return {
        "action": action,
        "id": task["id"],
        "title": task["title"],
        "status": task["status"],
        "assignee_role": task.get("assignee_role"),
        "due": task.get("due_date"),
        "reminder": task.get("reminder_time") if task.get("reminder_enabled") else None,
        "reminder_target": task.get("reminder_target", "user"),
        **counts(task),
        **extra,
    }


def role_value(value):
    return None if value is None or value.lower() in {"none", "null", ""} else value


def park(client, args, now=None):
    now = now or now_utc()
    moment = iso(now)
    role = role_value(args.role)
    if args.reminder_target == "agent" and not role:
        raise UsageError("--reminder-target agent requires --role.")
    due = parse_time(args.due, now=now) if args.due else None
    mention = {"at": moment, "source": args.source or "conversation"}
    if args.note:
        mention["note"] = args.note
    if args.requested and (args.who != "user" or not (args.source or "").strip()):
        raise UsageError("--requested needs --who user and --source, a link to the user's request.")
    match, score, open_tasks = None, 0.0, []
    if not args.force_new:
        open_tasks = client.tasks(open="true")
        match, score = best_match(args.title, open_tasks)
    if match:
        task = client.task(match["id"])
        metadata = dict(task.get("metadata") or {})
        metadata["user_mentions"] = append_capped(metadata.get("user_mentions"), mention)
        body = {"metadata": metadata}
        agreement = task.get("agreement") or {}
        if args.requested and agreement.get("state", "unknown") == "unknown":
            body["agreement"] = {
                "responsibility": "user",
                **agreement,
                "state": "confirmed",
                "source": args.source,
            }
        if role:
            body["assignee_role"] = role
        target = args.reminder_target
        if args.remind and target is None and role:
            target = "agent" if args.who == "agent" else None
        body.update(
            reminder_fields(
                args.remind, target, due, parse_moment(task.get("due_date")), now=now
            )
        )
        updated = client.call("PATCH", "/api/tasks/" + task["id"], body)
        return receipt("mentioned", updated, match_score=score)
    body = {
        "title": args.title,
        "description": args.note or "",
        "agreement": {"responsibility": args.who, "source": args.source or ""},
        "metadata": {"user_mentions": [mention], "held_count": 0},
    }
    if args.requested:
        body["agreement"]["state"] = "confirmed"
    if role:
        body["assignee_role"] = role
    target = args.reminder_target
    if args.remind and target is None and args.who == "agent" and role:
        target = "agent"
    body.update(reminder_fields(args.remind, target, due, None, now=now))
    path = "/api/tasks"
    if args.project:
        path += "?" + urlencode({"project_id": client.project_id(args.project)})
    created = receipt("created", client.call("POST", path, body))
    similar = related(args.title, open_tasks)
    # A near-duplicate is reported, not merged; merge it with touch --mention if it is the same item.
    return {**created, "similar": similar} if similar else created


def touch(client, args, now=None):
    now = now or now_utc()
    moment = iso(now)
    task = client.task(args.task_id)
    metadata = dict(task.get("metadata") or {})
    body, actions = {}, []
    if args.hold:
        record_hold(metadata, args.hold, moment)
        actions.append("held")
    for outcome, reason in (
        ("punted", args.punt),
        ("acted", args.acted),
        ("dismissed", args.dismiss),
    ):
        if reason:
            metadata["surfaced"] = append_capped(
                metadata.get("surfaced"),
                {"at": moment, "outcome": outcome, "reason": reason},
            )
            actions.append(outcome)
    if args.mention:
        metadata["user_mentions"] = append_capped(
            metadata.get("user_mentions"),
            {"at": moment, "source": args.source or "conversation", "note": args.mention},
        )
        actions.append("mentioned")
    if {"held", "punted", "acted", "dismissed"} & set(actions):
        metadata["last_reviewed_at"] = moment
    if metadata != (task.get("metadata") or {}):
        body["metadata"] = metadata
    if args.done and args.wont_do:
        raise UsageError("Use either --done or --wont-do.")
    if args.done:
        body["status"] = "done"
        actions.append("done")
    if args.wont_do:
        body.update(status="wont_do", wont_do_note=args.wont_do)
        actions.append("wont_do")
    target = args.reminder_target
    if args.role is not None:
        role = role_value(args.role)
        body["assignee_role"] = role
        actions.append("role")
        if role is None and target is None and task.get("reminder_target") == "agent":
            # An agent reminder cannot outlive its role; it returns to the user.
            target = "user"
    elif target == "agent" and not task.get("assignee_role"):
        raise UsageError("--reminder-target agent requires a role; pass --role.")
    if (
        args.remind
        and target is None
        and not task.get("reminder_enabled")
        and body.get("assignee_role", task.get("assignee_role"))
        and (task.get("agreement") or {}).get("responsibility") == "agent"
    ):
        # A new reminder on an agent-held task wakes the role, not the user.
        target = "agent"
    due = parse_time(args.due, now=now) if args.due else None
    reminder = reminder_fields(
        args.remind, target, due, parse_moment(task.get("due_date")), now=now
    )
    if reminder:
        body.update(reminder)
        actions.append("reminder")
    if not body:
        raise UsageError("Nothing to change; pass at least one action.")
    updated = client.call("PATCH", "/api/tasks/" + task["id"], body)
    return receipt("+".join(actions), updated)


def personal_moment(task):
    """The Today to-do date (midnight UTC), or None; Today to-dos have no due_date."""
    value = (task.get("metadata") or {}).get("personal_date")
    return parse_moment(value[:10]) if value else None


def effective_moment(task):
    return parse_moment(task.get("due_date")) or personal_moment(task)


def date_flag(task, now):
    """OVERDUE, TODAY (a Today to-do for the current local date) or due, else -."""
    due = parse_moment(task.get("due_date"))
    personal = personal_moment(task)
    if due:
        return "OVERDUE" if due <= now else "due"
    if personal:
        today = now.astimezone().date()
        if personal.date() == today:
            return "TODAY"
        return "OVERDUE" if personal.date() < today else "due"
    return "-"


def is_user_slice(task):
    """The user's own active work: user-held, no agent role, with a date."""
    return (
        (task.get("agreement") or {}).get("responsibility") == "user"
        and not task.get("assignee_role")
        and effective_moment(task) is not None
    )


def agenda_key(task, now):
    due = effective_moment(task)
    c = counts(task)
    bucket = 0 if due and due <= now else 1 if due else 2
    return (
        bucket,
        due or datetime.max.replace(tzinfo=timezone.utc),
        -c["mentions"],
        -c["punts"],
        -c["held"],
        task["created_at"],
        task["id"],
    )


def inbox(client, args, now=None):
    now = now or now_utc()
    truncated = 0
    if args.user:
        rows = [t for t in client.tasks(open="true") if is_user_slice(t)]
        scope = "user"
    elif args.role:
        rows = client.tasks(open="true", assignee_role=args.role)
        scope = "role " + args.role
    elif args.unassigned:
        rows = client.tasks(open="true", unassigned_role="true")
        scope = "unassigned"
    else:
        rows = client.tasks(open="true")
        scope = "all open"
        if not args.all_open:
            rows = [
                t
                for t in rows
                if t.get("assignee_role")
                or (t.get("agreement") or {}).get("responsibility") == "agent"
            ]
            scope = "agent agenda"
    rows.sort(key=lambda task: agenda_key(task, now))
    if args.user:
        truncated = max(0, len(rows) - args.limit)
        rows = rows[: args.limit]
    if args.format == "json":
        return {
            "scope": scope,
            "at": iso(now),
            "truncated": truncated,
            "tasks": [
                {
                    **receipt("listed", t),
                    "responsibility": (t.get("agreement") or {}).get("responsibility"),
                    "last_reviewed_at": (t.get("metadata") or {}).get("last_reviewed_at"),
                    "personal_date": (t.get("metadata") or {}).get("personal_date"),
                    "overdue": agenda_key(t, now)[0] == 0,
                }
                for t in rows
            ],
        }
    lines = [f"{len(rows)} tasks ({scope}) at {iso(now)}; id flag due m/p/h role | title"]
    for t in rows:
        due = parse_moment(t.get("due_date"))
        personal = personal_moment(t)
        flag = date_flag(t, now)
        shown = iso(due)[:16] if due else personal.date().isoformat() if personal else "-"
        c = counts(t)
        reminder = (
            f" r={t['reminder_time']}:{t.get('reminder_target', 'user')}"
            if t.get("reminder_enabled")
            else ""
        )
        lines.append(
            f"{t['id']} {flag} {shown} "
            f"{c['mentions']}/{c['punts']}/{c['held']} {t.get('assignee_role') or '-'}"
            f"{reminder} | {t['title'][:100]}"
        )
    if truncated:
        lines.append(f"... {truncated} more not shown (truncated at --limit {args.limit})")
    return "\n".join(lines)


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    remind_help = "ISO time, HH:MM, or a lead before --due (0min ... 1week)"

    p = commands.add_parser("park", help="Record an item; a close open match gets a mention")
    p.add_argument("title")
    p.add_argument("--who", choices=["user", "agent"], required=True)
    p.add_argument("--role", help="Agent role that holds the task")
    p.add_argument("--due", help="ISO time or HH:MM")
    p.add_argument("--remind", help=remind_help)
    p.add_argument("--reminder-target", choices=["agent", "user"])
    p.add_argument("--project", help="Project name or ID")
    p.add_argument("--source", help="URL or origin of the request")
    p.add_argument(
        "--requested",
        action="store_true",
        help="The user asked to save this item; records it as confirmed. Needs --who user and --source",
    )
    p.add_argument("--note")
    p.add_argument("--force-new", action="store_true")

    i = commands.add_parser("inbox", help="Deterministic digest of the agenda")
    scope = i.add_mutually_exclusive_group()
    scope.add_argument("--role")
    scope.add_argument("--unassigned", action="store_true")
    scope.add_argument("--all-open", action="store_true")
    scope.add_argument(
        "--user",
        action="store_true",
        help="The user's own dated tasks (Today to-dos and dated obligations), no role-held work",
    )
    i.add_argument("--limit", type=int, default=25, help="Cap for --user (default 25)")
    i.add_argument("--format", choices=["compact", "json"], default="compact")

    t = commands.add_parser("touch", help="Record a decision on one task in one update")
    t.add_argument("task_id")
    t.add_argument("--hold", metavar="REASON", help="Silently keep holding it")
    t.add_argument("--punt", metavar="REASON", help="Surfaced; the user deferred it")
    t.add_argument("--acted", metavar="NOTE", help="Surfaced or handled")
    t.add_argument("--dismiss", metavar="REASON")
    t.add_argument("--mention", metavar="NOTE", help="The user raised it again")
    t.add_argument("--source")
    t.add_argument("--done", action="store_true")
    t.add_argument("--wont-do", metavar="REASON")
    t.add_argument("--role", help="New role, or none to clear it")
    t.add_argument("--due", help="New due time: ISO or HH:MM")
    t.add_argument("--remind", help=remind_help)
    t.add_argument("--reminder-target", choices=["agent", "user"])
    return root


def main(argv=None, client=None):
    args = parser().parse_args(argv)
    try:
        client = client or TaskClient(AuthenticatedAPI(agent_token()))
        result = {"park": park, "inbox": inbox, "touch": touch}[args.command](
            client, args
        )
    except HTTPError as error:
        print(http_error(error), file=sys.stderr)
        return 1
    except URLError as error:
        print(f"Stoic is unreachable: {error.reason}", file=sys.stderr)
        return 1
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    print(result if isinstance(result, str) else json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
