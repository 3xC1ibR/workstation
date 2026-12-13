#!/usr/bin/env python3
"""Audit pending Status deliveries against GitHub, local Git, dates and optional Stoic records."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import fcntl
from hashlib import sha256
import json
from math import floor
import os
from pathlib import Path
import re
import subprocess
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from delivery_store import Deliveries
from register_status import inbox_directory
from status_store import StatusError
from triage_metadata import parse_timestamp


PENDING_PLACES = {"needs_response", "unread_report"}
GITHUB_REPOSITORY = r"([A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+)"
PULL_URL = re.compile(rf"https://github\.com/{GITHUB_REPOSITORY}/pull/([1-9][0-9]*)\b", re.I)
BRANCH_NAME = r"[A-Za-z0-9][A-Za-z0-9_./-]{0,199}"
COMPARE_URL = re.compile(rf"https://github\.com/{GITHUB_REPOSITORY}/compare/main\.\.\.({BRANCH_NAME})", re.I)
PULL_NUMBER = re.compile(r"\b(?:PR|pull request)\s*#?([1-9][0-9]*)\b", re.I)
GIT_BRANCH = re.compile(rf"\b(?:branch|ref)\s+[`“]({BRANCH_NAME})[`”]|"
                        rf"\b(?:branch|ref)\s+([A-Za-z0-9_]+(?:[-/]{BRANCH_NAME}))|"
                        rf"(?<![\w/])((?:fix|feat|bugfix|feature|hotfix|chore|release)/{BRANCH_NAME})", re.I)
GIT_COMMIT = re.compile(r"\bcommit\s+[`“]?([a-f0-9]{7,40}|[a-f0-9]{64})\b|"
                        r"`([a-f0-9]{7,40}|[a-f0-9]{64})`", re.I)
LOCAL_PATH = re.compile(r"(?<![\w/])(/[\w./-]+)")
MAIN_REFERENCE = re.compile(r"`([A-Za-z0-9_.-]+)/main`")
STOIC_LINK = re.compile(r"stoic://projects?/([A-Za-z0-9_-]+)|"
                        r"https://(?:[\w-]+\.)?tryblume\.ai"
                        r"/(?:api/search/records/project/|(?:api/)?projects/)([a-f0-9-]{32,36})\b", re.I)
PROJECT_FIELD = re.compile(r"^\s*(?:#{1,6}\s+)?(?:\*\*)?Stoic project:(?:\*\*)?\s*([^\n]+)", re.M | re.I)
PROJECT_ALIASES = {"holdco": "HoldCo"}
PROJECT_STATES = {"planning", "active", "paused", "archived", "completed"}
STOPPED_PROJECT_STATES = {"paused", "archived", "completed"}
PR_FIELDS = "state,isDraft,headRefOid,headRefName,baseRefName,mergedAt,closedAt,mergeCommit,url"

MONTHS = {name: index for index, name in enumerate(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}
MONTH_LABEL = ("Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
               "Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?")
MONTH_DATE = rf"(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+)?({MONTH_LABEL})\.?\s+([0-9]{{1,2}})"
RANGE_SEPARATOR = r"\s*(?:-|–|—|\bto\b|\bthrough\b)\s*"
MONTH_RANGE = re.compile(
    rf"\b{MONTH_DATE}(?:,?\s+(\d{{4}}))?{RANGE_SEPARATOR}(?:{MONTH_DATE}|([0-9]{{1,2}}))"
    r"(?:,?\s+(\d{4}))?(?!\d|:\d)", re.I)
ISO_RANGE = re.compile(rf"\b(\d{{4}}-\d{{2}}-\d{{2}}){RANGE_SEPARATOR}(\d{{4}}-\d{{2}}-\d{{2}})\b", re.I)
WINDOW_FIELD = re.compile(
    r"^\s*(?:#{1,6}\s+)?(?:\*\*)?(?:Decision window|Delivery window|Window):(?:\*\*)?\s*(.+)$", re.M | re.I)


def evidence(kind, source, detail, **facts):
    return {"kind": kind, "source": source, "detail": detail, **facts}


class Probes:
    """Run read-only probes and retain a bounded, credential-free failure history."""

    def __init__(self, log, timeout=20):
        self.log = log
        self.timeout = timeout
        self.failures = 0
        self.delivery = None

    def failure(self, surface, operation, context, error):
        self.failures += 1
        # Command arguments and stderr can contain auth material or user text.
        context_id = sha256(str(context).encode()).hexdigest()[:16]
        entry = {"timestamp": datetime.now(timezone.utc).isoformat(), "surface": surface, "operation": operation,
                 "delivery": self.delivery, "context_id": context_id, "error": error}
        self.log.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.log.with_suffix(".lock")
        with os.fdopen(os.open(lock_path, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            # Rotate under the same lock. Both retained files stay below 128 KiB.
            if self.log.exists() and self.log.stat().st_size >= 120 * 1024:
                self.log.replace(self.log.with_suffix(".previous.jsonl"))
            with os.fdopen(os.open(self.log, os.O_CREAT | os.O_NOFOLLOW | os.O_APPEND | os.O_WRONLY,
                                   0o600), "a", encoding="utf-8") as output:
                output.write(json.dumps(entry) + "\n")
        return evidence("probe_failed", surface, f"{operation}: {error} (context {context_id})",
                        operation=operation, context_id=context_id, error=error)

    def run(self, surface, operation, context, args, *, absent=(), env=None):
        try:
            result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                                    errors="surrogateescape", timeout=self.timeout, env=env)
        except FileNotFoundError:
            return None, self.failure(surface, operation, context, "executable unavailable")
        except subprocess.TimeoutExpired:
            return None, self.failure(surface, operation, context, "timed out")
        except OSError:
            return None, self.failure(surface, operation, context, "process could not start")
        if result.returncode in absent:
            return None, None
        if result.returncode:
            return None, self.failure(surface, operation, context, f"exit status {result.returncode}")
        return result.stdout, None


def safe_ref(value):
    return bool(re.fullmatch(BRANCH_NAME, value)) and not any(
        part.startswith(".") or part.lower().endswith(".lock") or not part for part in value.split("/")
    ) and ".." not in value and not value.endswith(".")


def record_text(record, body):
    links = record.get("links") or []
    decision = record.get("decision") or {}
    actions = [record.get("recommended_default") or "", decision.get("question") or "",
               *(decision.get("options") or [])]
    plans = record.get("plan_diffs") or ([record["plan_diff"]] if record.get("plan_diff") else [])
    rows = [row for plan in plans for row in plan["changes"]]
    row_text = ["\n".join(row[key] for key in ("target", "proposed") if row.get(key)) for row in rows]
    document = "\n".join([record["title"], record.get("summary") or "", body, *actions, *row_text])
    targets = "\n".join(link["target"] for link in links)
    return document, targets, actions, row_text


def github_references(pattern, sources):
    references = {}
    for source, text in sources.items():
        for repository, identifier in pattern.findall(text):
            references.setdefault((repository.lower(), identifier), []).append(source)
    return {key: sorted(set(value)) for key, value in references.items()}


def dated_windows(record, body, zone):
    received = parse_timestamp(record["received_at"]).astimezone(zone).date()
    for source, text in [("title", record["title"]), *[("document window", field) for field in WINDOW_FIELD.findall(body)]]:
        for match in ISO_RANGE.finditer(text):
            try:
                start, end = map(date.fromisoformat, match.groups())
            except ValueError:
                continue
            if start <= end:
                yield source, match[0], start, end
        for match in MONTH_RANGE.finditer(text):
            start_month, start_day, start_year, end_month, end_day, same_month_day, end_year = match.groups()
            first_month = MONTHS[start_month[:3].title()]
            last_month = MONTHS[end_month[:3].title()] if end_month else first_month
            first_year = int(start_year or end_year or received.year)
            if not start_year and end_year and last_month < first_month:
                first_year -= 1
            last_year = int(end_year or (first_year + (last_month < first_month)))
            try:
                start = date(first_year, first_month, int(start_day))
                end = date(last_year, last_month, int(end_day or same_month_day))
                if not (start_year or end_year):
                    # Resolve yearless edition titles against the publication date, including New Year.
                    offset = min((-1, 0, 1), key=lambda year: abs(
                        (date(first_year + year, first_month, int(start_day)) - received).days))
                    start = date(first_year + offset, first_month, int(start_day))
                    end = date(last_year + offset, last_month, int(end_day or same_month_day))
            except ValueError:
                continue
            if start <= end:
                yield source, match[0], start, end


class Verifier:
    def __init__(self, store, probes, projects_root, now, zone, age_days, check_stoic, project_states):
        self.store = store
        self.probes = probes
        self.projects_root = projects_root.resolve()
        self.now = now
        self.zone = zone
        self.age_days = age_days
        self.check_stoic = check_stoic
        self.project_states = project_states
        self.github_cache = {}
        self.stoic_cache = {}
        self.main_cache = {}
        self.git_env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1"}
        self.github_env = {**os.environ, "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1"}
        self.stoic_tool = Path.home() / ".agents/skills/stoic-lite/scripts/stoic_io.py"

    def git(self, repository, operation, *args, absent=()):
        return self.probes.run("git", operation, (str(repository), *args),
                               ["git", "-C", str(repository), "--literal-pathspecs", *args],
                               absent=absent, env=self.git_env)

    def local_repository(self, path):
        try:
            path = Path(path).resolve()
        except (OSError, RuntimeError):
            return None
        if not path.is_relative_to(self.projects_root):
            return None
        for directory in (path, *path.parents):
            if directory == self.projects_root:
                break
            if (directory / ".git").exists():
                return directory
        return None

    def named_repositories(self, name):
        for parent in (self.projects_root, self.projects_root / "apps", self.projects_root / "experiments"):
            candidate = parent / name
            if (candidate / ".git").exists():
                repository = self.local_repository(candidate)
                if repository:
                    yield repository

    def github_repository(self, slug, local_repositories, facts):
        name = slug.split("/")[1]
        candidates = {*local_repositories, *self.named_repositories(name)}
        found = []
        for candidate in sorted(candidates):
            remote, error = self.git(candidate, "read origin", "config", "--get", "remote.origin.url", absent=(1,))
            if error:
                facts.append(error)
            if not remote:
                continue
            match = re.fullmatch(rf"(?:https://(?:[^/@\s]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)"
                                 rf"{GITHUB_REPOSITORY}", remote.strip(), re.I)
            if match and match[1].lower().removesuffix(".git") == slug:
                found.append(candidate)
        return found[0] if found else None

    def fetch_pull(self, slug, number):
        key = slug, number
        if key not in self.github_cache:
            output, error = self.probes.run("github", "read pull request", key,
                                            ["gh", "pr", "view", number, "-R", slug, "--json", PR_FIELDS],
                                            env=self.github_env)
            try:
                data = json.loads(output) if output is not None else None
                if output is not None:
                    if not isinstance(data, dict) or data.get("state") not in {"OPEN", "MERGED", "CLOSED"}:
                        raise ValueError
                    if not isinstance(data.get("baseRefName"), str) or type(data.get("isDraft")) is not bool:
                        raise ValueError
                    head = data.get("headRefOid")
                    if head and (not isinstance(head, str) or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", head)):
                        raise ValueError
            except (TypeError, ValueError):
                data, error = None, self.probes.failure("github", "read pull request", key, "invalid response")
            self.github_cache[key] = data, error
        return self.github_cache[key]

    def git_reference(self, repository, reference, received, facts, *, commit=False, whole_branch=False):
        if commit and not GIT_COMMIT.fullmatch(f"commit {reference}"):
            return None
        if not commit and not safe_ref(reference):
            return None
        full_refs = (reference,) if commit else (f"refs/heads/{reference}", f"refs/remotes/origin/{reference}")
        head, selected = None, None
        for full_ref in full_refs:
            head, error = self.git(repository, "resolve reference", "rev-parse", "--verify", "--quiet",
                                   "--end-of-options", f"{full_ref}^{{commit}}", absent=(1,))
            if error:
                facts.append(error)
                return None
            if head:
                selected = full_ref
                break
        if not head:
            return evidence("git", str(repository), f"{reference}: object or branch unavailable",
                            reference=reference, state="missing")
        head = head.strip()
        if repository not in self.main_cache:
            self.main_cache[repository] = self.git(repository, "resolve main", "rev-parse", "--verify", "--quiet",
                                                    "refs/heads/main^{commit}", absent=(1,))
        main, error = self.main_cache[repository]
        if error:
            facts.append(error)
        if not main:
            return evidence("git", str(repository), f"{reference}: local main unavailable",
                            reference=reference, reference_ref=selected, head=head, state="missing_main")
        main = main.strip()
        ancestor, error = self.git(repository, "check ancestry", "merge-base", "--is-ancestor", head, main, absent=(1,))
        if error:
            facts.append(error)
            return None
        found = {"reference": reference, "reference_ref": selected, "head": head, "main": main}
        if ancestor is None:
            return self.git_divergence(repository, found, received, facts, commit=commit and not whole_branch)
        return evidence(
            "git", str(repository), f"{reference}: ancestor of main {main[:12]}", state="ancestor", **found)

    def git_divergence(self, repository, found, received, facts, *, commit):
        head, main, reference = (found[key] for key in ("head", "main", "reference"))
        # A named commit should be evaluated as that patch, without attributing all its branch's earlier work to it.
        cherry_args = [main, head]
        if commit:
            parent, error = self.git(repository, "resolve commit parent", "rev-parse", "--verify", "--quiet",
                                     head + "^", absent=(1,))
            if error:
                facts.append(error)
            if parent:
                cherry_args.append(parent.strip())
        cherry, error = self.git(repository, "compare patches", "cherry", *cherry_args)
        if error:
            facts.append(error)
        matches = cherry.splitlines() if cherry else []
        found["patch_equivalent"] = [line[2:] for line in matches if line.startswith("- ")]
        found["patch_unmatched"] = [line[2:] for line in matches if line.startswith("+ ")]
        if matches and len(matches) == len(found["patch_equivalent"]):
            merges, error = self.git(repository, "find merge commits outside main", "rev-list", "--merges",
                                     "--max-count=1", f"{main}..{head}")
            if error:
                facts.append(error)
            if merges == "":
                return evidence("git", str(repository), f"{reference}: patch-equivalent on main {main[:12]}",
                                state="patch_equivalent", **found)
        if commit:
            names, error = self.git(repository, "list commit paths", "diff-tree", "--root", "-m", "--no-commit-id",
                                    "-r", "--name-only", "-z", head)
        else:
            names, error = self.git(repository, "list branch paths", "diff", "--no-ext-diff",
                                    "--name-only", "-z", f"{main}...{head}")
        if error:
            facts.append(error)
        paths = sorted(set(names.strip("\0").split("\0"))) if names else []
        found["paths"] = paths
        if paths:
            # Git's date filter includes equality and stores commit times to the second.
            since = floor(parse_timestamp(received).timestamp()) + 1
            overlap, error = self.git(repository, "find newer changes on the same paths", "log", "-n", "10",
                                      "--format=%H", f"--since-as-filter=@{since}", main, "--", *paths)
            if error:
                facts.append(error)
            if overlap:
                found["overlapping_commits"] = overlap.splitlines()
                return evidence("git", str(repository), f"{reference}: main touched the same paths after delivery",
                                state="overlap", **found)
        return evidence("git", str(repository), f"{reference}: changes outside main", state="unmerged", **found)

    def check_pull(self, key, locations, bound, plan_rows, repositories, received, facts):
        slug, number = key
        url = f"https://github.com/{slug}/pull/{number}"
        data, error = self.fetch_pull(slug, number)
        if error:
            facts.append({**error, "target": url})
            return None
        status = "DRAFT" if data["state"] == "OPEN" and data.get("isDraft") else data["state"]
        pull = evidence("github_pr", data.get("url") or url, f"{slug} #{number}: {status.lower()}",
                        observed_state=status, locations=locations, action_bound=bound, plan_rows=plan_rows,
                        **{key: data.get(key) for key in PR_FIELDS.split(",") if key != "url"})
        facts.append(pull)
        if status == "MERGED" and data.get("baseRefName") == "main":
            return "merged"
        if status == "CLOSED":
            return "closed_pr"
        if status in {"OPEN", "DRAFT"} and data.get("headRefOid"):
            repository = self.github_repository(slug, repositories, facts)
            if repository:
                branch = data.get("headRefName")
                if isinstance(branch, str) and safe_ref(branch):
                    ref_names = [f"refs/heads/{branch}", f"refs/remotes/origin/{branch}"]
                    output, error = self.git(repository, "list pull request branch refs", "for-each-ref",
                                             "--format=%(refname) %(objectname)", *ref_names)
                    if error:
                        facts.append(error)
                    if output is not None:
                        refs = dict(line.split(" ", 1) for line in output.splitlines())
                        pull["local_branch_refs"] = {name: refs[name] for name in ref_names if name in refs}
                # The PR head is immutable for this observation. A local branch can move independently.
                local = self.git_reference(repository, data["headRefOid"], received, facts,
                                           commit=True, whole_branch=True)
                if local:
                    facts.append({**local, "pull_request": pull["source"], "head_branch": data.get("headRefName")})
                    if data.get("baseRefName") == "main":
                        return {"ancestor": "merged", "patch_equivalent": "merged", "overlap": "overlap"}.get(local["state"])
                    if local["state"] in {"ancestor", "patch_equivalent", "overlap"}:
                        return "overlap"
        return None

    def stoic_get(self, operation, *arguments):
        if arguments not in self.stoic_cache:
            output, error = self.probes.run("stoic", operation, arguments,
                                            [sys.executable, "-B", str(self.stoic_tool), *arguments],
                                            env={**os.environ, "STOIC_READ_ONLY": "1"})
            try:
                data = json.loads(output) if output is not None else None
                if output is not None and not isinstance(data, dict):
                    raise ValueError
            except ValueError:
                data, error = None, self.probes.failure("stoic", operation, arguments, "invalid response")
            self.stoic_cache[arguments] = data, error
        return self.stoic_cache[arguments]

    def project_facts(self, record, text, targets, facts):
        title_prefix = record["title"].partition(":")[0].strip().casefold()
        named_projects = {name.strip().strip("`* ") for name in PROJECT_FIELD.findall(text)}
        if title_prefix in PROJECT_ALIASES:
            named_projects.add(PROJECT_ALIASES[title_prefix])
        identifiers = {first or second for first, second in STOIC_LINK.findall(text + "\n" + targets)}
        if self.check_stoic:
            self.resolve_projects(named_projects, identifiers, facts)
        elif named_projects or identifiers:
            facts.append(evidence("project_unverified", "delivery", "Stoic project probe disabled"))
        if self.check_stoic or self.project_states:
            keys = {value.casefold() for value in named_projects | identifiers}
            for declaration in self.project_states:
                if keys.intersection(declaration["keys"]) and declaration["moment"] <= self.now:
                    facts.append(evidence("project_declaration", declaration["source"],
                                          f"{declaration['project']}: {declaration['status']} per operational record",
                                          project=declaration["project"], status=declaration["status"],
                                          effective_at=declaration["effective_at"]))
        return [fact for fact in facts if fact["kind"] in {"stoic_project", "project_declaration"}]

    def resolve_projects(self, names, identifiers, facts):
        for name in sorted(names):
            result, error = self.stoic_get("find project", "search", name, "--types", "project", "--mode", "literal", "--limit", "50")
            if error:
                facts.append(error)
            if result is not None:
                items = result.get("items")
                if not isinstance(items, list) or any(not isinstance(entry, dict) for entry in items):
                    facts.append(self.probes.failure("stoic", "find project", name, "invalid search records"))
                    continue
                matches = [entry["id"] for entry in items
                           if entry.get("type") == "project" and isinstance(entry.get("title"), str)
                           and entry["title"].casefold() == name.casefold() and isinstance(entry.get("id"), str)]
                if len(matches) == 1 and not result.get("has_more"):
                    identifiers.add(matches[0])
                else:
                    facts.append(evidence("project_unverified", "Stoic project search",
                                          f"{name}: expected one exact project match", matches=matches))
        for identifier in sorted(identifiers):
            result, error = self.stoic_get("read project", "get", "project", identifier)
            if error:
                facts.append(error)
            if result is None:
                continue
            detail = result.get("details")
            if not isinstance(detail, dict):
                detail = {}
            name, status = detail.get("name"), detail.get("status")
            if result.get("id") != identifier or not isinstance(name, str) or not isinstance(status, str) or status not in PROJECT_STATES:
                facts.append(self.probes.failure("stoic", "read project", identifier, "invalid project record"))
                continue
            facts.append(evidence("stoic_project", f"stoic://project/{identifier}",
                                  f"{detail.get('name')}: Stoic status {status}", project=detail.get("name"),
                                  project_id=identifier, status=status, updated_at=detail.get("updated_at")))

    def repository_facts(self, record, text, targets, action_text, rows, facts):
        sources = {"document and card text": text, "links": targets}
        pulls = github_references(PULL_URL, sources)
        comparisons = github_references(COMPARE_URL, sources)
        paths = [record["origin"].get("workspace") or "", *LOCAL_PATH.findall(text + "\n" + targets)]
        repositories = {repository for path in paths if path and (repository := self.local_repository(path))}
        for name in set(MAIN_REFERENCE.findall(text)):
            repositories.update(self.named_repositories(name))
        stale, unresolved = {}, False
        for key, locations in sorted(pulls.items()):
            plan_rows = [index for index, row in enumerate(rows, 1) if mentions_pull(row, key, pulls)]
            bound = bool(plan_rows) or any(mentions_pull(line, key, pulls) for line in action_text)
            if (len(pulls) == 1 and "links" in locations
                    and re.match(r"^\s*(?:merge|land)\b", action_text[0], re.I)):
                bound = True
            signal = self.check_pull(key, locations, bound, plan_rows, repositories, record["received_at"], facts)
            if signal in {"merged", "closed_pr"} and bound and record["asks"]:
                stale[key] = signal
            elif signal in {"merged", "closed_pr", "overlap"} and (bound or record["asks"]):
                unresolved = True

        covered = set()
        for (slug, branch), locations in sorted(comparisons.items()):
            repository = self.github_repository(slug, repositories, facts)
            if repository is None:
                facts.append(evidence("reference_unverified", f"https://github.com/{slug}/compare/main...{branch}",
                                      "No matching local checkout is available", locations=locations))
                unresolved = True
                continue
            if not safe_ref(branch):
                continue
            covered.add(branch)
            local = self.git_reference(repository, branch, record["received_at"], facts)
            if local:
                facts.append({**local, "locations": locations})
                unresolved |= local["state"] in REVIEW_GIT_STATES

        # Explicitly scoped refs only. Links can point to multiple repositories, where a bare hash is ambiguous.
        reference_text = re.sub(r"https?://[^\s`)>]+", "", text)
        branches = {quoted or qualified or conventional
                    for quoted, qualified, conventional in GIT_BRANCH.findall(reference_text)}
        branches = {branch for branch in branches - covered - {"main", "HEAD"} if safe_ref(branch)}
        commits = {first or second for first, second in GIT_COMMIT.findall(reference_text)}
        if (branches or commits) and len(repositories) == 1:
            repository = next(iter(repositories))
            for reference, commit in [*((branch, False) for branch in sorted(branches)),
                                      *((commit, True) for commit in sorted(commits))]:
                local = self.git_reference(repository, reference, record["received_at"], facts, commit=commit)
                if local:
                    facts.append(local)
                    unresolved |= local["state"] in REVIEW_GIT_STATES
        elif (branches or commits) and not pulls and not comparisons:
            facts.append(evidence("reference_unverified", "delivery", "Git references lack a unique local checkout",
                                  branches=sorted(branches), commits=sorted(commits),
                                  candidate_repositories=sorted(map(str, repositories))))
            unresolved = True

        stale_rows = [index + 1 for index, row in enumerate(rows)
                      if any(mentions_pull(row, key, pulls) for key in stale)]
        if stale and rows and not stale_rows:
            unresolved = True
        return stale, stale_rows, unresolved

    def verify(self, record):
        identifier = record["id"]
        self.probes.delivery = identifier
        facts = []
        try:
            body = self.store.document(identifier) or ""
        except (StatusError, OSError):
            body = ""
            facts.append(self.probes.failure("status", "read delivery document", identifier, "document unavailable"))
        text, targets, action_text, rows = record_text(record, body)
        expired = False
        if record.get("deadline"):
            due = parse_timestamp(record["deadline"])
            elapsed = due <= self.now
            facts.append(evidence("deadline", "delivery.deadline", f"Deadline {due.isoformat()}", expired=elapsed))
            expired |= elapsed
        ambiguous_window = False
        for source, supplied, start, end in dated_windows(record, body, self.zone):
            applies = source == "document window" or record.get("domain") == "life"
            elapsed = end < self.now.astimezone(self.zone).date()
            facts.append(evidence("dated_window", source, f"{supplied}: through {end} ({self.zone.key})",
                                  start=str(start), end=str(end), elapsed=elapsed, explicit_window=applies,
                                  timezone=self.zone.key))
            expired |= elapsed and applies
            ambiguous_window |= elapsed and not applies

        age_start = parse_timestamp(record.get("asked_since") or record["received_at"])
        age = (self.now - age_start).days
        unacted = age >= self.age_days and not record.get("response")
        if unacted:
            facts.append(evidence("age", "delivery.asked_since or delivery.received_at",
                                  f"No standing response after {age} days", since=age_start.isoformat(),
                                  age_days=age, threshold_days=self.age_days))

        stale, stale_rows, unresolved = self.repository_facts(record, text, targets, action_text, rows, facts)
        projects = self.project_facts(record, text, targets, facts)
        declarations = {fact["project"].casefold(): fact for fact in projects if fact["kind"] == "project_declaration"}
        stopped = any(fact["status"] in STOPPED_PROJECT_STATES for fact in declarations.values()) or any(
            fact["status"] in STOPPED_PROJECT_STATES for fact in projects
            if fact["kind"] == "stoic_project" and (fact["project"] or "").casefold() not in declarations)
        incomplete = any(fact["kind"] in {"probe_failed", "project_unverified", "reference_unverified"} for fact in facts)
        status, action = classify(expired, stopped and record["asks"], stale, stale_rows, len(rows),
                                  unresolved or incomplete or ambiguous_window, unacted)
        return {"id": identifier, "series": record["series"], "title": record["title"], "place": record["place"],
                "latest": record["latest"], "withdrawn": bool(record["withdrawn"]), "agent": record["origin"].get("agent"),
                "workspace": record["origin"].get("workspace"), "received_at": record["received_at"],
                "unopened": not record.get("read_at"), "unread_version": record["unread"], "age_days": age,
                "status": status, "recommended_action": action, "stale_plan_rows": stale_rows,
                "stale_pull_requests": {f"https://github.com/{slug}/pull/{number}": reason
                                        for (slug, number), reason in stale.items()}, "evidence": facts}


REVIEW_GIT_STATES = {"ancestor", "patch_equivalent", "overlap", "missing", "missing_main"}


def mentions_pull(text, key, pulls):
    direct = github_references(PULL_URL, {"text": text})
    if key in direct:
        return True
    number = key[1]
    return number in PULL_NUMBER.findall(text) and sum(other[1] == number for other in pulls) == 1


def classify(expired, stopped, stale, stale_rows, row_count, unresolved, unacted):
    if expired:
        return "stale_expired", "withdraw"
    if stopped:
        return "stale_project_paused", "review" if row_count > 1 else "withdraw"
    if stale and (not row_count or stale_rows or "merged" in stale.values()):
        signal = "merged" if "merged" in stale.values() else "closed_pr"
        # Repository truth invalidates the old ask. Related service work or untouched plan rows may still stand.
        return f"stale_{signal}", "reversion" if (signal == "merged" or row_count) else "review"
    if unacted:
        return "stale_unacted", "review"
    if unresolved:
        return "needs_agent_judgment", "review"
    return "valid", "keep"


def pending_records(store, agent=None, workspace=None):
    result = store.list()
    records = [record for record in result["deliveries"]
               if record["place"] in PENDING_PLACES and not record["withdrawn"]
               and (agent is None or agent == record["origin"].get("agent"))
               and (workspace is None or workspace == record["origin"].get("workspace"))]
    return records, result["unreadable"], len(result["deliveries"])


def read_project_states(path):
    if path is None:
        return []
    entries = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(entries, list):
        raise ValueError("Project state file must contain an array.")
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("project"), str) or not entry["project"].strip():
            raise ValueError("Each project state requires its exact project name.")
        if entry.get("status") not in PROJECT_STATES or not isinstance(entry.get("source"), str) or not entry["source"].strip():
            raise ValueError("Each project state requires a supported status and an evidence citation.")
        entry["moment"] = parse_timestamp(entry.get("effective_at"), "effective_at")
        entry["keys"] = {entry["project"].casefold()}
        if entry.get("id"):
            if not isinstance(entry["id"], str):
                raise ValueError("Project state id must be text.")
            entry["keys"].add(entry["id"].casefold())
    return sorted(entries, key=lambda entry: entry["moment"])


def cell(value):
    return str(value).replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ").replace("\r", " ")


def evidence_label(fact):
    source = fact["source"]
    if source.startswith(("https://github.com/", "stoic://")):
        return f"{fact['detail']} ({source})"
    if fact.get("overlapping_commits"):
        return f"{fact['detail']} ({', '.join(commit[:12] for commit in fact['overlapping_commits'])})"
    if fact["kind"] == "project_declaration":
        return f"{fact['detail']} ({source})"
    return fact["detail"]


def markdown(report):
    summary = ", ".join(f"{name} {count}" for name, count in report["counts"].items())
    lines = ["# Status delivery verification", "", f"Observed {report['observed_at']}. "
             f"{len(report['deliveries'])} deliveries audited. {report['unopened']} never opened. "
             f"{report['unreadable']} unreadable records in the store. {report['failed_probes']} failed probes.",
             "", summary, "", "| Delivery | Agent | Place | Age | Status | Action | Evidence |",
             "| --- | --- | --- | ---: | --- | --- | --- |"]
    for row in report["deliveries"]:
        details = " · ".join(dict.fromkeys(evidence_label(fact) for fact in row["evidence"]))
        values = (f"{row['title']} (`{row['id'][:8]}`)", row["agent"] or "Unassigned", row["place"],
                  row["age_days"], row["status"], row["recommended_action"], details or "No applicable stale signal")
        lines.append("| " + " | ".join(map(cell, values)) + " |")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inbox", type=Path, default=inbox_directory())
    parser.add_argument("--projects-root", type=Path, default=Path("/opt/projects"))
    parser.add_argument("--agent", help="Exact originating agent name")
    parser.add_argument("--workspace", help="Exact originating workspace")
    parser.add_argument("--all-agents", action="store_true", help="Include unassigned deliveries and all agents")
    parser.add_argument("--delivery", action="append", default=[], help="Replay an exact immutable version ID, including past versions")
    parser.add_argument("--check-stoic", action="store_true", help="Read project records through the installed Stoic Lite CLI")
    parser.add_argument("--project-state-file", type=Path, help="Operator-supplied project state observations with source and effective_at")
    parser.add_argument("--timezone", default="America/Chicago", help="Timezone for date-only windows")
    parser.add_argument("--as-of", help="Timezone-aware evaluation time for deadlines and age (external probes remain current)")
    parser.add_argument("--unacted-days", default=14, type=int, help="Flag for review after this many days without a standing response")
    parser.add_argument("--format", choices=("json", "markdown"), default="markdown")
    parser.add_argument("--failure-log", type=Path, default=Path.home() / ".local/state/agent-status/pending-truth-failures.jsonl")
    args = parser.parse_args(argv)
    if (args.all_agents and args.agent) or (args.delivery and (args.all_agents or args.agent or args.workspace)):
        parser.error("Use agent/workspace filters for pending inventory or exact version IDs for replay.")
    if args.unacted_days < 1:
        parser.error("--unacted-days must be positive.")
    observed = datetime.now(timezone.utc)
    probes = Probes(args.failure_log.expanduser())
    try:
        zone = ZoneInfo(args.timezone)
        now = parse_timestamp(args.as_of, "as_of") if args.as_of else observed
        project_states = read_project_states(args.project_state_file)
        store = Deliveries(args.inbox.expanduser())
        if not store.root.is_dir():
            raise ValueError("Status inbox directory is unavailable.")
        if args.delivery:
            records = [store.version(identifier) for identifier in dict.fromkeys(args.delivery)]
            if any(identifier != record["id"] for identifier, record in zip(dict.fromkeys(args.delivery), records)):
                raise ValueError("--delivery requires the exact version ID, not a series ID.")
            unreadable, store_series = 0, None
        else:
            records, unreadable, store_series = pending_records(store, args.agent, args.workspace)
            if unreadable:
                probes.failure("status", "enumerate deliveries", str(store.root), f"{unreadable} unreadable records")
        verifier = Verifier(store, probes, args.projects_root.expanduser(), now, zone, args.unacted_days,
                            args.check_stoic, project_states)
        deliveries = [verifier.verify(record) for record in records]
    except (OSError, ValueError, ZoneInfoNotFoundError) as error:
        parser.error(str(error))
    report = {"observed_at": observed.isoformat(), "as_of": now.isoformat(), "mode": "replay" if args.delivery else "pending",
              "filters": {"agent": args.agent, "workspace": args.workspace}, "stoic_enabled": args.check_stoic,
              "store_series": store_series, "unreadable": unreadable, "failed_probes": probes.failures,
              "unopened": sum(row["unopened"] for row in deliveries),
              "counts": dict(sorted(Counter(row["status"] for row in deliveries).items())), "deliveries": deliveries}
    print(json.dumps(report, indent=2, ensure_ascii=True) if args.format == "json" else markdown(report))
    return 2 if unreadable or probes.failures else 0


if __name__ == "__main__":
    sys.exit(main())
