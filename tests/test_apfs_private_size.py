"""Tree measurement: unshared and allocated bytes, links, exclusions, deadlines, and container space."""
import contextlib
import io
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import apfs_private_size
from apfs_private_size import PrivateSizeReader, container_space, measure_tree


class FixedReader:
    """Reports a chosen unshared size for every file."""
    def __init__(self, value):
        self.value, self.paths = value, []

    def read(self, path):
        self.paths.append(path)
        return self.value


def write(path, size=8192):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


class MeasureTreeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()

    def test_sums_allocated_and_unshared_bytes_over_nested_directories(self):
        first, second = write(self.root / "tree/a.bin"), write(self.root / "tree/deep/er/b.bin", 20000)
        allocated = sum(path.stat().st_blocks * 512 for path in (first, second))
        measurement = measure_tree(self.root / "tree", reader=FixedReader(4096))
        self.assertEqual(measurement.allocated_bytes, allocated)
        self.assertEqual(measurement.private_bytes, 8192)
        self.assertEqual((measurement.files, measurement.unknown_bytes, measurement.partial), (2, 0, False))
        self.assertGreaterEqual(measurement.newest_change, second.stat().st_mtime)

    def test_unshared_size_never_exceeds_allocated_and_unknown_counts_as_allocated(self):
        path = write(self.root / "tree/a.bin")
        allocated = path.stat().st_blocks * 512
        self.assertEqual(measure_tree(self.root / "tree", reader=FixedReader(10 ** 12)).private_bytes, allocated)
        unknown = measure_tree(self.root / "tree", reader=FixedReader(None))
        self.assertEqual((unknown.private_bytes, unknown.unknown_bytes), (allocated, allocated))

    def test_single_file_root_is_measured(self):
        path = write(self.root / "a.bin")
        measurement = measure_tree(path, reader=FixedReader(1))
        self.assertEqual((measurement.files, measurement.private_bytes), (1, 1))

    def test_hard_link_is_counted_once_and_symbolic_link_is_not_followed(self):
        outside = write(self.root / "outside/large.bin", 500000)
        original = write(self.root / "tree/a.bin")
        os.link(original, self.root / "tree/second-name.bin")
        os.symlink(outside.parent, self.root / "tree/link-to-directory")
        os.symlink(outside, self.root / "tree/link-to-file")
        measurement = measure_tree(self.root / "tree", reader=FixedReader(None))
        self.assertEqual(measurement.files, 1)
        self.assertEqual(measurement.allocated_bytes, original.stat().st_blocks * 512)

    @unittest.skipUnless(sys.platform == "darwin", "APFS clones")
    def test_blocks_shared_by_clones_are_counted_once_across_trees(self):
        original = self.root / "first/a.bin"
        original.parent.mkdir()
        original.write_bytes(os.urandom(4 * 1024 * 1024))
        (self.root / "second").mkdir()
        if subprocess.run(["/bin/cp", "-c", original, self.root / "second/b.bin"], capture_output=True).returncode:
            self.skipTest("the temporary directory is not on APFS")
        with open(original, "rb") as handle:
            os.fsync(handle.fileno())
        shared, reader = {}, PrivateSizeReader()
        trees = [measure_tree(self.root / name, reader=reader, shared_extents=shared) for name in ("first", "second")]
        self.assertEqual(sum(tree.private_bytes for tree in trees), 0)
        self.assertEqual(sum(shared.values()), original.stat().st_blocks * 512)

    def test_pipe_is_reported_as_a_special_file(self):
        write(self.root / "tree/a.bin")
        os.mkfifo(self.root / "tree/pipe")
        self.assertEqual(measure_tree(self.root / "tree", reader=FixedReader(0)).special_files, 1)

    def test_excluded_directory_is_never_opened(self):
        write(self.root / "tree/kept/a.bin")
        write(self.root / "tree/Group Containers/secret.bin")
        opened, scandir = [], os.scandir

        def recording(path):
            opened.append(os.fspath(path))
            return scandir(path)
        with patch("apfs_private_size.os.scandir", side_effect=recording):
            reader = FixedReader(0)
            measurement = measure_tree(self.root / "tree", reader=reader,
                                       excluded=lambda directory: directory.endswith("Group Containers"))
        self.assertEqual(measurement.files, 1)
        self.assertFalse([path for path in opened + reader.paths if "Group Containers" in path])

    def test_deadline_stops_the_walk_and_marks_it_partial(self):
        for number in range(5):
            write(self.root / f"tree/d{number}/a.bin")
        ticks = iter(range(100))
        measurement = measure_tree(self.root / "tree", reader=FixedReader(0), deadline=2, clock=lambda: next(ticks))
        self.assertTrue(measurement.partial)
        self.assertLess(measurement.files, 5)

    def test_absent_root_is_partial_and_empty(self):
        measurement = measure_tree(self.root / "absent")
        self.assertEqual((measurement.partial, measurement.files, measurement.allocated_bytes), (True, 0, 0))

    @unittest.skipUnless(sys.platform == "darwin", "getattrlist unshared size is an APFS facility")
    def test_apfs_clone_shares_its_blocks(self):
        original, clone = self.root / "original.bin", self.root / "clone.bin"
        with open(original, "wb") as handle:
            handle.write(os.urandom(4 * 1024 * 1024))
            handle.flush()
            os.fsync(handle.fileno())
        reader = PrivateSizeReader()
        if reader.read(original) is None:
            self.skipTest("this volume does not report unshared size")
        alone = measure_tree(original, reader=reader)
        self.assertEqual((alone.unknown_bytes, alone.private_bytes), (0, alone.allocated_bytes))
        if subprocess.run(["cp", "-c", original, clone], capture_output=True).returncode != 0:
            self.skipTest("this volume does not clone files")
        os.sync()
        shared = measure_tree(self.root, reader=reader)
        # du counts both names; deleting both frees the blocks once, and deleting either frees nothing.
        self.assertEqual(shared.allocated_bytes, 2 * alone.allocated_bytes)
        self.assertLess(shared.private_bytes, alone.allocated_bytes)


class ContainerSpaceTests(unittest.TestCase):
    def information(self, **values):
        return subprocess.CompletedProcess([], 0, plistlib.dumps(values), b"")

    def test_reads_container_size_and_free_space_from_diskutil(self):
        calls = []

        def run(arguments, **options):
            calls.append(arguments)
            return self.information(APFSContainerSize=494384795648, APFSContainerFree=106986688512)
        self.assertEqual(container_space("/", run), (494384795648, 106986688512, "diskutil"))
        self.assertEqual(calls, [["/usr/sbin/diskutil", "info", "-plist", "/"]])

    def test_falls_back_to_statvfs_when_diskutil_fails_or_reports_nonsense(self):
        failures = [lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()),
                    lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("diskutil", 30)),
                    lambda *a, **k: subprocess.CompletedProcess([], 0, b"not a property list", b""),
                    lambda *a, **k: self.information(APFSContainerSize=100),
                    lambda *a, **k: self.information(APFSContainerSize=100, APFSContainerFree=200),
                    lambda *a, **k: self.information(APFSContainerSize="100", APFSContainerFree=1)]
        for run in failures:
            with self.subTest(run=run):
                total, free, source = container_space("/", run)
                self.assertEqual(source, "statvfs")
                self.assertTrue(0 <= free <= total and total > 0)


class CommandTests(unittest.TestCase):
    def test_prints_one_json_object_keyed_by_path(self):
        with tempfile.TemporaryDirectory() as directory:
            write(Path(directory) / "a.bin")
            output = io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(apfs_private_size.main([directory]), 0)
            report = json.loads(output.getvalue())
        self.assertEqual(report[directory]["files"], 1)
        self.assertGreater(report[directory]["allocated_bytes"], 0)


if __name__ == "__main__":
    unittest.main()
