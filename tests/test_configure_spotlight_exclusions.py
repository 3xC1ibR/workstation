import platform
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import configure_spotlight_exclusions as spotlight  # noqa: E402


class FakeSpotlightBackend:
    def __init__(self, initial=(), fail_paths=(), drop_writes=False):
        self.exclusions = set(initial)
        self.fail_paths = set(fail_paths)
        self.drop_writes = drop_writes
        self.calls = []

    def list_exclusions(self):
        return sorted(self.exclusions)

    def set_exclusion(self, path, exclude=True):
        self.calls.append((path, exclude))
        if path in self.fail_paths:
            return -50
        if not self.drop_writes:
            if exclude:
                self.exclusions.add(path)
            else:
                self.exclusions.discard(path)
        return 0


class ConfigureSpotlightExclusionsTests(unittest.TestCase):
    def test_discovers_existing_directories_and_skips_symlinks_and_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            opt = root / "opt"
            for rel in (
                ".claude",
                ".codex",
                ".local",
                ".local/state",
                ".cache",
                ".ramble-shadow-20261101",
                "zellij-recovery-2026-10-04",
                "Library/Caches",
                "Library/Developer",
                "Applications",
                "Documents",
            ):
                (home / rel).mkdir(parents=True, exist_ok=True)
            (opt / "projects").mkdir(parents=True)
            (home / ".kimi").symlink_to(home / ".claude")

            existing, _ = spotlight.discover_target_directories(home=home, opt_root=opt)
            names = {str(p.relative_to(root)) for p in existing}

            self.assertIn("opt/projects", names)
            self.assertIn("home/.claude", names)
            self.assertIn("home/.codex", names)
            self.assertIn("home/.local", names)
            self.assertNotIn("home/.local/state", names)
            self.assertIn("home/.ramble-shadow-20261101", names)
            self.assertIn("home/zellij-recovery-2026-10-04", names)
            self.assertIn("home/Library/Caches", names)
            self.assertIn("home/Library/Developer", names)
            self.assertNotIn("home/.kimi", names)
            self.assertNotIn("home/Applications", names)
            self.assertNotIn("home/Documents", names)

    def test_refuses_protected_paths_and_enclosing_ancestors(self):
        home = Path("/Users/example")
        for forbidden in (
            Path("/"),
            Path("/Applications"),
            Path("/Users"),
            home,
            home / "Applications",
            home / "Desktop",
            home / "Documents",
            home / "Downloads",
            home / "writing",
            home / "Library",
            home / "Library/Application Support",
            home / "Library/Metadata",
        ):
            with self.assertRaises(ValueError):
                spotlight.validate_candidate_path(forbidden, home)

    def test_dry_run_apply_and_verify_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            opt = root / "opt"
            (home / ".claude").mkdir(parents=True)
            (home / ".codex").mkdir(parents=True)
            (opt / "projects").mkdir(parents=True)

            backend = FakeSpotlightBackend(initial=[str(opt / "projects")])

            preview = spotlight.configure_exclusions(
                apply=False, home=home, opt_root=opt, backend=backend
            )
            self.assertEqual(preview["mode"], "dry-run")
            self.assertEqual(preview["target_count"], 3)
            self.assertEqual(preview["already_excluded_count"], 1)
            self.assertEqual(preview["missing_exclusion_count"], 2)
            self.assertEqual(backend.calls, [])

            applied = spotlight.configure_exclusions(
                apply=True, home=home, opt_root=opt, backend=backend
            )
            self.assertEqual(applied["mode"], "apply")
            self.assertEqual(applied["added_count"], 2)
            self.assertEqual(applied["missing_exclusion_count"], 0)
            self.assertEqual(applied["errors"], [])

            second = spotlight.configure_exclusions(
                apply=True, home=home, opt_root=opt, backend=backend
            )
            self.assertEqual(second["added_count"], 0)
            self.assertEqual(second["already_excluded_count"], 3)

    def test_apply_surfaces_os_status_and_verification_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            opt = root / "opt"
            claude_dir = home / ".claude"
            claude_dir.mkdir(parents=True)

            failing = FakeSpotlightBackend(fail_paths=[str(claude_dir)])
            res = spotlight.configure_exclusions(
                apply=True, home=home, opt_root=opt, backend=failing
            )
            self.assertEqual(len(res["errors"]), 1)
            self.assertEqual(res["errors"][0]["os_status"], -50)

            dropped = FakeSpotlightBackend(drop_writes=True)
            res2 = spotlight.configure_exclusions(
                apply=True, home=home, opt_root=opt, backend=dropped
            )
            self.assertEqual(len(res2["errors"]), 1)
            self.assertEqual(res2["errors"][0]["error"], "not_present_after_apply")

    @unittest.skipUnless(platform.system() == "Darwin", "macOS Metadata.framework required")
    def test_macos_coreservices_backend_reads_exclusion_list(self):
        backend = spotlight.CoreServicesSpotlightBackend()
        exclusions = backend.list_exclusions()
        self.assertIsInstance(exclusions, list)


if __name__ == "__main__":
    unittest.main()
