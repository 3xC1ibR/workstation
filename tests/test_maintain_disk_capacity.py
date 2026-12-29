"""Disk-capacity job: the daily record and its projection, retention rules, Docker, and session log archival."""
import gzip
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import plistlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import maintain_disk_capacity as job

DAY, GIB = 86400, 1024 ** 3
WATCHDOG = Path("/opt/projects/.agent-os/agents/rook/ops_watchdog_check.py")
SESSION, OTHER_SESSION, OPEN_SESSION = ("11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222",
                                        "33333333-3333-4333-8333-333333333333")
THIRD_SESSION = "33333333-3333-4333-8333-333333333334"
FAKE_AWS = '''#!{interpreter}
"""A local stand-in for the AWS CLI: objects are files below FAKE_S3, and every object has version v1."""
import json, os, shutil, sys
from pathlib import Path
store, arguments = Path(os.environ["FAKE_S3"]), sys.argv[1:]
with open(store / "calls.log", "a") as log:
    log.write(json.dumps(arguments) + "\\n")
def option(name):
    return arguments[arguments.index(name) + 1]
if (store / "signed-out").exists():
    sys.stderr.write("Your session has expired. Please reauthenticate using 'aws login'.\\n")
    sys.exit(255)
if arguments[:2] == ["sts", "get-caller-identity"]:
    print(json.dumps({{"Account": (store / "account").read_text().strip()}}))
elif arguments[:2] == ["s3", "cp"]:
    target = store / "objects" / arguments[3].split("/", 3)[3]
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(arguments[2], target)
    if "--metadata" in arguments:
        Path(str(target) + ".metadata").write_text(option("--metadata"))
elif arguments[:2] == ["s3api", "head-object"]:
    target = store / "objects" / option("--key")
    metadata = Path(str(target) + ".metadata")
    print(json.dumps({{"ContentLength": target.stat().st_size, "VersionId": "v1",
                      "Metadata": dict([metadata.read_text().split("=", 1)]) if metadata.exists() else {{}}}}))
elif arguments[:2] == ["s3api", "get-object"]:
    destination = next(value for value in arguments[2:] if value.startswith("/"))
    shutil.copyfile(store / "objects" / option("--key"), destination)
    if (store / "corrupt-downloads").exists():
        with open(destination, "r+b") as handle:
            handle.seek(10)
            handle.write(b"corrupted")
else:
    sys.exit(2)
'''


def write(path, size=8192, modified=None, content=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content if content is not None else b"x" * size)
    if modified is not None:
        os.utime(path, (modified, modified))
    return path


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Commands:
    """Stands in for subprocess.run: named programs are answered by handlers, everything else really runs."""
    def __init__(self, **handlers):
        self.handlers, self.calls = handlers, []

    def __call__(self, arguments, **options):
        arguments = [str(value) for value in arguments]
        self.calls.append(arguments)
        handler = self.handlers.get(os.path.basename(arguments[0]))
        if handler is None:
            return subprocess.run(arguments, **options)
        if isinstance(handler, Exception):
            raise handler
        result = handler(arguments, options) if callable(handler) else handler
        return result if isinstance(result, subprocess.CompletedProcess) else subprocess.CompletedProcess(arguments, *result)

    def named(self, program):
        return [call for call in self.calls if os.path.basename(call[0]) == program]


def diskutil(total=460 * GIB, free=100 * GIB):
    return 0, plistlib.dumps({"APFSContainerSize": total, "APFSContainerFree": free}), b""


class JobTestCase(unittest.TestCase):
    """A temporary machine. `now` is 100 days ahead, so every file just created is old unless made recent."""
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.home = self.root / "home"
        self.config = job.Configuration(
            home=self.home, state=self.home / ".local/state/disk-capacity", projects=self.root / "projects",
            shared_temporary=self.root / "shared-temporary", user_temporary=self.root / "user/T",
            homebrew_logs=self.root / "homebrew-logs", archive_state=self.home / ".local/state/walle-archives")
        for path in (self.home, self.config.projects, self.config.shared_temporary, self.config.user_temporary,
                     self.config.homebrew_logs):
            path.mkdir(parents=True)
        self.now = float(int(time.time())) + 100 * DAY          # records keep whole seconds
        self.recent = self.now - 3600
        self.receipts = job.Receipts(self.config.state / "receipts", self.now)

    def receipt_lines(self):
        return [json.loads(line) for path in sorted((self.config.state / "receipts").glob("*.jsonl"))
                for line in path.read_text().splitlines()]

    def rule(self, name="shared_temporary"):
        return next(rule for rule in job.age_rules(self.config) if rule.name == name)

    def apply_rule(self, rule=None, *, apply=True, open_paths=frozenset(), **options):
        return job.apply_age_rule(rule or self.rule(), self.config, apply=apply, now=self.now, open_paths=open_paths,
                                  receipts=self.receipts, **options)


class ProjectionTests(JobTestCase):
    def history(self, *used_by_days_ago, total=460 * GIB, consumers=None):
        return [{"measured_epoch": self.now - days * DAY, "measured_at": job.iso(self.now - days * DAY),
                 "container": {"total_bytes": total, "free_bytes": total - used}, "consumers": consumers or []}
                for days, used in used_by_days_ago]

    def test_steady_growth_projects_the_days_until_full_and_until_the_build_floor(self):
        history = self.history((3, 354 * GIB), (2, 356 * GIB), (1, 358 * GIB))
        projection = job.project_growth(history, self.now, 460 * GIB, 100 * GIB)
        self.assertEqual(projection["daily_growth_bytes"], 2 * GIB)
        self.assertEqual(projection["days_until_full"], 50.0)
        self.assertEqual(projection["days_until_build_floor"], 35.0)
        self.assertEqual((projection["observations"], projection["span_days"]), (4, 3.0))
        self.assertEqual((projection["intervals_counted"], projection["intervals_excluded"]), (3, 0))
        self.assertEqual(projection["net_daily_change_bytes"], 2 * GIB)

    def test_one_cleanup_does_not_hide_steady_growth(self):
        # 2 GiB a day throughout, with 60 GiB reclaimed once between the third and fourth observations.
        history = self.history((6, 400 * GIB), (5, 402 * GIB), (4, 404 * GIB), (3, 346 * GIB), (2, 348 * GIB),
                               (1, 350 * GIB))
        projection = job.project_growth(history, self.now, 460 * GIB, 108 * GIB)
        self.assertEqual(projection["daily_growth_bytes"], 2 * GIB)
        self.assertEqual(projection["days_until_full"], 54.0)
        self.assertEqual((projection["intervals_counted"], projection["intervals_excluded"]), (5, 1))
        self.assertLess(projection["net_daily_change_bytes"], 0)             # the plain trend would have hidden it

    def test_occasional_large_days_count_toward_the_rate(self):
        history = self.history((4, 300 * GIB), (3, 301 * GIB), (2, 302 * GIB), (1, 314 * GIB))
        projection = job.project_growth(history, self.now, 460 * GIB, 145 * GIB)
        self.assertEqual(projection["daily_growth_bytes"], round(3.75 * GIB))
        self.assertEqual(projection["days_until_full"], round(145 / 3.75, 1))

    def test_a_second_run_on_the_same_day_does_not_distort_the_rate(self):
        history = self.history((2, 300 * GIB), (1, 302 * GIB), (0.01, 304 * GIB - 20 * 1024 ** 2))
        projection = job.project_growth(history, self.now, 460 * GIB, 156 * GIB)
        self.assertEqual(projection["daily_growth_bytes"], 2 * GIB)

    def test_shrinking_or_flat_use_projects_no_date(self):
        for used in (370 * GIB, 360 * GIB):
            projection = job.project_growth(self.history((2, used), (1, used)), self.now, 460 * GIB, 100 * GIB)
            self.assertIsNone(projection["days_until_full"])
            self.assertIsNone(projection["days_until_build_floor"])
            self.assertEqual(projection["daily_growth_bytes"], 0)

    def test_below_the_build_floor_the_floor_is_already_reached(self):
        projection = job.project_growth(self.history((1, 438 * GIB)), self.now, 460 * GIB, 20 * GIB)
        self.assertEqual((projection["days_until_build_floor"], projection["days_until_full"]), (0.0, 10.0))

    def test_no_projection_without_twenty_hours_of_history(self):
        for history in ([], self.history((0.5, 300 * GIB))):
            projection = job.project_growth(history, self.now, 460 * GIB, 100 * GIB)
            self.assertIsNone(projection["daily_growth_bytes"])
            self.assertIsNone(projection["days_until_full"])

    def test_malformed_history_records_are_ignored(self):
        history = self.history((2, 356 * GIB), (1, 358 * GIB))
        history.insert(0, {"measured_epoch": self.now - 3 * DAY, "container": {"total_bytes": "460", "free_bytes": None}})
        history.insert(0, {"measured_epoch": self.now - 4 * DAY})
        self.assertEqual(job.project_growth(history, self.now, 460 * GIB, 100 * GIB)["daily_growth_bytes"], 2 * GIB)

    def consumer(self, path, private, partial=False):
        return {"path": path, "private_bytes": private, "allocated_bytes": private * 2, "partial": partial}

    def test_top_growers_are_rates_against_the_newest_record_at_least_twenty_hours_old(self):
        too_new = self.history((0.5, 0), consumers=[self.consumer("/a", 999)])
        baseline = self.history((2, 0), consumers=[self.consumer("/a", 100), self.consumer("/b", 500),
                                                   self.consumer("/shrinking", 900), self.consumer("/truncated", 1, True)])
        older = self.history((5, 0), consumers=[self.consumer("/a", 1)])
        current = [self.consumer("/a", 300), self.consumer("/b", 1500), self.consumer("/shrinking", 100),
                   self.consumer("/truncated", 10 ** 9), self.consumer("/now-truncated", 10 ** 9, True),
                   self.consumer("/new", 50)]
        growers, since = job.find_top_growers(older + baseline + too_new, self.now, current)
        self.assertEqual([(item["path"], item["bytes_per_day"], item["new"]) for item in growers],
                         [("/b", 500, False), ("/a", 100, False), ("/new", 25, True)])
        self.assertEqual(since, baseline[0]["measured_at"])
        self.assertEqual(growers[0]["private_bytes"], 1500)

    def test_top_growers_are_empty_without_a_comparable_record(self):
        self.assertEqual(job.find_top_growers([], self.now, [self.consumer("/a", 5)]), ([], None))
        stale = self.history((9, 0), consumers=[self.consumer("/a", 1)])
        self.assertEqual(job.find_top_growers(stale, self.now, [self.consumer("/a", 5)]), ([], None))

    def test_top_growers_are_limited_to_ten(self):
        baseline = self.history((1, 0), consumers=[self.consumer(f"/c{n}", 0) for n in range(15)])
        growers, _ = job.find_top_growers(baseline, self.now, [self.consumer(f"/c{n}", n + 1) for n in range(15)])
        self.assertEqual(len(growers), 10)
        self.assertEqual(growers[0]["path"], "/c14")


class PrivacyTests(JobTestCase):
    def test_protected_locations_under_the_home_directory(self):
        protected = ["Desktop", "Documents/work", "Downloads", "Pictures/Photos Library.photoslibrary", ".Trash",
                     "Library/Group Containers", "Library/Group Containers/group.com.docker/settings.json",
                     "Library/Containers/com.docker.docker", "Library/Mail", "Library/Messages", "Library/Mobile Documents",
                     "Library/Caches/com.apple.Safari", "Library/Application Support/MobileSync/Backup",
                     "Library/Application Support/com.apple.TCC", "Library/Application Support/AddressBook"]
        measured = ["", "Library", "Library/Caches", "Library/Caches/pip", "Library/Caches/ms-playwright/chromium-1",
                    "Library/Application Support/Google/Chrome", "Library/Developer/Xcode", ".local/state/ramble",
                    ".claude/projects", "Applications"]
        for name in protected:
            self.assertTrue(job.privacy_protected(self.home / name, self.home), name)
        for name in measured:
            self.assertFalse(job.privacy_protected(self.home / name, self.home), name)
        self.assertFalse(job.privacy_protected("/opt/homebrew/Library/Group Containers", self.home))

    def test_measurement_and_docker_never_open_group_containers_or_other_protected_directories(self):
        write(self.home / "Library/Group Containers/group.com.docker/settings-store.json")
        write(self.home / "Library/Containers/com.docker.docker/Data/vms/0/data/Docker.raw", 4096)
        write(self.home / "Library/Caches/com.apple.Safari/cache.db")
        write(self.home / "Documents/private.txt")
        write(self.home / "Library/Caches/pip/wheel.whl")
        write(self.home / ".local/state/ramble/audio.flac")
        write(self.config.projects / "apps/cockpit/server.py")
        touched = []
        originals = {name: getattr(os, name) for name in ("scandir", "stat", "lstat", "listdir", "open")}

        def recording(name):
            def call(path, *arguments, **options):
                if isinstance(path, (str, bytes, os.PathLike)):
                    touched.append(os.fsdecode(path))
                return originals[name](path, *arguments, **options)
            return call
        commands = Commands(docker=(1, "", "Cannot connect to the Docker daemon"), lsof=(0, "n/dev/null\n", ""),
                            diskutil=diskutil())
        with patch.multiple(os, **{name: recording(name) for name in originals}):
            consumers = job.measure_consumers(self.config)
            docker = job.maintain_docker(self.config, {}, apply=True, now=self.now, run=commands)
        forbidden = ("Group Containers", "com.apple.Safari", "Documents")
        self.assertEqual([path for path in touched if any(name in path for name in forbidden)], [])
        self.assertEqual([call for call in commands.calls if any("Group Containers" in value for value in call)], [])
        paths = {item["path"] for item in consumers}
        self.assertIn(str(self.home / "Library/Caches/pip"), paths)
        self.assertIn(str(self.home / ".local/state/ramble"), paths)
        self.assertIn(str(self.config.projects / "apps/cockpit"), paths)
        self.assertFalse([path for path in paths if any(name in path for name in forbidden + ("Containers",))])
        self.assertEqual(docker["disk_file_bytes"], 4096)

    def test_consumers_are_discovered_and_never_nested(self):
        for name in (".claude/a", ".cache/uv/a", ".local/state/cockpit/a", ".local/share/muse/a", ".local/bin/tool",
                     "Library/Application Support/Cursor/a", "Library/Developer/a", "Library/Logs/a"):
            write(self.home / name)
        write(self.config.projects / "rig/a")
        write(self.config.projects / "apps/ramble/a")
        os.symlink(self.config.projects / "rig", self.home / "link-to-rig")
        paths = job.consumer_paths(self.config)
        expected = [self.home / ".claude", self.home / ".local/bin", self.home / ".local/state/cockpit",
                    self.home / ".local/share/muse", self.home / ".cache/uv", self.home / "Library/Developer",
                    self.home / "Library/Logs", self.home / "Library/Application Support/Cursor",
                    self.config.projects / "rig", self.config.projects / "apps/ramble", self.config.shared_temporary,
                    self.config.user_temporary.parent]
        self.assertEqual(sorted(paths), sorted(str(path) for path in expected))
        for path in paths:
            self.assertFalse([other for other in paths if other != path and job.is_within(other, path)], path)

    def test_measurement_deadline_marks_unmeasured_consumers_partial(self):
        write(self.home / ".claude/a")
        write(self.home / ".codex/a")
        ticks = iter(range(0, 10000, 50))
        consumers = job.measure_consumers(self.config, seconds=60, clock=lambda: next(ticks))
        self.assertTrue(consumers)
        self.assertTrue(all(item["partial"] for item in consumers[1:]))


class AgeRuleTests(JobTestCase):
    def test_removes_only_old_owned_entries_and_writes_a_receipt_for_each(self):
        root = self.config.shared_temporary
        old_file, old_tree = write(root / "old.json"), write(root / "old-run/deep/output.bin", 20000).parents[1]
        recent_file = write(root / "recent.json", modified=self.recent)
        active_tree = write(root / "active-run/deep/output.bin", modified=self.recent).parents[1]
        write(active_tree / "old-sibling.bin")
        summary = self.apply_rule()
        self.assertFalse(old_file.exists() or old_tree.exists())
        self.assertTrue(recent_file.exists() and (active_tree / "old-sibling.bin").exists())
        self.assertEqual((summary["examined"], summary["removed"], summary["retained"]), (4, 2, 2))
        self.assertGreater(summary["removed_private_bytes"], 0)
        self.assertEqual(sorted(summary["removed_paths"]), sorted([str(old_file), str(old_tree)]))
        receipts = self.receipt_lines()
        self.assertEqual(sorted(line["path"] for line in receipts), sorted([str(old_file), str(old_tree)]))
        self.assertTrue(all(line["rule"] == "shared_temporary" and line["private_bytes"] > 0 for line in receipts))

    def test_each_rule_uses_its_own_age_limit(self):
        limits = {rule.name: rule.maximum_age_days for rule in job.age_rules(self.config)}
        self.assertEqual(limits, {"shared_temporary": 3, "user_temporary": 2, "projects_temporary": 14,
                                  "agent_coord_build": 30, "canvas_browser_verification": 7,
                                  "superseded_tool_binaries": 2, "superseded_claude_code": 7,
                                  "browser_installer_cache": 2})
        roots = {rule.name: rule.root for rule in job.age_rules(self.config)}
        self.assertEqual(roots["projects_temporary"], self.config.projects / "tmp")
        self.assertEqual(roots["agent_coord_build"], self.config.projects / "agent-coord/build")
        self.assertEqual(roots["canvas_browser_verification"], self.home / ".canvas-browser/verification")
        root = self.config.projects / "tmp"
        kept = write(root / "thirteen-days.bin", modified=self.now - 13 * DAY)
        gone = write(root / "fifteen-days.bin", modified=self.now - 15 * DAY)
        # The status-change time of a file cannot be set, so the rule is evaluated 100 days from now.
        self.apply_rule(self.rule("projects_temporary"))
        self.assertTrue(kept.exists())
        self.assertFalse(gone.exists())

    def test_preview_removes_nothing_and_reports_the_same_candidates(self):
        old = write(self.config.shared_temporary / "old.json")
        preview = self.apply_rule(apply=False)
        self.assertTrue(old.exists())
        self.assertEqual(self.receipt_lines(), [])
        applied = self.apply_rule()
        self.assertEqual(preview["removed_paths"], applied["removed_paths"])
        self.assertEqual(preview["removed_private_bytes"], applied["removed_private_bytes"])

    def test_sockets_locks_and_named_live_owners_are_never_removed(self):
        root = self.config.shared_temporary
        names = ["com.apple.launchd.AbCdEf", "tailscaled.sock", "io.tailscale.ipn.macsys", "tmux-501", "zellij-501",
                 "agent-coord-runtime", "claude-501", "ssh-XXXXabcd", "app.lock", "CrashReportCopyLock-device",
                 "server.pid", "TemporaryItems"]
        for name in names:
            write(root / name / "data.bin")
        os.mkfifo(root / "named-pipe")
        write(root / "run-with-pipe/data.bin")
        os.mkfifo(root / "run-with-pipe/control")
        summary = self.apply_rule()
        self.assertEqual(summary["removed"], 0)
        self.assertEqual(summary["skipped"], {"protected_name": len(names), "socket_or_device": 2})
        self.assertEqual(len(list(root.iterdir())), len(names) + 2)

    def test_entries_holding_an_open_file_are_kept(self):
        root = self.config.shared_temporary
        held, idle = write(root / "build-1/output.log").parent, write(root / "build-2/output.log").parent
        held_file = write(root / "held.txt")
        open_paths = {str(held / "output.log"), str(held_file), "/dev/null", str(root)}
        summary = self.apply_rule(open_paths=open_paths)
        self.assertTrue(held.exists() and held_file.exists())
        self.assertFalse(idle.exists())
        self.assertEqual(summary["skipped"], {"in_use": 2})

    def test_open_paths_are_matched_through_the_real_location_of_the_directory(self):
        os.symlink(self.config.shared_temporary, self.root / "tmp")           # as /tmp is for /private/tmp
        held = write(self.config.shared_temporary / "held/a.bin").parent
        self.assertEqual(job.names_in_use(self.root / "tmp", {str(held / "a.bin")}), {"held"})

    def test_nothing_is_removed_when_open_files_cannot_be_listed(self):
        old = write(self.config.shared_temporary / "old.json")
        summary = self.apply_rule(open_paths=None)
        self.assertTrue(old.exists())
        self.assertEqual((summary["status"], summary["removed"]), ("skipped_open_file_listing_unavailable", 0))
        for result in ((1, "", "lsof: no such user"), subprocess.TimeoutExpired("lsof", 180), FileNotFoundError()):
            self.assertIsNone(job.read_open_paths(501, Commands(lsof=result)))
        listed = job.read_open_paths(501, Commands(lsof=(1, "p12\nfcwd\nn/private/tmp/a b/c\nn->0xabc\nn/dev/null\n", "")))
        self.assertEqual(listed, {"/private/tmp/a b/c", "/dev/null"})

    def test_entries_of_another_user_are_kept(self):
        old = write(self.config.shared_temporary / "old.json")
        summary = self.apply_rule(uid=os.getuid() + 1)
        self.assertTrue(old.exists())
        self.assertEqual(summary["skipped"], {"owned_by_another_user": 1})

    def test_entries_that_occupy_no_space_are_kept(self):
        root = self.config.shared_temporary
        (root / "empty-directory/nested").mkdir(parents=True)
        (root / "empty-file").touch()
        summary = self.apply_rule()
        self.assertEqual((summary["removed"], summary["skipped"]), (0, {"occupies_no_space": 2}))
        self.assertTrue((root / "empty-directory/nested").is_dir())

    def test_a_link_is_removed_without_touching_what_it_names(self):
        target = write(self.root / "elsewhere/precious.bin").parent
        write(self.config.shared_temporary / "padding.bin", modified=self.recent)
        link = self.config.shared_temporary / "link"
        os.symlink(target, link)
        os.utime(link, (self.now - 9 * DAY,) * 2, follow_symlinks=False)
        self.apply_rule()
        self.assertTrue((target / "precious.bin").exists())

    def test_read_only_tree_is_removed(self):
        tree = write(self.config.shared_temporary / "module-cache/package/file.go").parents[1]
        os.chmod(tree / "package", 0o555)
        self.addCleanup(lambda: (tree / "package").exists() and os.chmod(tree / "package", 0o755))
        summary = self.apply_rule()
        self.assertFalse(tree.exists())
        self.assertEqual((summary["removed"], summary["errors"]), (1, []))

    def test_absent_or_linked_root_is_left_alone(self):
        rule = job.AgeRule("absent", self.root / "absent", 1)
        self.assertEqual(self.apply_rule(rule)["status"], "root_absent")
        target = write(self.root / "elsewhere/old.bin").parent
        os.symlink(target, self.root / "linked-root")
        self.assertEqual(self.apply_rule(job.AgeRule("linked", self.root / "linked-root", 1))["status"], "root_absent")
        self.assertTrue((target / "old.bin").exists())


class SupersededVersionTests(JobTestCase):
    """Leftovers of self-updating tools: only the named files, never the installed version."""
    def test_only_leftovers_of_the_updaters_are_removed_from_the_binary_directory(self):
        root = self.home / ".local/bin"
        kept = [write(root / name) for name in ("agy", "bd", "muse", "muse-bin-1.5.5-R11585.1", ".muse-release-info.json",
                                                ".muse-launcher.previous", ".muse-update-notice")]
        gone = [write(root / name) for name in ("agy.1798086978286719000.old", ".muse-launcher.a5ahl1",
                                                ".muse-launcher.a5ahl1.headers", ".muse-update.OJeTMV/muse-bin")]
        running = write(root / "agy.1797923577257414000.old")
        self.apply_rule(self.rule("superseded_tool_binaries"), open_paths={str(running)})
        self.assertTrue(all(path.exists() for path in (*kept, running)))
        self.assertFalse(any(path.exists() for path in gone))

    def versions(self):
        root = self.home / ".local/share/claude/versions"
        old, bundled = write(root / "2.1.334"), write(root / "bundles/2.1.358@abc/claude")
        (root / "2.1.358").symlink_to("bundles/2.1.358@abc/claude")
        (self.home / ".local/bin").mkdir(parents=True)
        return root, old, bundled

    def test_the_installed_claude_code_version_is_kept_however_old(self):
        root, old, bundled = self.versions()
        installed = write(root / "2.1.345")
        (self.home / ".local/bin/claude").symlink_to(installed)
        self.apply_rule(self.rule("superseded_claude_code"))
        self.assertTrue(installed.exists() and bundled.exists())
        self.assertFalse(old.exists())

    def test_a_version_reached_through_a_second_link_is_kept(self):
        root, old, bundled = self.versions()
        (self.home / ".local/bin/claude").symlink_to(root / "2.1.358")
        summary = self.apply_rule(self.rule("superseded_claude_code"))
        self.assertTrue((root / "2.1.358").exists() and bundled.exists())
        self.assertFalse(old.exists())
        self.assertEqual(summary["skipped"], {"installed_version": 1})

    def test_nothing_is_removed_when_the_installed_version_is_unknown(self):
        root, old, _ = self.versions()
        summary = self.apply_rule(self.rule("superseded_claude_code"))                      # no link at all
        self.assertEqual(summary["status"], "skipped_installed_version_unknown")
        (self.home / ".local/bin/claude").symlink_to(root / "9.9.9")                         # a dangling link
        summary = self.apply_rule(self.rule("superseded_claude_code"))
        self.assertEqual(summary["status"], "skipped_installed_version_unknown")
        self.assertTrue(old.exists())

    def test_browser_signing_clones_are_removed_unless_a_browser_runs_from_them(self):
        root = self.config.user_temporary.parent / "X/com.google.Chrome.code_sign_clone"
        abandoned = write(root / "code_sign_clone.5TY1li/Google Chrome.app.bundle/Contents/MacOS/Google Chrome")
        running = write(root / "code_sign_clone.tttnJ5/Google Chrome.app.bundle/Contents/MacOS/Google Chrome")
        self.apply_rule(self.rule("browser_signing_clones"), open_paths={str(running)})
        self.assertTrue(running.exists())
        self.assertFalse(abandoned.exists())

    def test_signing_clone_age_ignores_status_changes_shared_with_the_installed_browser(self):
        root = self.config.user_temporary.parent / "X/com.google.Chrome.code_sign_clone"
        clone = write(root / "code_sign_clone.5TY1li/Google Chrome.app.bundle/Contents/MacOS/Google Chrome",
                      modified=self.now)
        created = clone.parents[3].stat().st_birthtime
        self.now = created + DAY / 2
        self.apply_rule(self.rule("browser_signing_clones"))
        self.assertTrue(clone.exists())
        self.now = created + 2 * DAY
        os.utime(clone, (self.now, self.now))
        self.apply_rule(self.rule("browser_signing_clones"))
        self.assertFalse(clone.exists())

    def test_installer_cache_keeps_its_index(self):
        root = self.home / "Library/Application Support/Google/GoogleUpdater/crx_cache"
        index, package = write(root / "metadata.json"), write(root / ("8838b2a5" * 8))
        self.apply_rule(self.rule("browser_installer_cache"))
        self.assertTrue(index.exists())
        self.assertFalse(package.exists())


class PackageCacheTests(JobTestCase):
    def prune(self, state, *, apply=True, **handlers):
        self.commands = Commands(**handlers)
        return job.prune_package_cache(self.config, state, apply=apply, now=self.now, run=self.commands)

    def test_prunes_weekly_and_never_in_a_preview(self):
        state = {}
        self.assertEqual(self.prune(state, apply=False, uv=(0, "", ""))["prune"], "dry_run")
        self.assertEqual(self.commands.calls, [])
        self.assertEqual(self.prune(state, uv=(0, "", "Removed 3 files"))["prune"], "completed")
        self.assertEqual(self.commands.calls, [["uv", "cache", "prune"]])
        self.assertEqual(self.prune(state, uv=(0, "", ""))["prune"], "not_due")
        self.now += 7 * DAY
        self.assertEqual(self.prune(state, uv=(0, "", ""))["prune"], "completed")

    def test_a_busy_absent_or_failing_client_is_retried_the_next_day(self):
        for handler, outcome in ((subprocess.TimeoutExpired("uv", 300), "cache_in_use"), (FileNotFoundError(), "client_absent"),
                                 ((2, "", "broken"), "failed")):
            state = {}
            self.assertEqual(self.prune(state, uv=handler)["prune"], outcome)
            self.assertEqual(state, {})


class UnmeasuredGrowthTests(JobTestCase):
    """The Data volume can grow in files macOS protects; the record must say so."""
    def test_growth_outside_every_measured_directory_is_a_top_grower(self):
        history = [{"measured_epoch": self.now - DAY, "measured_at": job.iso(self.now - DAY), "consumers": [],
                    "unmeasured_data_bytes": 100 * GIB}]
        growers, _ = job.find_top_growers(history, self.now, [], 109 * GIB)
        self.assertEqual([(item["path"], item["bytes_per_day"]) for item in growers], [(job.UNMEASURED_DATA, 9 * GIB)])
        self.assertEqual(job.find_top_growers(history, self.now, [], 99 * GIB)[0], [])
        del history[0]["unmeasured_data_bytes"]                                             # a record of an older version
        self.assertEqual(job.find_top_growers(history, self.now, [], 109 * GIB)[0], [])

    def test_a_tree_measured_for_the_first_time_is_not_growth(self):
        history = [{"measured_epoch": self.now - DAY, "measured_at": job.iso(self.now - DAY), "consumers": []}]
        consumers = [{"path": path, "allocated_bytes": GIB, "private_bytes": GIB, "partial": False}
                     for path in ("/Library", "/home/new-application")]
        growers, _ = job.find_top_growers(history, self.now, consumers, None, ("/Library",))
        self.assertEqual([item["path"] for item in growers], ["/home/new-application"])

    def test_the_record_subtracts_measured_files_from_the_data_volume(self):
        write(self.home / "work/a.bin", 1024 * 1024)
        listing = plistlib.dumps({"Containers": [{"Volumes": [{"Roles": ["Data"], "Name": "Data", "CapacityInUse": 300 * GIB},
                                                              {"Roles": ["VM"], "Name": "VM", "CapacityInUse": 10 * GIB}]}]})
        information = plistlib.dumps({"APFSContainerSize": 460 * GIB, "APFSContainerFree": 100 * GIB,
                                      "APFSContainerReference": "disk3"})
        commands = Commands(lsof=(0, "n/dev/null\n", ""), docker=(1, "", ""), aws=(255, "", ""), uv=(0, "", ""),
                            diskutil=lambda arguments, options: (0, listing if "apfs" in arguments else information, b""))
        record = job.maintain(self.config, apply=True, now=self.now, run=commands)
        self.assertEqual(record["volumes"], {"Data": 300 * GIB, "VM": 10 * GIB})
        self.assertEqual(record["unmeasured_data_bytes"],
                         300 * GIB - record["measured_private_bytes"] - record["shared_bytes"])
        write(self.config.docker_disk_file)                         # a preview still lists Docker's disk file
        preview = job.maintain(self.config, apply=False, now=self.now, run=commands)
        self.assertEqual(len(preview["consumers"]), 1)
        self.assertIsNone(preview["unmeasured_data_bytes"])


class SafetyExclusionTests(JobTestCase):
    def test_protected_trees_are_refused_whatever_the_rule(self):
        playwright = write(self.home / "Library/Caches/ms-playwright/chromium-1140/chrome").parents[1]
        live = write(self.config.projects / "holdco/campaign/store_rescue/data/pages/p.json").parents[1]
        group = write(self.home / "Library/Group Containers/group.com.docker/settings.json").parents[1]
        ordinary = write(self.home / "Library/Caches/pip/wheel.whl").parent
        cases = [(playwright.parent, "ms-playwright"), (live.parent, "data"),                 # the tree itself
                 (live.parents[1], "store_rescue"), (self.config.projects, "holdco"),          # inside it; the tree
                 (self.home / "Library", "Group Containers"), (self.root, "projects")]         # an ancestor of it
        for root, name in cases:
            with self.subTest(root=root):
                self.assertFalse(job.removal_permitted(root / name, root, self.config))
                summary = self.apply_rule(job.AgeRule("unsafe", root, 1))
                self.assertIn("protected_path", summary["skipped"])
        self.assertTrue(job.removal_permitted(ordinary, ordinary.parent, self.config))
        self.assertTrue(all(path.exists() for path in (playwright / "chromium-1140/chrome", live / "pages/p.json", group)))
        self.assertIn(Path("/System/Volumes/Data/macOS Install Data"), self.config.never_removed)
        self.assertFalse(job.removal_permitted("/System/Volumes/Data/macOS Install Data/Locked Files",
                                               "/System/Volumes/Data/macOS Install Data", self.config))

    def test_a_removal_must_sit_directly_inside_its_rule_directory(self):
        nested = write(self.config.shared_temporary / "a/b/c.bin")
        self.assertFalse(job.removal_permitted(nested, self.config.shared_temporary, self.config))
        self.assertFalse(job.removal_permitted(self.root / "elsewhere", self.config.shared_temporary, self.config))
        self.assertTrue(job.removal_permitted(self.config.shared_temporary / "a", self.config.shared_temporary, self.config))

    def test_no_rule_directory_holds_a_protected_tree(self):
        for rule in job.age_rules(job.Configuration.default()):
            for protected in job.Configuration.default().never_removed:
                self.assertFalse(job.is_within(protected, rule.root) or job.is_within(rule.root, protected), rule.name)


class BuildDirectoryTests(JobTestCase):
    def repository(self):
        repository = self.config.projects / "agent-coord"
        tracked = write(repository / "build/tracked/kept.txt")
        write(repository / "build/tracked.json")
        environment = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
        for arguments in (["init", "-q"], ["add", "-f", "build/tracked", "build/tracked.json"],
                          ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "tracked"]):
            subprocess.run(["git", "-C", str(repository), *arguments], check=True, capture_output=True, env=environment)
        return repository, tracked

    def test_removes_stale_artifacts_and_keeps_tracked_files_and_repositories(self):
        repository, tracked = self.repository()
        stale = write(repository / "build/stale-validation/log.txt").parent
        stale_file = write(repository / "build/old-report.json")
        fresh = write(repository / "build/fresh/log.txt", modified=self.recent).parent
        clone = write(repository / "build/checkout/.git/HEAD").parents[1]
        write(repository / "build/tracked/untracked-neighbour.bin")
        summary = self.apply_rule(self.rule("agent_coord_build"))
        self.assertFalse(stale.exists() or stale_file.exists())
        self.assertTrue(tracked.exists() and (repository / "build/tracked.json").exists() and fresh.exists() and clone.exists())
        self.assertEqual(summary["skipped"], {"repository_content": 3})
        self.assertEqual(summary["removed"], 2)

    def test_without_git_nothing_in_a_build_directory_is_removed(self):
        stale = write(self.config.projects / "agent-coord/build/stale/log.txt")
        for failure in (FileNotFoundError(), subprocess.TimeoutExpired("git", 30)):
            summary = self.apply_rule(self.rule("agent_coord_build"), run=Commands(git=failure))
            self.assertEqual((summary["status"], summary["removed"]), ("skipped_repository_state_unavailable", 0))
        self.assertTrue(stale.exists())

    def test_verification_copies_outside_a_repository_are_removed_after_seven_days(self):
        root = self.home / ".canvas-browser/verification"
        stale = write(root / "copy-old/canvas.sqlite3").parent
        fresh = write(root / "copy-new/canvas.sqlite3", modified=self.now - 6 * DAY).parent
        os.utime(write(root / "copy-eight-days/canvas.sqlite3"), (self.now - 8 * DAY,) * 2)
        self.apply_rule(self.rule("canvas_browser_verification"))
        self.assertEqual(sorted(path.name for path in root.iterdir()), ["copy-new"])
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.exists())

    def test_release_backups_keep_the_two_newest_records(self):
        records = self.home / ".canvas-browser/releases/records"
        names = ["20261109T151157Z", "20261123T070851Z", "20261123T185010Z", "20261209T151157Z"]
        for name in names:
            write(records / name / "backup/canvas.sqlite3", 20000)
            write(records / name / "record.json")
        write(records / "20261210T000000Z/record.json")                    # a record without a backup
        os.symlink(records / names[3] / "backup", records / "20261211T000000Z-link")
        preview = job.retain_release_backups(self.config, apply=False, receipts=self.receipts)
        self.assertEqual((preview["removed"], len(list(records.glob("*/backup")))), (2, 4))
        summary = job.retain_release_backups(self.config, apply=True, receipts=self.receipts)
        self.assertEqual(sorted(path.parent.name for path in records.glob("*/backup")), names[2:])
        self.assertTrue(all((records / name / "record.json").exists() for name in names))
        self.assertEqual((summary["removed"], summary["retained"], summary["examined"]), (2, 2, 4))
        self.assertEqual(len(self.receipt_lines()), 2)
        self.assertEqual(job.retain_release_backups(self.config, apply=True, receipts=self.receipts)["removed"], 0)

    def test_release_backups_without_a_records_directory(self):
        self.assertEqual(job.retain_release_backups(self.config, apply=True, receipts=self.receipts)["status"], "root_absent")


class LogRotationTests(JobTestCase):
    def setUp(self):
        super().setUp()
        limit = patch.object(job, "LOG_ROTATION_THRESHOLD_BYTES", 1000)
        limit.start()
        self.addCleanup(limit.stop)
        self.log = self.config.homebrew_logs / "syncthing.log"

    def rotate(self, apply=True):
        return job.rotate_logs(self.config, apply=apply, receipts=self.receipts)

    def archive(self, number):
        return gzip.decompress((self.config.homebrew_logs / f"syncthing.log.{number}.gz").read_bytes())

    def test_oversized_log_is_copied_and_emptied_while_its_writer_keeps_the_file(self):
        first = b"first generation\n" * 100
        self.log.write_bytes(first)
        small = write(self.config.homebrew_logs / "redis.log", content=b"small\n")
        write(self.config.homebrew_logs / "notes.txt", content=b"y" * 5000)
        inode = self.log.stat().st_ino
        with open(self.log, "ab") as writer:                               # the service's open descriptor
            summary = self.rotate()
            writer.write(b"written after rotation\n")
        self.assertEqual(self.archive(1), first)
        self.assertEqual(self.log.read_bytes(), b"written after rotation\n")
        self.assertEqual(self.log.stat().st_ino, inode)
        self.assertEqual(small.read_bytes(), b"small\n")
        self.assertEqual((summary["removed"], summary["examined"], summary["retained"]), (1, 2, 1))
        self.assertEqual(self.receipt_lines()[0]["rotated_bytes"], len(first))
        self.assertEqual(sorted(path.name for path in self.config.homebrew_logs.iterdir()),
                         ["notes.txt", "redis.log", "syncthing.log", "syncthing.log.1.gz"])

    def test_at_most_two_archives_are_kept(self):
        generations = [bytes([65 + number]) * 2000 for number in range(4)]
        for content in generations:
            self.log.write_bytes(content)
            self.rotate()
        self.assertEqual((self.archive(1), self.archive(2)), (generations[3], generations[2]))
        self.assertEqual(sorted(path.name for path in self.config.homebrew_logs.iterdir()),
                         ["syncthing.log", "syncthing.log.1.gz", "syncthing.log.2.gz"])

    def test_a_log_exactly_at_the_threshold_stays(self):
        self.log.write_bytes(b"x" * 1000)
        self.assertEqual(self.rotate()["removed"], 0)
        self.assertEqual(len(self.log.read_bytes()), 1000)

    def test_preview_and_linked_logs_change_nothing(self):
        self.log.write_bytes(b"x" * 5000)
        os.symlink(self.log, self.config.homebrew_logs / "alias.log")
        summary = self.rotate(apply=False)
        self.assertEqual(summary["removed"], 1)
        self.assertEqual(len(self.log.read_bytes()), 5000)
        self.assertEqual(sorted(path.name for path in self.config.homebrew_logs.iterdir()), ["alias.log", "syncthing.log"])


class DefaultLimitTests(unittest.TestCase):
    def test_documented_limits(self):
        self.assertEqual(job.LOG_ROTATION_THRESHOLD_BYTES, 50 * 1024 ** 2)
        self.assertEqual((job.LOG_ROTATION_ARCHIVES, job.RELEASE_BACKUPS_RETAINED), (2, 2))
        self.assertEqual((job.DOCKER_DISK_FILE_LIMIT_BYTES, job.DOCKER_PRUNE_INTERVAL_DAYS), (15 * GIB, 7))
        self.assertEqual((job.LOG_ARCHIVE_AGE_DAYS, job.LOG_ARCHIVE_INTERVAL_DAYS), (14, 7))
        self.assertEqual(job.BUILD_FLOOR_BYTES, 30 * GIB)


class DockerTests(JobTestCase):
    PRUNES = [["docker", "builder", "prune", "-f", "--filter", "until=168h"], ["docker", "image", "prune", "-f"]]

    def daemon(self, running=True, prune_status=0):
        def docker(arguments, options):
            self.assertLessEqual(options["timeout"], 900)
            if not running:
                return 1, "", "Cannot connect to the Docker daemon at unix:///var/run/docker.sock."
            if arguments[1] == "version":
                return 0, "29.1.3\n", ""
            if arguments[1:3] == ["system", "df"]:
                return 0, '{"Type":"Images","TotalCount":"4","Active":"1","Size":"3.1GB","Reclaimable":"2GB (64%)"}\n' \
                          '{"Type":"Build Cache","TotalCount":"90","Active":"0","Size":"8GB","Reclaimable":"8GB"}\n', ""
            return prune_status, "Total reclaimed space: 1.2GB\n", "" if prune_status == 0 else "prune failed"
        return Commands(docker=docker)

    def maintain(self, commands, state=None, apply=True):
        state = {} if state is None else state
        return job.maintain_docker(self.config, state, apply=apply, now=self.now, run=commands), state

    def assert_only_inspected(self, commands):
        self.assertEqual([call[1] for call in commands.named("docker")], ["version"])
        self.assertEqual([call for call in commands.calls if "open" in os.path.basename(call[0]) or "Docker.app" in " ".join(call)], [])

    def test_stopped_daemon_is_never_started_and_nothing_is_pruned(self):
        commands = self.daemon(running=False)
        status, state = self.maintain(commands)
        self.assertEqual((status["daemon"], status["prune"], state), ("not_running", "daemon_not_running", {}))
        self.assert_only_inspected(commands)

    def test_missing_or_hung_client_is_reported(self):
        status, _ = self.maintain(Commands(docker=FileNotFoundError()))
        self.assertEqual((status["daemon"], status["prune"]), ("client_not_installed", "client_not_installed"))
        status, _ = self.maintain(Commands(docker=subprocess.TimeoutExpired("docker", 8)))
        self.assertEqual((status["daemon"], status["prune"]), ("not_running", "daemon_not_running"))

    def test_running_daemon_is_pruned_of_dangling_images_and_old_build_cache_only(self):
        commands = self.daemon()
        status, state = self.maintain(commands)
        self.assertEqual(commands.named("docker")[2:], self.PRUNES)
        self.assertEqual((status["daemon"], status["prune"], status["server_version"]), ("running", "completed", "29.1.3"))
        self.assertEqual(state["docker_last_prune_at"], job.iso(self.now))
        self.assertEqual(status["usage"][0], {"type": "Images", "count": "4", "active": "1", "size": "3.1GB",
                                              "reclaimable": "2GB (64%)"})
        self.assertEqual(status["prune_results"][0]["result"], "Total reclaimed space: 1.2GB")
        forbidden = ("-a", "--all", "--volumes", "volume", "system", "container", "rm", "rmi")
        for call in commands.named("docker")[2:]:
            self.assertFalse(set(call[1:]) & set(forbidden), call)

    def test_prune_waits_seven_days_and_a_preview_never_prunes(self):
        commands = self.daemon()
        status, _ = self.maintain(commands, {"docker_last_prune_at": job.iso(self.now - 6 * DAY)})
        self.assertEqual(status["prune"], "not_due")
        self.assertEqual([call[1] for call in commands.named("docker")], ["version", "system"])
        commands = self.daemon()
        status, state = self.maintain(commands, {"docker_last_prune_at": job.iso(self.now - 8 * DAY)}, apply=False)
        self.assertEqual(status["prune"], "due")
        self.assertEqual([call[1] for call in commands.named("docker")], ["version", "system"])
        self.assertEqual(state["docker_last_prune_at"], job.iso(self.now - 8 * DAY))
        commands = self.daemon()
        self.assertEqual(self.maintain(commands, {"docker_last_prune_at": job.iso(self.now - 8 * DAY)})[0]["prune"], "completed")

    def test_failed_prune_is_retried_on_the_next_run(self):
        status, state = self.maintain(self.daemon(prune_status=1))
        self.assertEqual((status["prune"], state), ("failed", {}))

    def test_disk_file_is_measured_by_allocated_bytes_against_the_fifteen_gibibyte_limit(self):
        disk = self.config.docker_disk_file
        disk.parent.mkdir(parents=True)
        with open(disk, "wb") as handle:                                   # sparse, as Docker.raw is
            handle.write(b"x" * 65536)
            handle.truncate(64 * GIB)
        status, _ = self.maintain(self.daemon(running=False))
        self.assertEqual(status["disk_file_apparent_bytes"], 64 * GIB)
        self.assertLess(status["disk_file_bytes"], GIB)
        self.assertFalse(status["disk_file_over_limit"])
        with patch.object(job, "read_docker_disk_file", return_value=(16 * GIB, 64 * GIB)):
            self.assertTrue(self.maintain(self.daemon(running=False))[0]["disk_file_over_limit"])
        with patch.object(job, "read_docker_disk_file", return_value=(15 * GIB, 64 * GIB)):
            self.assertFalse(self.maintain(self.daemon(running=False))[0]["disk_file_over_limit"])

    def test_disk_file_read_is_isolated_bounded_and_never_under_group_containers(self):
        self.assertEqual(self.config.docker_disk_file,
                         self.home / "Library/Containers/com.docker.docker/Data/vms/0/data/Docker.raw")
        self.assertIsNone(job.read_docker_disk_file(self.config))                              # absent file
        seen = []

        def interpreter(arguments, options):
            seen.append((arguments, options["timeout"]))
            raise subprocess.TimeoutExpired(arguments, options["timeout"])                     # as a privacy prompt would
        commands = Commands(**{os.path.basename(self.config.interpreter): interpreter})
        self.assertIsNone(job.read_docker_disk_file(self.config, commands))
        self.assertEqual(seen[0][1], 5)
        self.assertNotIn("Group Containers", " ".join(seen[0][0]))

        class Moved(job.Configuration):
            docker_disk_file = Path("/Users/someone/Library/Group Containers/group.com.docker/Docker.raw")
        moved = Moved(**{name: getattr(self.config, name) for name in self.config.__dataclass_fields__})
        with self.assertRaises(ValueError):
            job.read_docker_disk_file(moved, commands)
        self.assertEqual(len(seen), 1)


class SessionLogFixture(JobTestCase):
    def setUp(self):
        super().setUp()
        self.claude, self.codex = self.home / ".claude/projects", self.home / ".codex/sessions"
        self.project = self.claude / "-opt-projects-rig"
        self.old = [write(self.project / f"{SESSION}.jsonl", content=b'{"turn": 1}\n' * 500),
                    write(self.project / SESSION / "subagents/agent-a1.jsonl", content=b'{"agent": 1}\n' * 50),
                    write(self.project / SESSION / "subagents/agent-a1.meta.json", content=b"{}"),
                    write(self.project / SESSION / "tool-results/hook-1-additionalContext.txt", content=b"context"),
                    write(self.codex / f"2026/08/01/rollout-2026-08-01T10-00-00-{OTHER_SESSION}.jsonl.zst", content=b"zst-bytes")]
        self.memory = [write(self.project / "memory/MEMORY.md", content=b"- index\n"),
                       write(self.project / "memory/a-fact.md", content=b"fact\n")]
        self.unrelated = [write(self.project / "settings.local.json", content=b"{}"),
                          write(self.codex / "2026/08/01/notes.txt", content=b"not a rollout"),
                          write(self.home / ".codex/history.jsonl", content=b"{}\n")]
        active = "44444444-4444-4444-8444-444444444444"
        self.active = [write(self.project / f"{active}.jsonl", content=b"old part\n"),
                       write(self.project / active / "tool-results/new.txt", content=b"new", modified=self.recent),
                       write(self.codex / f"2026/12/09/rollout-2026-12-09T10-00-00-{active}.jsonl", content=b"{}\n",
                             modified=self.recent)]
        write(self.config.usage_ledger, content=b"SQLite format 3\x00" + b"\x00" * 100)
        self.coordination_database()
        self.store = self.root / "fake-s3"
        (self.store / "objects").mkdir(parents=True)
        (self.store / "account").write_text(job.ARCHIVE_BUCKET_ACCOUNT)
        binaries = self.root / "bin"
        binaries.mkdir()
        (binaries / "aws").write_text(FAKE_AWS.format(interpreter=sys.executable))
        (binaries / "aws").chmod(0o755)
        for target, value in ((job, {"COMMAND_PATH": f"{binaries}:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin"}),):
            patcher = patch.multiple(target, **value)
            patcher.start()
            self.addCleanup(patcher.stop)
        environment = patch.dict(os.environ, {"HOME": str(self.home), "FAKE_S3": str(self.store)})
        environment.start()
        self.addCleanup(environment.stop)
        self.digests = {path: digest(path) for path in self.old}

    def coordination_database(self, *, open_threads=(), archived_threads=()):
        path = self.config.coordination_database
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        connection = sqlite3.connect(path)
        connection.execute("CREATE TABLE work_threads (thread_id TEXT, attention TEXT)")
        connection.execute("CREATE TABLE claude_sessions (thread_id TEXT, native_id TEXT)")
        for attention, threads in (("now", open_threads), ("archived", archived_threads)):
            for thread, native in threads:
                connection.execute("INSERT INTO work_threads VALUES (?, ?)", (thread, attention))
                connection.execute("INSERT INTO claude_sessions VALUES (?, ?)", (thread, native))
        connection.commit()
        connection.close()

    def archive(self, state=None, *, apply=True, forced=False, run=subprocess.run):
        state = {} if state is None else state
        return job.archive_session_logs(self.config, state, apply=apply, forced=forced, now=self.now, run=run), state

    def aws_calls(self):
        log = self.store / "calls.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def assert_sources_intact(self):
        for path, expected in self.digests.items():
            self.assertEqual(digest(path), expected, path)

    def assert_nothing_else_touched(self):
        for path in self.memory + self.unrelated + self.active:
            self.assertTrue(path.exists(), path)


class SessionSelectionTests(SessionLogFixture):
    def select(self):
        selected, protection = job.select_session_logs(self.config, self.now)
        return {member: source for member, source, _ in selected}, protection

    def test_selects_whole_idle_sessions_and_nothing_that_is_not_a_session_log(self):
        selected, protection = self.select()
        self.assertEqual(sorted(selected.values()), sorted(str(path) for path in self.old))
        self.assertIn(f"claude/projects/-opt-projects-rig/{SESSION}.jsonl", selected)
        self.assertIn(f"claude/projects/-opt-projects-rig/{SESSION}/subagents/agent-a1.jsonl", selected)
        self.assertIn(f"codex/sessions/2026/08/01/rollout-2026-08-01T10-00-00-{OTHER_SESSION}.jsonl.zst", selected)
        self.assertEqual(protection, {"open_thread_protection": "available", "sessions_retained_for_open_threads": 0})

    def test_sessions_codex_archived_are_selected_under_their_own_prefix(self):
        name = f"rollout-2026-08-02T10-00-00-{THIRD_SESSION}.jsonl.zst"
        archived = write(self.home / ".codex/archived_sessions" / name, content=b"zst-bytes")
        recent = write(self.home / ".codex/archived_sessions" / name.replace("08-02", "12-02"), content=b"zst-bytes",
                       modified=self.now - 13 * DAY)
        selected, _ = self.select()
        self.assertEqual(selected[f"codex/archived_sessions/{name}"], str(archived))
        self.assertNotIn(str(recent), selected.values())
        self.assertEqual(self.archive()[0]["status"], "archived")
        self.assertFalse(archived.exists())
        self.assertTrue(recent.exists())

    def test_a_session_with_one_recent_file_is_left_whole(self):
        os.utime(self.old[3], (self.recent, self.recent))
        selected, _ = self.select()
        self.assertEqual(sorted(selected.values()), [str(self.old[4])])

    def test_the_age_limit_is_fourteen_days(self):
        for path in self.old[:4]:
            os.utime(path, (self.now - 13 * DAY,) * 2)
        os.utime(self.old[4], (self.now - 15 * DAY,) * 2)
        self.assertEqual(sorted(self.select()[0].values()), [str(self.old[4])])

    def test_sessions_of_conversations_that_are_not_archived_stay(self):
        self.coordination_database(open_threads=[("thread-a", SESSION)], archived_threads=[(OTHER_SESSION, "")])
        selected, protection = self.select()
        self.assertEqual(sorted(selected.values()), [str(self.old[4])])
        self.assertEqual(protection, {"open_thread_protection": "available", "sessions_retained_for_open_threads": 1})
        self.coordination_database(open_threads=[(OTHER_SESSION, "")])              # a Codex thread is its own session
        self.assertEqual(sorted(self.select()[0].values()), sorted(str(path) for path in self.old[:4]))

    def test_links_are_never_selected(self):
        os.symlink(self.memory[0], self.project / SESSION / "tool-results/link.txt")
        os.symlink(self.project / "memory", self.claude / "-linked-project")
        self.assertEqual(sorted(self.select()[0].values()), sorted(str(path) for path in self.old))


@unittest.skipUnless(shutil.which("zstd") and shutil.which("tar"), "archive_directory.py needs zstd and tar")
class SessionArchivalTests(SessionLogFixture):
    """The real archive_directory.py runs against a local stand-in for the AWS CLI."""
    def test_archives_verifies_then_removes_sources_and_keeps_receipts(self):
        status, state = self.archive()
        self.assertEqual(status["status"], "archived", status)
        label = time.strftime("%Y-%m", time.localtime(self.now))
        for path in self.old:
            self.assertFalse(path.exists(), path)
        self.assert_nothing_else_touched()
        self.assertFalse((self.project / SESSION).exists())                      # the emptied session directory
        self.assertTrue(self.project.is_dir() and (self.codex / "2026/08/01/notes.txt").exists())
        receipts = self.config.state / "archives" / label
        self.assertEqual(sorted(path.name for path in receipts.iterdir()),
                         ["ARCHIVE.json", "ARCHIVE.md", "FILE_INDEX.txt", "RECEIPT.json"])
        record, receipt = json.loads((receipts / "ARCHIVE.json").read_text()), json.loads((receipts / "RECEIPT.json").read_text())
        self.assertEqual((record["status"], record["verification"], record["version_id"]),
                         ("archived", job.ARCHIVE_VERIFICATION, "v1"))
        self.assertEqual(receipt["source_removal"], {"removed": 5, "removed_bytes": receipt["source_bytes"],
                                                      "already_absent": 0, "retained_changed": 0, "errors": []})
        self.assertEqual((receipt["files"], receipt["version_id"], receipt["verification"]), (5, "v1", job.ARCHIVE_VERIFICATION))
        member = f"claude/projects/-opt-projects-rig/{SESSION}.jsonl"
        self.assertEqual(record["entries"][member]["sha256"], self.digests[self.old[0]])
        self.assertFalse((self.config.state / "staging" / label).exists())
        self.assertEqual(state["log_archive_last_at"], job.iso(self.now))
        self.assertEqual(status["next_due_at"], job.iso(self.now + 7 * DAY))
        lines = [line for line in self.receipt_lines() if line["rule"] == "session_log_archival"]
        self.assertEqual(sorted(line["path"] for line in lines), sorted(str(path) for path in self.old))
        self.assertTrue(all(line["version_id"] == "v1" and line["sha256"] for line in lines))
        # The exact recorded version was downloaded before anything was removed.
        downloads = [call for call in self.aws_calls() if call[:2] == ["s3api", "get-object"]]
        self.assertEqual(len(downloads), 1)
        self.assertEqual(downloads[0][downloads[0].index("--version-id") + 1], "v1")
        self.assertTrue((self.store / "objects" / record["object_key"]).is_file())

    def test_archive_restores_byte_for_byte(self):
        self.archive()
        label = time.strftime("%Y-%m", time.localtime(self.now))
        receipts = self.config.state / "archives" / label
        destination = self.root / "restored"
        subprocess.run([sys.executable, str(self.config.archive_tool), "restore", str(receipts), "--destination",
                        str(destination)], check=True, capture_output=True, env=job.command_environment())
        for path, expected in self.digests.items():
            prefix, root = ("claude/projects", self.claude) if job.is_within(path, self.claude) else ("codex/sessions", self.codex)
            self.assertEqual(digest(destination / prefix / path.relative_to(root)), expected)

    def test_a_download_that_fails_verification_removes_nothing(self):
        (self.store / "corrupt-downloads").touch()
        status, state = self.archive()
        self.assertEqual(status["status"], "failed")
        self.assert_sources_intact()
        self.assertEqual(state, {})
        self.assertFalse((self.config.state / "archives").exists())
        self.assertEqual(list((self.config.state / "staging").iterdir()), [])
        self.assertEqual(list(self.config.archive_state.glob("*/**/contents.tar.zst")), [])
        (self.store / "corrupt-downloads").unlink()
        self.assertEqual(self.archive(state)[0]["status"], "archived")                 # the next run succeeds

    def test_expired_credentials_end_the_step_cleanly_with_nothing_removed(self):
        (self.store / "signed-out").touch()
        state = {}
        first, _ = self.archive(state)
        self.assertEqual((first["status"], first["blocked_since"]), ("aws_credentials_unavailable", job.iso(self.now)))
        self.assertNotIn("error", first)
        self.assert_sources_intact()
        self.assertEqual(self.aws_calls(), [["sts", "get-caller-identity", "--output", "json"]])
        self.assertFalse((self.config.state / "staging").exists())
        self.assertEqual(state, {"log_archive_blocked_since": job.iso(self.now)})
        self.now += DAY
        second, _ = self.archive(state)
        self.assertEqual(second["blocked_since"], job.iso(self.now - DAY))             # still due; blocked since the first day
        (self.store / "signed-out").unlink()
        third, _ = self.archive(state)
        self.assertEqual(third["status"], "archived")
        self.assertNotIn("log_archive_blocked_since", state)

    def test_another_account_or_a_missing_client_counts_as_unavailable(self):
        (self.store / "account").write_text("000000000000")
        self.assertEqual(self.archive()[0]["status"], "aws_credentials_unavailable")
        for failure in (FileNotFoundError(), subprocess.TimeoutExpired("aws", 45), (0, "not json", "")):
            self.assertEqual(self.archive(run=Commands(aws=failure))[0]["status"], "aws_credentials_unavailable")
        self.assert_sources_intact()

    def test_credentials_expiring_during_the_upload_remove_nothing(self):
        real = subprocess.run

        def expire_after_identity(arguments, options):
            result = real(arguments, **options)
            (self.store / "signed-out").touch()
            return result
        status, state = self.archive(run=Commands(aws=expire_after_identity))
        self.assertEqual((status["status"], state), ("failed", {}))
        self.assert_sources_intact()
        self.assertEqual(list((self.config.state / "staging").iterdir()), [])

    def test_a_source_changed_after_staging_is_kept(self):
        real = subprocess.run

        def append_during_upload(arguments, options):
            with open(self.old[0], "ab") as handle:                            # the session was resumed meanwhile
                handle.write(b'{"turn": "resumed"}\n')
            return real(arguments, **options)
        interpreter = os.path.basename(self.config.interpreter)
        status, _ = self.archive(run=Commands(**{interpreter: append_during_upload}))
        self.assertEqual(status["status"], "archived")
        self.assertEqual(status["archive"]["source_removal"]["retained_changed"], 1)
        self.assertEqual(status["archive"]["source_removal"]["removed"], 4)
        self.assertTrue(self.old[0].read_bytes().endswith(b'{"turn": "resumed"}\n'))
        self.assertTrue(all(not path.exists() for path in self.old[1:]))

    def test_a_source_rewritten_to_the_same_size_after_staging_is_kept(self):
        real, original = subprocess.run, self.old[4].read_bytes()

        def rewrite_during_upload(arguments, options):
            self.old[4].write_bytes(bytes(reversed(original)))                 # same length, different bytes
            return real(arguments, **options)
        interpreter = os.path.basename(self.config.interpreter)
        status, _ = self.archive(run=Commands(**{interpreter: rewrite_during_upload}))
        self.assertEqual(status["archive"]["source_removal"]["retained_changed"], 1)
        self.assertEqual(self.old[4].read_bytes(), bytes(reversed(original)))

    def test_weekly_interval_force_and_preview(self):
        state = {"log_archive_last_at": job.iso(self.now - 6 * DAY)}
        status, _ = self.archive(state)
        self.assertEqual((status["status"], status["next_due_at"]), ("not_due", job.iso(self.now + DAY)))
        self.assertEqual(self.aws_calls(), [])
        preview, _ = self.archive(dict(state), apply=False, forced=True)
        self.assertEqual((preview["status"], preview["candidate_files"]), ("dry_run", 5))
        self.assertEqual(preview["candidate_bytes"], sum(path.stat().st_size for path in self.old))
        self.assertEqual(self.aws_calls(), [])
        self.assertFalse(self.config.state.exists())
        self.assert_sources_intact()
        self.assertEqual(self.archive(dict(state), forced=True)[0]["status"], "archived")
        self.assertFalse(self.old[0].exists())

    def test_due_after_a_week_and_a_second_archive_in_one_month_gets_its_own_label(self):
        label = time.strftime("%Y-%m", time.localtime(self.now))
        self.assertEqual(self.archive()[0]["status"], "archived")
        again = write(self.project / f"{OPEN_SESSION}.jsonl", content=b"later session\n")
        status, _ = self.archive(forced=True)
        self.assertEqual((status["status"], status["archive"]["label"]), ("archived", label + "-02"))
        self.assertFalse(again.exists())
        self.assertEqual(sorted(path.name for path in (self.config.state / "archives").iterdir()), [label, label + "-02"])

    def test_unreadable_conversation_records_leave_every_log(self):
        for damage in (lambda path: path.unlink(), lambda path: path.write_bytes(b"not a database")):
            with self.subTest():
                self.coordination_database()
                damage(self.config.coordination_database)
                status, state = self.archive(forced=True)
                self.assertEqual(status["status"], "open_conversations_unavailable")
                self.assertNotIn("log_archive_last_at", state)             # the next daily run tries again
                self.assertEqual(self.aws_calls(), [])
                self.assert_sources_intact()

    def test_nothing_to_archive_records_the_run(self):
        for path in self.old:
            os.utime(path, (self.recent, self.recent))
        status, state = self.archive()
        self.assertEqual((status["status"], status["candidate_files"]), ("no_candidates", 0))
        self.assertEqual(state["log_archive_last_at"], job.iso(self.now))
        self.assertEqual(self.aws_calls(), [])

    def test_without_the_usage_ledger_the_logs_stay(self):
        os.unlink(self.config.usage_ledger)
        status, state = self.archive()
        self.assertEqual((status["status"], state), ("usage_ledger_unavailable", {}))
        self.assertEqual(self.aws_calls(), [])
        self.assert_sources_intact()


class SessionArchivalRecoveryTests(SessionLogFixture):
    """Failure paths of the archive tool, simulated at the process boundary."""
    def tool(self, *, exit_status=0, record_status="archived", verification=job.ARCHIVE_VERIFICATION, version="v7"):
        def run(arguments, options):
            if "sts" in arguments:
                return 0, json.dumps({"Account": job.ARCHIVE_BUCKET_ACCOUNT}), ""
            staging = Path(arguments[3])
            entries = {path.relative_to(staging).as_posix(): {"type": "file", "size": path.stat().st_size, "sha256": digest(path)}
                       for path in staging.rglob("*") if path.is_file()}
            if record_status:
                record = {"status": record_status, "bucket": "bucket", "object_key": "snapshots/s/contents.tar.zst",
                          "version_id": version, "archive_sha256": "0" * 64, "archive_bytes": 1, "source_bytes": 2,
                          "entries": entries}
                if verification:
                    record["verification"] = verification
                (staging / "ARCHIVE.json").write_text(json.dumps(record))
            return exit_status, "", ""
        return Commands(aws=run, **{os.path.basename(self.config.interpreter): run})

    def test_unverified_outcomes_never_remove_a_source(self):
        cases = {"tool failed": dict(exit_status=1), "no record": dict(record_status=None),
                 "uploaded only": dict(record_status="uploaded", verification=None),
                 "verified flag without a verified state": dict(record_status="uploaded"),
                 "no version": dict(version=None), "wrong verification": dict(verification="size_only"),
                 "failed after verification record": dict(exit_status=1, record_status="uploaded", verification=None)}
        for name, options in cases.items():
            with self.subTest(name):
                status, state = self.archive(run=self.tool(**options))
                self.assertEqual((status["status"], state), ("failed", {}))
                self.assert_sources_intact()
                self.assertEqual(list((self.config.state / "staging").iterdir()), [])
                self.assertFalse((self.config.state / "archives").exists())

    def test_a_verified_archive_whose_tool_then_failed_is_not_trusted_in_the_same_run(self):
        status, _ = self.archive(run=self.tool(exit_status=1))
        self.assertEqual(status["status"], "failed")
        self.assert_sources_intact()

    def test_interrupted_run_is_finished_or_discarded_on_the_next_run(self):
        verified = self.config.state / "staging/2026-11"
        for path in self.old[:2]:
            write(verified / "claude/projects" / path.relative_to(self.claude), content=path.read_bytes())
        entries = {path.relative_to(verified).as_posix(): {"type": "file", "size": path.stat().st_size, "sha256": digest(path)}
                   for path in verified.rglob("*") if path.is_file()}
        (verified / "ARCHIVE.json").write_text(json.dumps({
            "status": "verified_remote", "verification": job.ARCHIVE_VERIFICATION, "version_id": "v3", "bucket": "b",
            "object_key": "k", "archive_sha256": "0" * 64, "archive_bytes": 1, "source_bytes": 2, "entries": entries}))
        unverified = self.config.state / "staging/2026-10"
        write(unverified / "claude/projects/-opt-projects-rig" / f"{SESSION}.jsonl", content=b"partial copy")
        state = {"log_archive_last_at": job.iso(self.now - DAY)}
        status, state = self.archive(state)
        self.assertEqual(status["resumed"]["source_removal"]["removed"], 2)
        self.assertFalse(self.old[0].exists() or self.old[1].exists())
        self.assertTrue(all(path.exists() for path in self.old[2:]))
        self.assertTrue((self.config.state / "archives/2026-11/RECEIPT.json").exists())
        self.assertEqual(list((self.config.state / "staging").iterdir()), [])
        self.assertEqual(state["log_archive_last_at"], job.iso(self.now))

    def test_only_members_below_the_session_log_roots_are_removed(self):
        outside = write(self.home / ".claude/settings.json", content=b"{}")
        record = {"bucket": "b", "object_key": "k", "version_id": "v", "entries": {
            "claude/settings.json": {"type": "file", "size": 2, "sha256": digest(outside)},
            "claude/projects/../settings.json": {"type": "file", "size": 2, "sha256": digest(outside)},
            f"claude/projects/-opt-projects-rig/{SESSION}.jsonl": {"type": "file", "size": 1, "sha256": "0" * 64},
            "claude/projects/-opt-projects-rig": {"type": "directory"}}}
        outcome = job.remove_archived_sources(self.config, record, self.receipts)
        self.assertTrue(outside.exists())
        self.assertEqual((outcome["removed"], outcome["retained_changed"]), (0, 1))
        self.assert_sources_intact()


class MaintainTests(SessionLogFixture):
    def commands(self, **overrides):
        handlers = {"lsof": (0, "n/dev/null\n", ""), "docker": (1, "", "Cannot connect to the Docker daemon"), "uv": (0, "", ""),
                    "diskutil": diskutil(), **overrides}
        return Commands(**handlers)

    def maintain(self, apply, commands=None, **options):
        return job.maintain(self.config, apply=apply, now=self.now, run=commands or self.commands(), **options)

    def test_preview_changes_nothing_anywhere(self):
        old = write(self.config.shared_temporary / "old.json")
        write(self.config.homebrew_logs / "big.log", content=b"x" * (job.LOG_ROTATION_THRESHOLD_BYTES + 1))
        before = sorted((str(path), path.stat().st_size if path.is_file() else None) for path in self.root.rglob("*")
                        if "fake-s3" not in path.parts)
        record = self.maintain(False)
        after = sorted((str(path), path.stat().st_size if path.is_file() else None) for path in self.root.rglob("*")
                       if "fake-s3" not in path.parts)
        self.assertEqual(before, after)
        self.assertTrue(old.exists())
        self.assertFalse(self.config.state.exists())
        self.assertEqual(self.aws_calls(), [])
        self.assertEqual((record["mode"], record["retention"]["mode"], record["log_archival"]["status"]),
                         ("dry_run", "dry_run", "dry_run"))
        self.assertEqual(record["retention"]["removed"], 2)
        self.assertEqual(record["consumers"], [])
        self.assertIsNone(record["unattributed_bytes"])

    @unittest.skipUnless(shutil.which("zstd") and shutil.which("tar"), "archive_directory.py needs zstd and tar")
    def test_apply_runs_every_step_and_writes_the_record_the_watchdog_reads(self):
        old = write(self.config.shared_temporary / "old.json")
        record = self.maintain(True)
        job.write_record(self.config, record, self.now)
        self.assertFalse(old.exists())
        self.assertEqual((record["errors"], record["warnings"]), ([], []))
        self.assertEqual(record["log_archival"]["status"], "archived")
        latest = json.loads((self.config.state / "latest.json").read_text())
        dated = self.config.state / "history" / (time.strftime("%Y-%m-%d", time.localtime(self.now)) + ".json")
        self.assertEqual(latest, json.loads(dated.read_text()))
        self.assertEqual(list(self.config.state.rglob("*.pending")), [])
        self.assertEqual(latest["container"], {"total_bytes": 460 * GIB, "free_bytes": 100 * GIB, "used_bytes": 360 * GIB,
                                               "source": "diskutil"})
        self.assertEqual((latest["container_total_bytes"], latest["container_free_bytes"]), (460 * GIB, 100 * GIB))
        for name in ("measured_at", "daily_growth_bytes", "days_until_full", "top_growers", "docker_raw_bytes", "docker",
                     "retention", "log_archival", "consumers", "unattributed_bytes", "growth"):
            self.assertIn(name, latest)
        self.assertIsNotNone(job.parse_iso(latest["measured_at"]))
        self.assertIsNotNone(job.datetime.fromisoformat(latest["measured_at"]).tzinfo)
        consumer = next(item for item in latest["consumers"] if item["path"] == str(self.home / ".claude"))
        self.assertEqual(set(consumer), {"path", "allocated_bytes", "private_bytes", "unknown_bytes", "files", "partial"})
        self.assertGreater(consumer["allocated_bytes"], 0)
        self.assertEqual(json.loads((self.config.state / "state.json").read_text())["log_archive_last_at"], job.iso(self.now))

    def test_second_day_reports_growth_days_until_full_and_top_growers(self):
        first = self.maintain(True, self.commands(diskutil=diskutil(free=100 * GIB), aws=(255, "", "expired")))
        job.write_record(self.config, first, self.now)
        self.assertIsNone(first["days_until_full"])
        self.assertEqual(first["top_growers"], [])
        self.now += DAY
        write(self.home / ".local/state/ramble/audio/recording.flac", content=os.urandom(3 * 1024 * 1024),
              modified=self.now - 60)
        second = self.maintain(True, self.commands(diskutil=diskutil(free=98 * GIB), aws=(255, "", "expired")))
        job.write_record(self.config, second, self.now)
        self.assertEqual((second["daily_growth_bytes"], second["days_until_full"]), (2 * GIB, 49.0))
        self.assertEqual(second["days_until_build_floor"], 34.0)
        self.assertEqual(second["top_growers"][0]["path"], str(self.home / ".local/state/ramble"))
        self.assertGreaterEqual(second["top_growers"][0]["bytes_per_day"], 3 * 1024 * 1024)
        self.assertEqual(second["top_growers_since"], first["measured_at"])
        self.assertEqual(len(list((self.config.state / "history").glob("*.json"))), 2)
        self.assertEqual(second["log_archival"]["status"], "aws_credentials_unavailable")
        self.assertEqual(second["errors"], [])                                      # an expired sign-in is not a failure

    def test_a_failing_step_is_reported_and_the_others_still_run(self):
        old = write(self.config.shared_temporary / "old.json")
        with patch.object(job, "maintain_docker", side_effect=RuntimeError("docker step broke")), \
             patch.object(job, "archive_session_logs", side_effect=OSError("archive step broke")):
            record = self.maintain(True)
        self.assertFalse(old.exists())
        self.assertEqual(len(record["errors"]), 2)
        self.assertIn("docker step broke", record["errors"][0])
        self.assertIsNone(record["docker_raw_bytes"])
        self.assertEqual(record["container"]["free_bytes"], 100 * GIB)
        self.assertTrue(record["consumers"])
        with patch.object(job, "apply_age_rule", side_effect=RuntimeError("rule broke")):
            record = self.maintain(True, self.commands(aws=(255, "", "")))
        self.assertEqual(len([error for error in record["errors"] if "rule broke" in error]), 8)
        self.assertEqual(len(record["retention"]["rules"]), 10)

    def test_history_older_than_the_retention_is_pruned(self):
        record = self.maintain(True, self.commands(aws=(255, "", "")))
        stale = write(self.config.state / "history/2025-01-01.json", content=b"{}")
        os.utime(stale, (self.now - 401 * DAY,) * 2)
        kept = write(self.config.state / "history/2026-01-01.json", content=b"{}", modified=self.now - 399 * DAY)
        job.write_record(self.config, record, self.now)
        self.assertFalse(stale.exists())
        self.assertTrue(kept.exists())

    @unittest.skipUnless(WATCHDOG.exists(), "Rook's watchdog is not installed on this machine")
    def test_the_installed_watchdog_reads_the_record(self):
        specification = importlib.util.spec_from_file_location("ops_watchdog_check", WATCHDOG)
        watchdog = importlib.util.module_from_spec(specification)
        specification.loader.exec_module(watchdog)
        record = self.maintain(True, self.commands(aws=(255, "", "")))
        job.write_record(self.config, record, self.now)
        path, findings = str(self.config.state / "latest.json"), []
        watchdog.check_disk_capacity_record(self.now, findings, path)
        self.assertEqual(findings, [])
        self.assertIsNotNone(watchdog.parse_iso_epoch(record["measured_at"]))
        self.assertLess(abs(watchdog.parse_iso_epoch(record["measured_at"]) - self.now), 1)
        record.update(days_until_full=5.5, docker_raw_bytes=16 * GIB,
                      top_growers=[{"path": "/Users/walle/.claude", "bytes_per_day": 9 * GIB}])
        job.write_record(self.config, record, self.now)
        watchdog.check_disk_capacity_record(self.now, findings, path)
        self.assertEqual([item["key"] for item in findings], ["disk_capacity_days_until_full", "docker_disk_file_large"])
        self.assertIn("5.5 days", findings[0]["detail"])
        self.assertIn("/Users/walle/.claude", findings[0]["detail"])
        self.assertIn("16.0 GiB", findings[1]["detail"])
        findings.clear()
        watchdog.check_disk_capacity_record(self.now + 73 * 3600, findings, path)
        self.assertEqual([item["key"] for item in findings], ["disk_capacity_record_stale"])

    def test_record_values_have_the_types_and_units_the_watchdog_requires(self):
        record = self.maintain(True, self.commands(aws=(255, "", "")))
        for name in ("days_until_full", "docker_raw_bytes"):
            value = record[name]
            self.assertTrue(value is None or (isinstance(value, (int, float)) and not isinstance(value, bool)
                                              and math.isfinite(value) and value >= 0), name)
        self.assertIsInstance(record["top_growers"], list)
        self.assertTrue(all(isinstance(item["path"], str) for item in record["top_growers"]))
        json.dumps(record, allow_nan=False)


class CommandLineTests(JobTestCase):
    def test_modes_are_exclusive_and_the_default_is_a_preview(self):
        with patch.object(job.Configuration, "default", return_value=self.config), \
             patch.object(job, "maintain", return_value={"mode": "dry_run"}) as maintain, \
             patch("sys.stdout"):
            self.assertEqual(job.main([]), 0)
            self.assertEqual(job.main(["--dry-run", "--archive-logs"]), 0)
        self.assertEqual([call.kwargs["apply"] for call in maintain.call_args_list], [False, False])
        self.assertEqual([call.kwargs["archive_logs"] for call in maintain.call_args_list], [False, True])
        self.assertFalse(self.config.state.exists())
        with self.assertRaises(SystemExit), patch("sys.stderr"):
            job.main(["--dry-run", "--apply"])

    def test_apply_writes_the_record_and_fails_only_on_errors(self):
        record = {"measured_at": job.iso(self.now), "mode": "apply", "errors": [], "warnings": ["one entry kept"],
                  "container": {"free_bytes": GIB}, "retention": {}, "docker": {}, "log_archival": {}}
        with patch.object(job.Configuration, "default", return_value=self.config), patch("sys.stdout"), patch("sys.stderr"):
            with patch.object(job, "maintain", return_value=record):
                self.assertEqual(job.main(["--apply"]), 0)
            self.assertEqual(json.loads((self.config.state / "latest.json").read_text())["mode"], "apply")
            with patch.object(job, "maintain", return_value={**record, "errors": ["a step failed"]}):
                self.assertEqual(job.main(["--apply"]), 1)

    def test_launch_agent_runs_the_job_daily_with_the_required_interpreter(self):
        definition = plistlib.loads((Path(__file__).resolve().parents[1] / "launchd/com.rquinonez.disk-capacity.plist").read_bytes())
        self.assertEqual(definition["Label"], "com.rquinonez.disk-capacity")
        self.assertEqual(definition["ProgramArguments"], ["/Users/walle/.pyenv/versions/3.12.7/bin/python3",
                                                         "/opt/projects/workstation/scripts/maintain_disk_capacity.py", "--apply"])
        self.assertEqual(definition["StartCalendarInterval"], {"Hour": 4, "Minute": 10})
        for name in ("StandardOutPath", "StandardErrorPath"):
            self.assertTrue(definition[name].startswith("/Users/walle/.local/state/disk-capacity/logs/"), definition[name])
        self.assertNotIn("RunAtLoad", definition)


if __name__ == "__main__":
    unittest.main()
