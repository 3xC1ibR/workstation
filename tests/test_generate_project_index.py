import importlib.util
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "generate_project_index.py"
spec = importlib.util.spec_from_file_location("generate_project_index", SCRIPT)
index = importlib.util.module_from_spec(spec)
sys.modules["generate_project_index"] = index
spec.loader.exec_module(index)

NOW = datetime(2026, 12, 13, 12, 0).astimezone()


def write(base: Path, relative: str, age_days: float = 0) -> None:
    path = base / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")
    moment = (NOW - timedelta(days=age_days)).timestamp()
    os.utime(path, (moment, moment))


class ApplicationStateActivityTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.home = Path(self.directory.name)

    def tearDown(self):
        self.directory.cleanup()

    def test_user_state_file_counts(self):
        write(self.home, "mandarin/learner_state.json", 1)
        activity = index.application_state_activity("mandarin", self.home)
        self.assertEqual((NOW - activity).days, 1)

    def test_missing_directory_is_none(self):
        self.assertIsNone(index.application_state_activity("absent", self.home))

    def test_background_files_do_not_count(self):
        for relative in (
            "app/service.log", "app/logs/editor.txt", "app/cache/tasks.json", "app/run.pid",
            "app/store.sqlite3-wal", "app/store.sqlite3-shm", "app/failures.sqlite3",
            "app/heartbeat.json", "app/verification/report.json", "app/workstreams.json.lock",
        ):
            write(self.home, relative, 0)
        self.assertIsNone(index.application_state_activity("app", self.home))

    def test_newest_user_file_wins_over_older_one(self):
        write(self.home, "app/old.json", 40)
        write(self.home, "app/new.json", 3)
        write(self.home, "app/service.log", 0)
        self.assertEqual((NOW - index.application_state_activity("app", self.home)).days, 3)


class UsageDescriptionTest(unittest.TestCase):
    def test_launcher_open_is_reported(self):
        self.assertEqual(index.describe_application_usage(True, "2026-12-04T10:00:00+00:00", None), ("2026-12-04", "none"))

    def test_direct_route_never_reports_never(self):
        launcher, state = index.describe_application_usage(True, None, NOW)
        self.assertEqual(launcher, "none recorded")
        self.assertEqual(state, "2026-12-13")
        self.assertNotIn("never", launcher)

    def test_no_interface_is_not_applicable(self):
        self.assertEqual(index.describe_application_usage(False, None, NOW), ("n/a", "2026-12-13"))


class DormancyTest(unittest.TestCase):
    def test_untracked_launcher_never_flags(self):
        self.assertFalse(index.is_dormancy_candidate(None, None, False, NOW))

    def test_recent_launcher_open_blocks(self):
        recent = (NOW - timedelta(days=5)).isoformat()
        self.assertFalse(index.is_dormancy_candidate(recent, None, True, NOW))

    def test_recent_state_blocks_direct_route_app(self):
        self.assertFalse(index.is_dormancy_candidate(None, NOW - timedelta(days=2), True, NOW))

    def test_truly_unused_flags(self):
        old = (NOW - timedelta(days=45)).isoformat()
        self.assertTrue(index.is_dormancy_candidate(old, NOW - timedelta(days=60), True, NOW))
        self.assertTrue(index.is_dormancy_candidate(None, None, True, NOW))

    def test_thirty_day_boundary(self):
        self.assertFalse(index.is_dormancy_candidate(None, NOW - timedelta(days=29), True, NOW))
        self.assertTrue(index.is_dormancy_candidate(None, NOW - timedelta(days=30), True, NOW))


if __name__ == "__main__":
    unittest.main()
