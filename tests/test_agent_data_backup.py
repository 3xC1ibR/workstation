from contextlib import closing
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import io
import os
import sys
import tempfile
import textwrap
import time
import unittest
from unittest.mock import patch


def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parents[1] / f"scripts/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


backup = load("backup_agent_data")
retention = load("configure_agent_retention")
sys.path.insert(0, str(Path(__file__).parents[1] / "skills/personal-applications/scripts"))
import application_check  # noqa: E402


def write_database(path, body="row"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as database:
        database.execute("CREATE TABLE IF NOT EXISTS events (body TEXT)")
        database.execute("INSERT INTO events VALUES (?)", (body,))
        database.commit()


def fake_restic(directory, lines, exit_code):
    """An executable that prints Restic --json lines and exits with exit_code."""
    script = directory / "fake-restic"
    script.write_text(f"#!{sys.executable}\nimport sys\n"
                      f"for line in {lines!r}:\n    print(line)\n"
                      f"sys.exit({exit_code})\n")
    script.chmod(0o755)
    return script


def restic_status(percent):
    return json.dumps({"message_type": "status", "percent_done": percent, "files_done": 1, "total_files": 2})


SUMMARY = json.dumps({"message_type": "summary", "files_new": 2, "data_added": 10, "snapshot_id": "abc123"})
UNREADABLE = json.dumps({"message_type": "error", "error": {"message": "xattr.list: no such file or directory"},
                         "during": "archival", "item": "/source/transcripts/live.jsonl"})
EXIT_THREE = json.dumps({"message_type": "exit_error", "code": 3,
                         "message": "Warning: at least one source file could not be read"})


class AgentDataBackupTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "native sessions"
        self.source.mkdir()
        self.state = self.root / "state"
        self.state.mkdir()
        # Discovery and the coverage audit read ~/.local/state; keep every test off the real one.
        home = patch.object(backup.Path, "home", return_value=self.root / "default-home")
        home.start()
        self.addCleanup(home.stop)

    def test_state_roots_cover_every_directory_except_declared_exclusions(self):
        state = self.root / "home/.local/state"
        for name in ("reader", ".tool-runtime", "service-without-application", "agent-data-backups", "pnpm"):
            (state / name).mkdir(parents=True)
        (state / "notes.txt").write_text("not a directory")
        (state / "linked").symlink_to(self.source)
        self.assertEqual(backup.state_roots(state),
                         [state / ".tool-runtime", state / "reader", state / "service-without-application"])
        self.assertEqual(backup.state_roots(self.root / "absent"), [])
        with patch.object(backup.Path, "home", return_value=self.root / "home"):
            self.assertEqual(backup.state_roots(), backup.state_roots(state))

    def test_state_exclusions_keep_release_records_and_drop_rebuildable_trees(self):
        home = self.root / "home"
        state = home / ".local/state"
        with patch.object(backup.Path, "home", return_value=home):
            patterns, problems = backup.exclusion_patterns(self.root / "no-apps")
        self.assertEqual(problems, [])
        def excluded(relative):
            return any(pattern.matches(state / relative) for pattern in patterns)
        for relative in ["stoic/native-releases/r1/derived-device/Build/x.o",
                         "stoic/native-releases/r1/stoic.xcarchive/Info.plist",
                         "stoic/native-releases/r1/ci-1/signed/Payload/stoic.app/stoic",
                         "stoic/native-releases/r1/ci-1/export/stoic.ipa",
                         "stoic/native-releases/r1/ci-1/artifact/stoic.xcarchive.zip",
                         "stoic/releases/r2/stoic.app/Info.plist",
                         "agent-status/inbox-verification/Ribbon Field.app/Contents/Info.plist",
                         "voice-audition/verification-AbC123/preferences.sqlite3",
                         "voice-audition/version-verification-x1y2z3/history.sqlite3",
                         "voice-audition/crt-round-verification-LGA2Bj/state.sqlite3",
                         "walle-archives/20261210T020000Z/opt/projects/x/contents.tar.zst",
                         "walle-archives/restore-k3j4h5g6/contents.tar.zst",
                         "kasa-control/venv/bin/python", "netumscan-printer/scrolls/venv/pyvenv.cfg",
                         "research-reader/__pycache__/serve.cpython-313.pyc",
                         "forge/harness/.venv/bin/python",
                         "film-recommender/releases/abc/node_modules/react/index.js"]:
            with self.subTest(excluded=relative):
                self.assertTrue(excluded(relative))
        for relative in ["stoic/native-releases/r1/source.tar.gz",
                         "stoic/native-releases/r1/preserved-workspace-source.tar.gz",
                         "stoic/native-releases/r1/restoration.patch",
                         "stoic/native-releases/r1/release-validation.json",
                         "stoic/notes-pre-dedup-backup-2026-12-11.json",
                         "agent-status/inbox/deliveries/a.json",
                         "voice-audition/verification/crt-notification-round-02/receipt.json",
                         "voice-audition/verification-2026-12-20-review/notes.json",
                         "voice-audition/independent-verification-odc84kav/result.json",
                         "voice-audition/preferences.sqlite3",
                         "walle-archives/20261210T020000Z/opt/projects/x/ARCHIVE.json",
                         "walle-archives/restore-validation/tools/py/reference",
                         "kasa-control/venv-notes.txt", "kasa-control/recordings/a.mp4",
                         "agent-coord/.runtime/payloads/x/runtime/lib/python3.12/venv/__init__.py",
                         "forge/runtime/lib/python3.12/venv/scripts/common/activate"]:
            with self.subTest(kept=relative):
                self.assertFalse(excluded(relative))

    def test_prepare_only_run_saves_every_state_directory_without_configuration(self):
        home = self.root / "home"
        state_home = home / ".local/state"
        write_database(state_home / "new-service/history.sqlite3")
        write_database(state_home / "stoic/native-releases/r1/derived-device/index.db")
        (state_home / "stoic/native-releases/r1/source.tar.gz").write_bytes(b"source")
        write_database(state_home / "voice-audition/verification-AbC123/preferences.sqlite3")
        write_database(state_home / "voice-audition/preferences.sqlite3")
        (state_home / ".tool-runtime").mkdir()
        (state_home / "pnpm").mkdir()
        backup_state = state_home / "agent-data-backups"
        backup_state.mkdir()
        original = backup.exclusion_patterns
        with patch.object(backup.Path, "home", return_value=home), \
                patch.object(backup, "exclusion_patterns", lambda: original(self.root / "no-apps")):
            manifest = backup.run({"sources": [str(self.source)]}, backup_state, prepare_only=True)
            report = backup.audit_coverage(manifest)
        self.assertEqual(manifest["sources"], [str(self.source)] + [
            str(state_home / name) for name in (".tool-runtime", "new-service", "stoic", "voice-audition")])
        staged = sorted(Path(entry["source"]).relative_to(state_home).as_posix() for entry in manifest["databases"])
        self.assertEqual(staged, ["new-service/history.sqlite3", "voice-audition/preferences.sqlite3"])
        self.assertEqual(manifest["missed_state_directories"], [])
        self.assertEqual(report["directories"]["missed"], [])
        self.assertEqual(set(report["directories"]["excluded"]), {"agent-data-backups", "pnpm"})
        restic_lines = (backup_state / "exclusions.txt").read_text().splitlines()
        self.assertIn(str(state_home) + "/stoic/native-releases/*/derived-*", restic_lines)
        self.assertIn(str(state_home) + "/voice-audition/verification-??????", restic_lines)

    def test_audit_reports_missed_pending_and_stale_directories(self):
        state = self.root / "home/.local/state"
        for name in ("saved", "saved-parent/child", "unsaved", "agent-data-backups"):
            (state / name).mkdir(parents=True)
        def manifest(offset):
            started = datetime.fromtimestamp(time.time() + offset, timezone.utc).isoformat()
            return {"started_at": started, "sources": [str(state / "saved"), str(state / "saved-parent")]}
        before = backup.audit_coverage(manifest(3600), state)
        self.assertEqual(before["directories"]["saved"], ["saved", "saved-parent"])
        self.assertEqual(before["directories"]["missed"], ["unsaved"])
        self.assertEqual(before["directories"]["excluded"], {"agent-data-backups":
                         backup.EXCLUDED_STATE_DIRECTORIES["agent-data-backups"]})
        self.assertIn("pnpm", before["stale_exclusions"])
        after = backup.audit_coverage(manifest(-3600), state)
        self.assertEqual((after["directories"]["missed"], after["directories"]["pending"]), ([], ["unsaved"]))

    def test_audit_coverage_command_exit_status(self):
        home = self.root / "home"
        state = home / ".local/state"
        (state / "saved").mkdir(parents=True)
        (state / "unsaved").mkdir()
        backup_state = self.root / "backup-state"
        backup_state.mkdir()
        started = datetime.fromtimestamp(time.time() + 3600, timezone.utc).isoformat()
        for sources, expected in (([state / "saved"], 1), ([state / "saved", state / "unsaved"], 0)):
            (backup_state / "manifest.json").write_text(json.dumps(
                {"started_at": started, "sources": [str(path) for path in sources]}))
            output = io.StringIO()
            with self.subTest(expected=expected), patch.object(backup.Path, "home", return_value=home), \
                    patch.object(sys, "argv", ["backup_agent_data.py", "--state", str(backup_state), "--audit-coverage"]), \
                    patch.object(sys, "stdout", output):
                self.assertEqual(backup.main(), expected)
                self.assertEqual(json.loads(output.getvalue())["counts"]["missed"], expected)
        self.assertFalse((backup_state / "run.lock").exists())

    def test_online_snapshot_includes_uncheckpointed_wal(self):
        path = self.source / "history.sqlite3"
        with closing(sqlite3.connect(path)) as source:
            source.execute("PRAGMA journal_mode=WAL")
            source.execute("CREATE TABLE events (body TEXT)")
            source.execute("INSERT INTO events VALUES ('uncheckpointed')")
            source.commit()
            roots, manifest = backup.prepare([self.source, self.root / "missing"], self.state)
            with closing(sqlite3.connect(manifest["databases"][0]["snapshot"])) as restored:
                self.assertEqual(restored.execute("SELECT body FROM events").fetchone(), ("uncheckpointed",))
        self.assertIn(str(path) + "-wal", (self.state / "exclusions.txt").read_text())
        self.assertEqual(manifest["missing_sources"], [str(self.root / "missing")])

    def test_snapshot_error_aborts_instead_of_reporting_success(self):
        path = self.source / "broken.sqlite"
        path.write_bytes(b"SQLite format 3\x00" + b"invalid data")
        with self.assertRaises(sqlite3.DatabaseError):
            backup.prepare([self.source], self.state)
        self.assertFalse((self.state / "manifest.json").exists())

    def test_only_disappearing_child_directories_are_skipped(self):
        scratch = self.source / "scratch"
        for error, fatal in (
            (FileNotFoundError(2, "directory removed", str(scratch)), False),
            (FileNotFoundError(2, "root removed", str(self.source)), True),
            (PermissionError(13, "permission denied", str(scratch)), True),
        ):
            def walk(root, onerror, followlinks):
                onerror(error)
                return []
            with self.subTest(error=error), patch.object(backup.os, "walk", walk):
                if fatal:
                    with self.assertRaises(type(error)):
                        list(backup.regular_files([self.source]))
                else:
                    self.assertEqual(list(backup.regular_files([self.source])), [])

    def test_staging_inside_source_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "outside"):
            backup.prepare([self.root], self.state)

    def test_interrupted_destination_wal_is_removed_before_restarting(self):
        source = self.source / "history.sqlite"
        with closing(sqlite3.connect(source)) as database:
            database.execute("CREATE TABLE events (body TEXT)")
            database.execute("INSERT INTO events VALUES ('current source')")
            database.commit()
        destination = self.state / "history.sqlite"
        pending = destination.with_name(destination.name + ".pending")
        subprocess.run([sys.executable, "-c",
            "import os,sqlite3,sys; d=sqlite3.connect(sys.argv[1]); "
            "d.execute('PRAGMA journal_mode=WAL'); d.execute('CREATE TABLE stale (body TEXT)'); "
            "d.commit(); os._exit(0)", str(pending)], check=True)
        self.assertTrue(Path(str(pending) + "-wal").exists())
        backup.snapshot_database(source, destination)
        with closing(sqlite3.connect(destination)) as database:
            self.assertEqual(database.execute("SELECT body FROM events").fetchone(), ("current source",))
            self.assertEqual(database.execute("SELECT count(*) FROM sqlite_master WHERE name='stale'").fetchone(), (0,))

    # Staging cleanup

    def failing_config(self):
        return {"repository": str(self.root / "repository"), "password_file": str(self.root / "password"),
                "restic": str(self.root / "missing-restic"), "sources": [str(self.source)]}

    @patch.object(backup, "state_roots", return_value=[])
    def test_failed_run_removes_sqlite_staging(self, _roots):
        write_database(self.source / "history.sqlite")
        failure = subprocess.CompletedProcess([], returncode=1)
        with patch.object(backup.subprocess, "run", return_value=failure):
            with self.assertRaisesRegex(RuntimeError, "could not be opened"):
                backup.run(self.failing_config(), self.state)
        self.assertFalse((self.state / "sqlite").exists())

    @patch.object(backup, "state_roots", return_value=[])
    def test_exception_during_preparation_removes_sqlite_staging(self, _roots):
        write_database(self.source / "a.sqlite")
        write_database(self.source / "b.sqlite")
        original, calls = backup.snapshot_database, []
        def snapshot_then_fail(source, destination):
            if calls:
                raise KeyboardInterrupt
            calls.append(source)
            original(source, destination)
        with patch.object(backup, "snapshot_database", snapshot_then_fail):
            with self.assertRaises(KeyboardInterrupt):
                backup.run(self.failing_config(), self.state)
        self.assertEqual(len(calls), 1)
        self.assertFalse((self.state / "sqlite").exists())

    @patch.object(backup, "state_roots", return_value=[])
    def test_prepare_only_keeps_staging_and_prepare_removes_stale_staging(self, _roots):
        stale = self.state / "sqlite/old/abandoned.sqlite"
        stale.parent.mkdir(parents=True)
        stale.write_bytes(b"left by a killed run")
        write_database(self.source / "history.sqlite")
        manifest = backup.run({"sources": [str(self.source)]}, self.state, prepare_only=True)
        self.assertFalse(stale.exists())
        self.assertTrue(Path(manifest["databases"][0]["snapshot"]).is_file())

    # Disappearing and locked sources

    def test_database_removed_before_snapshot_is_recorded_and_skipped(self):
        kept, removed = self.source / "kept.sqlite", self.source / "scratch.sqlite"
        write_database(kept)
        write_database(removed)
        original = backup.snapshot_database
        def remove_then_snapshot(source, destination):
            if source == removed:
                source.unlink()
            original(source, destination)
        with patch.object(backup, "snapshot_database", remove_then_snapshot):
            _, manifest = backup.prepare([self.source], self.state)
        self.assertEqual([entry["source"] for entry in manifest["databases"]], [str(kept)])
        self.assertEqual(manifest["vanished_databases"], [str(removed)])
        self.assertNotIn(str(removed), (self.state / "exclusions.txt").read_text())

    def test_database_removed_during_connect_is_skipped(self):
        removed = self.source / "scratch.sqlite"
        write_database(removed)
        def vanish(*args, **kwargs):
            removed.unlink()
            raise sqlite3.OperationalError("unable to open database file")
        with patch.object(backup.sqlite3, "connect", vanish):
            _, manifest = backup.prepare([self.source], self.state)
        self.assertEqual(manifest["vanished_databases"], [str(removed)])

    def test_existing_database_error_still_fails(self):
        path = self.source / "present.sqlite"
        write_database(path)
        with patch.object(backup.sqlite3, "connect", side_effect=sqlite3.OperationalError("disk I/O error")):
            with self.assertRaises(sqlite3.OperationalError):
                backup.prepare([self.source], self.state)

    def test_exclusively_locked_database_is_left_to_restic(self):
        locked, normal = self.source / "Default/DIPS", self.source / "normal.sqlite"
        write_database(locked)
        write_database(normal)
        holder = subprocess.Popen([sys.executable, "-c", textwrap.dedent("""
            import sqlite3, sys, time
            database = sqlite3.connect(sys.argv[1], isolation_level=None)
            database.execute("PRAGMA locking_mode=EXCLUSIVE")
            database.execute("BEGIN EXCLUSIVE")
            database.execute("INSERT INTO events VALUES ('held')")
            print("locked", flush=True)
            time.sleep(60)
            """), str(locked)], stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), "locked")
        started = time.monotonic()
        with patch.object(backup, "SQLITE_BUSY_LIMIT_SECONDS", 1):
            _, manifest = backup.prepare([self.source], self.state)
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual([entry["source"] for entry in manifest["unsnapshotted_databases"]], [str(locked)])
        self.assertEqual([entry["source"] for entry in manifest["databases"]], [str(normal)])
        exclusions = (self.state / "exclusions.txt").read_text().splitlines()
        self.assertNotIn(str(locked), exclusions)
        self.assertIn(str(normal), exclusions)

    # Restic output and exit status

    def run_fake_restic(self, lines, exit_code):
        log, errors = io.StringIO(), io.StringIO()
        script = fake_restic(self.root, lines, exit_code)
        result = backup.run_restic_backup([str(script)], os.environ.copy(), log=log, errors=errors)
        return result, log.getvalue(), errors.getvalue()

    def test_exit_three_with_snapshot_is_completed_with_warnings(self):
        result, log, errors = self.run_fake_restic([restic_status(0.5), UNREADABLE, SUMMARY, EXIT_THREE], 3)
        self.assertEqual(result["snapshot_id"], "abc123")
        self.assertEqual(result["exit_code"], 3)
        self.assertEqual(result["warning_count"], 1)
        self.assertEqual(result["warning_sample"], ["/source/transcripts/live.jsonl"])
        self.assertIn("live.jsonl", errors)
        self.assertIn('"snapshot_id": "abc123"', log)

    def test_exit_three_without_snapshot_fails(self):
        with self.assertRaisesRegex(RuntimeError, "status 3 without reporting a snapshot.*live.jsonl"):
            self.run_fake_restic([UNREADABLE, EXIT_THREE], 3)
        empty = json.dumps({"message_type": "summary", "snapshot_id": ""})
        with self.assertRaisesRegex(RuntimeError, "status 3 without"):
            self.run_fake_restic([UNREADABLE, empty, EXIT_THREE], 3)

    def test_other_nonzero_exit_fails_even_with_snapshot(self):
        for code in (1, 10, 11, 12, 130):
            with self.subTest(code=code), self.assertRaisesRegex(RuntimeError, f"status {code}"):
                self.run_fake_restic([SUMMARY], code)

    def test_progress_records_are_throttled_and_errors_are_bounded(self):
        lines = [restic_status(index / 1000) for index in range(1000)]
        lines += [json.dumps({"message_type": "error", "error": {"message": "denied"}, "item": f"/f{index}"})
                  for index in range(50)]
        lines += ["plain diagnostic text", SUMMARY]
        result, log, errors = self.run_fake_restic(lines, 3)
        self.assertEqual(log.count("Restic progress"), 1)
        self.assertNotIn('"message_type":"status"', log)
        self.assertIn("plain diagnostic text", log)
        self.assertEqual(result["warning_count"], 50)
        self.assertEqual(len(result["warning_sample"]), backup.RESTIC_WARNING_SAMPLE)
        self.assertEqual(errors.count('"message_type": "error"') + errors.count('"message_type":"error"'),
                         backup.RESTIC_WARNING_SAMPLE)
        self.assertIn("50 errors", errors)
        self.assertLess(len(log) + len(errors), 6000)

    # Exclusions

    def test_exclusion_pattern_matches_like_restic(self):
        pattern = backup.ExclusionPattern(self.root, "state/providers/process-*", "test")
        self.assertTrue(pattern.matches(self.root / "state/providers/process-abc"))
        self.assertTrue(pattern.matches(self.root / "state/providers/process-abc/pytest/x.db"))
        self.assertFalse(pattern.matches(self.root / "state/providers/profile/conversations/a.db"))
        self.assertFalse(pattern.matches(self.root / "state/providers/nested/process-abc"))
        self.assertFalse(pattern.matches(self.root / "other/state/providers/process-abc"))
        dependencies = backup.ExclusionPattern(self.root / "app", "**/node_modules", "test")
        self.assertTrue(dependencies.matches(self.root / "app/node_modules/x.js"))
        self.assertTrue(dependencies.matches(self.root / "app/release/node_modules/x.js"))
        self.assertFalse(dependencies.matches(self.root / "app/node_modules_backup"))
        bracketed = backup.ExclusionPattern(Path("/a [b]"), "scratch", "test")
        self.assertEqual(bracketed.restic(), "/a \\[b\\]/scratch")
        self.assertTrue(bracketed.matches(Path("/a [b]/scratch/file")))

    def test_relative_patterns_are_validated(self):
        for pattern in ["verification/*-state", "verification/*-base.sqlite*", "cache/**/blobs"]:
            self.assertEqual(backup.validate_relative_pattern(pattern), pattern)
        for pattern in ["", "/absolute", "*", "**", "*/x", "../outside", "a//b", "a/./b", "a\\b", "a/[!x]", 3]:
            with self.subTest(pattern=pattern), self.assertRaises(ValueError):
                backup.validate_relative_pattern(pattern)

    def test_application_declarations_and_malformed_declarations(self):
        applications, state_home = self.root / "apps", self.root / "home/.local/state"
        for name, declaration in {
            "relay": '[exceptions]\nlauncher = "Native"\n[backup]\nexclude = ["verification/*-state"]\n',
            "broken": '[backup]\nexclude = ["*"]\n',
            "unparsable": '[backup\n',
            "plain": None,
        }.items():
            (applications / name).mkdir(parents=True)
            (state_home / name).mkdir(parents=True)
            if declaration:
                (applications / name / "application.toml").write_text(declaration)
        with patch.object(backup.Path, "home", return_value=self.root / "home"):
            patterns, problems = backup.exclusion_patterns(applications)
        restic = [pattern.restic() for pattern in patterns]
        self.assertIn(str(state_home / "relay") + "/verification/*-state", restic)
        self.assertIn(str(self.root / "home") + "/.local/state/agent-coord/providers/antigravity/process-*", restic)
        self.assertIn(str(state_home) + "/*/**/node_modules", restic)
        self.assertNotIn(str(state_home / "broken") + "/*", restic)
        self.assertEqual(len(problems), 2)
        self.assertTrue(all("Ignored backup exclusions" in problem for problem in problems))
        # The checker reads only [exceptions]; a [backup] table must not produce a warning.
        exceptions, problem = application_check.recorded_exceptions(applications / "relay")
        self.assertEqual((exceptions, problem), ({"launcher": "Native"}, None))

    def test_ephemeral_process_scratch_is_not_staged(self):
        home = self.root / "home"
        provider = home / ".local/state/agent-coord/providers/antigravity"
        write_database(provider / "process-d9fh08hr/pytest-of-walle/test0/state.db")
        write_database(provider / "process-axluxt_s/chrome-status-audit/Default/DIPS")
        write_database(provider / "profile/antigravity-acp/conversations/conversation.db")
        write_database(provider / "profile/antigravity-acp/conversation_summaries.db")
        with patch.object(backup.Path, "home", return_value=home):
            patterns, _ = backup.exclusion_patterns(self.root / "no-apps")
        _, manifest = backup.prepare([home / ".local/state/agent-coord"], self.state, patterns)
        staged = sorted(Path(entry["source"]).name for entry in manifest["databases"])
        self.assertEqual(staged, ["conversation.db", "conversation_summaries.db"])
        exclusions = (self.state / "exclusions.txt").read_text().splitlines()
        self.assertIn(str(provider) + "/process-*", exclusions)
        self.assertEqual(manifest["excluded_patterns"][0]["reason"], "ephemeral scratch")

    # Live record compatibility

    @unittest.skipUnless(shutil.which("restic"), "Restic is required for exit status verification")
    @unittest.skipIf(os.getuid() == 0, "root can read unreadable files")
    def test_unreadable_file_produces_completed_record_read_by_application_check(self):
        state = self.root / "backup-state"
        state.mkdir()
        (self.source / "notes.txt").write_text("readable")
        unreadable = self.source / "unreadable.jsonl"
        unreadable.write_text("private")
        unreadable.chmod(0)
        self.addCleanup(unreadable.chmod, 0o600)
        password = self.root / "password"
        password.write_text("test encryption password")
        (state / "config.json").write_text(json.dumps({
            "repository": str(self.root / "repository"), "password_file": str(password),
            "restic": shutil.which("restic"), "sources": [str(self.source)]}))
        output, errors = io.StringIO(), io.StringIO()
        with patch.object(backup, "state_roots", return_value=[]), \
                patch.object(sys, "argv", ["backup_agent_data.py", "--state", str(state)]), \
                patch.object(sys, "stdout", output), patch.object(sys, "stderr", errors):
            exit_status = backup.main()
        self.assertEqual(exit_status, 0, errors.getvalue())
        record = json.loads((state / "last-run.json").read_text())
        self.assertEqual(record["status"], "completed")
        self.assertEqual(record["restic_exit_code"], 3)
        self.assertRegex(record["snapshot_id"], "^[0-9a-f]{64}$")
        self.assertEqual(record["warnings"]["unreadable_source_files"]["sample"], [str(unreadable)])
        self.assertFalse((state / "sqlite").exists())
        self.assertIn("completed with warnings", errors.getvalue())
        with patch.object(application_check, "BACKUP_RECORD", state / "last-run.json"):
            self.assertEqual(application_check.MachineState._backup_sources(), {str(self.source)})

    @unittest.skipUnless(shutil.which("restic"), "Restic is required for exclusion verification")
    def test_real_restic_honors_the_same_exclusions(self):
        provider = self.source / "providers/antigravity"
        write_database(provider / "process-old/pytest-of-walle/state.db")
        (provider / "process-old/large.bin").write_bytes(b"scratch")
        write_database(provider / "profile/conversations/conversation.db")
        (self.source / "app/node_modules/package").mkdir(parents=True)
        (self.source / "app/node_modules/package/index.js").write_text("dependency")
        (self.source / "app/node_modules_notes.txt").write_text("kept")
        (self.source / "tests/verification-AbC123").mkdir(parents=True)
        (self.source / "tests/verification-AbC123/scratch.txt").write_text("scratch")
        (self.source / "tests/verification").mkdir()
        (self.source / "tests/verification/receipt.txt").write_text("kept")
        patterns = [backup.ExclusionPattern(self.source, "providers/antigravity/process-*", "test"),
                    backup.ExclusionPattern(self.source, "**/node_modules", "test"),
                    backup.ExclusionPattern(self.source, "tests/verification-??????", "test")]
        password = self.root / "password"
        password.write_text("test encryption password")
        config = {"repository": str(self.root / "repository"), "password_file": str(password),
                  "restic": shutil.which("restic"), "sources": [str(self.source)]}
        with patch.object(backup, "state_roots", return_value=[]), \
                patch.object(backup, "exclusion_patterns", return_value=(patterns, [])):
            manifest = backup.run(config, self.state)
        environment = backup.restic_environment(config, self.state)
        listing = subprocess.run([config["restic"], "ls", "--json", manifest["backup"]["snapshot_id"]],
                                 env=environment, check=True, capture_output=True, text=True).stdout
        paths = {json.loads(line).get("path") for line in listing.splitlines() if line.startswith("{")}
        self.assertNotIn(str(provider / "process-old"), paths)
        self.assertFalse(any("/process-old/" in path for path in paths if path))
        self.assertFalse(any("/node_modules/" in path for path in paths if path))
        self.assertIn(str(self.source / "app/node_modules_notes.txt"), paths)
        self.assertFalse(any("/verification-AbC123" in path for path in paths if path))
        self.assertIn(str(self.source / "tests/verification/receipt.txt"), paths)
        self.assertTrue(any(path.endswith("profile/conversations/conversation.db") for path in paths if path))
        self.assertEqual([Path(entry["source"]).name for entry in manifest["databases"]], ["conversation.db"])

    @unittest.skipUnless(shutil.which("restic"), "Restic is required for parent verification")
    def test_new_state_directory_keeps_the_previous_snapshot_as_parent(self):
        (self.source / "session.jsonl").write_text("transcript")
        application = self.root / "new-application"
        application.mkdir()
        (application / "record.json").write_text("{}")
        password = self.root / "password"
        password.write_text("test encryption password")
        config = {"repository": str(self.root / "repository"), "password_file": str(password),
                  "restic": shutil.which("restic"), "sources": [str(self.source)]}
        snapshot_ids = []
        for discovered in ([], [application]):
            with patch.object(backup, "state_roots", return_value=discovered), \
                    patch.object(backup, "exclusion_patterns", return_value=([], [])):
                snapshot_ids.append(backup.run(config, self.state)["backup"]["snapshot_id"])
        environment = backup.restic_environment(config, self.state)
        snapshots = json.loads(subprocess.check_output([config["restic"], "snapshots", "--json"], env=environment))
        second = next(item for item in snapshots if item["id"] == snapshot_ids[1])
        self.assertIn(str(application), second["paths"])
        self.assertEqual(second.get("parent"), snapshot_ids[0])
        self.assertGreaterEqual(second["summary"]["files_unmodified"], 1)

    def test_retention_preserves_unrelated_settings_and_toml_sections(self):
        home = self.root / "home"
        for name, text in {
            ".claude/settings.json": '{"hooks": {"Stop": [1]}, "cleanupPeriodDays": 30}',
            ".config/muse/settings.json": '{"schema_version": 1, "session_retention_days": 5}',
            ".gemini/settings.json": '{"security": {"auth": {}}, "general": {"sessionRetention": {"enabled": true}}}',
            ".codex/config.toml": 'model = "example"\n[history]\npersistence = "none"\nmax_bytes = 12\n[profiles.test]\nmodel = "other"\n',
        }.items():
            path = home / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        retention.configure(home, self.state)
        self.assertEqual(json.loads((home / ".claude/settings.json").read_text())["hooks"], {"Stop": [1]})
        self.assertEqual(json.loads((home / ".claude/settings.json").read_text())["cleanupPeriodDays"], 36500)
        self.assertNotIn("session_retention_days", json.loads((home / ".config/muse/settings.json").read_text()))
        self.assertFalse(json.loads((home / ".gemini/settings.json").read_text())["general"]["sessionRetention"]["enabled"])
        parsed = retention.tomllib.loads((home / ".codex/config.toml").read_text())
        self.assertEqual(parsed["history"], {"persistence": "save-all"})
        self.assertEqual(parsed["profiles"]["test"]["model"], "other")
        self.assertEqual(retention.configure(home, self.state), [])

    @unittest.skipUnless(shutil.which("restic"), "Restic is required for restore verification")
    @patch.object(backup, "state_roots", return_value=[])
    def test_real_restic_restore_and_previous_snapshot_survive_source_deletion(self, _roots):
        transcript = self.source / "session.jsonl"
        transcript.write_text('{"body":"original transcript"}\n')
        (self.source / ".hidden-blob").write_bytes(b"large tool result" * 1000)
        (self.source / "link").symlink_to(".hidden-blob")
        with closing(sqlite3.connect(self.source / "session.db")) as database:
            database.execute("CREATE TABLE events (body TEXT)")
            database.execute("INSERT INTO events VALUES ('saved event')")
            database.commit()
        password = self.root / "password"
        password.write_text("test encryption password")
        config = {"repository": str(self.root / "repository"), "password_file": str(password),
                  "restic": shutil.which("restic"), "sources": [str(self.source)]}
        backup.run(config, self.state)
        environment = backup.restic_environment(config, self.state)
        snapshots = json.loads(subprocess.check_output([config["restic"], "snapshots", "--json"], env=environment))
        first = snapshots[0]["id"]
        transcript.unlink()
        backup.run(config, self.state)
        target = self.root / "restore"
        subprocess.run([config["restic"], "restore", first, "--target", str(target)],
                       env=environment, check=True, capture_output=True)
        restored_source = target / self.source.relative_to("/")
        self.assertEqual((restored_source / "session.jsonl").read_text(), '{"body":"original transcript"}\n')
        self.assertTrue((restored_source / "link").is_symlink())
        self.assertEqual((restored_source / ".hidden-blob").read_bytes(), b"large tool result" * 1000)
        self.assertFalse((restored_source / "session.db").exists())
        restored_database = next((target / self.state.relative_to("/") / "sqlite").rglob("session.db"))
        with closing(sqlite3.connect(restored_database)) as database:
            self.assertEqual(database.execute("SELECT body FROM events").fetchone(), ("saved event",))
        subprocess.run([config["restic"], "check", "--read-data"], env=environment, check=True, capture_output=True)


if __name__ == "__main__":
    unittest.main()
