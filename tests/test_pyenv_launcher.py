"""Compare the compiled launcher with pyenv itself, in a temporary pyenv root."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOL = Path(__file__).resolve().parents[1] / "tools" / "pyenv_launcher"
sys.path.insert(0, str(TOOL))
import install  # noqa: E402

PYENV = Path("/opt/homebrew/opt/pyenv/bin/pyenv")
REPORT = """#!{python} -IS
import json, os, sys
keys = ("PYENV_ROOT", "PYENV_DIR", "PYENV_VERSION", "PATH")
print(json.dumps([{label!r}, sys.argv, {{k: os.environ.get(k) for k in keys}}, sys.stdin.read()]))
sys.exit(7)
"""


@unittest.skipUnless(PYENV.exists(), "pyenv is not installed")
class LauncherTest(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.base = Path(temporary.name).resolve()
        cls.root = cls.base / "root"
        cls.system = cls.base / "system"
        for version in ("3.10.4", "3.12.7", "3.12.10", "3.13.1", "3.13.2rc1", "3.9.1"):
            cls.program(cls.root / "versions" / version / "bin" / "python3", version)
            cls.program(cls.root / "versions" / version / "bin" / "pip", version)
        cls.program(cls.system / "python3", "system")
        install.rehash(cls.root, PYENV)
        cls.scripts = cls.base / "scripts"
        cls.scripts.mkdir()
        (cls.scripts / "python3").write_bytes((cls.root / "shims" / "python3").read_bytes())
        (cls.scripts / "python3").chmod(0o755)
        install.install(cls.root, PYENV)

    @staticmethod
    def program(path, label):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(REPORT.format(python=os.path.realpath(sys.executable), label=label))
        path.chmod(0o755)

    def call(self, command, directory, extra, arguments=("-c", "a b", "", "*")):
        environment = {
            "HOME": str(self.base), "PWD": str(directory),
            "PATH": f"{self.root}/shims:{self.system}:/opt/homebrew/bin:/usr/bin:/bin", **extra,
        }
        result = subprocess.run([str(command), *arguments], cwd=directory, env=environment,
                                input="text", capture_output=True, text=True)
        try:
            label, values, variables, text = json.loads(result.stdout)
        except ValueError:
            return result.returncode, result.stdout, result.stderr
        # pyenv also puts the directories of its own subcommands on PATH; the launcher does not.
        variables["PATH"] = ":".join(p for p in variables["PATH"].split(":") if "/pyenv/" not in p)
        return result.returncode, label, values, variables, text, result.stderr

    def directory(self, name, version=None):
        path = self.base / "work" / name
        path.mkdir(parents=True, exist_ok=True)
        if version is not None:
            (path / ".python-version").write_text(version)
        return path

    def test_same_choice_as_pyenv(self):
        plain = self.directory("plain")
        parent = self.directory("parent", "3.10.4\n")
        child = self.directory("parent/child/deeper")
        linked = self.base / "work" / "linked"
        linked.symlink_to(child)
        cases = {
            "system": (plain, {}, "system"),
            "exact version file": (parent, {}, "3.10.4"),
            "version file in a parent": (child, {}, "3.10.4"),
            "through a symbolic link": (linked, {}, "system"),
            "wrong PWD": (child, {"PWD": "/usr"}, "3.10.4"),
            "prefix, numeric order": (self.directory("prefix", "3.12"), {}, "3.12.10"),
            "prefix without final newline": (self.directory("prefix9", "3.9"), {}, "3.9.1"),
            "prefix beside a pre-release": (self.directory("release", "3.13\n"), {}, "3.13.1"),
            "not installed": (self.directory("absent", "3.11\n"), {}, "system"),
            "several versions": (self.directory("several", "3.9.1\n3.10.4\n"), {}, "3.9.1"),
            "comment and spaces": (self.directory("comment", "# note\n 3.9.1 \r\n"), {}, "3.9.1"),
            "empty file": (self.directory("empty", ""), {}, "system"),
            "unsafe name": (self.directory("unsafe", "../../system\n"), {}, "system"),
            "prefixed name": (self.directory("prefixed", "python-3.9.1\n"), {}, "3.9.1"),
            "major only": (self.directory("major", "3\n"), {}, None),
            "PYENV_VERSION": (parent, {"PYENV_VERSION": "3.9.1"}, "3.9.1"),
            "PYENV_VERSION prefix": (parent, {"PYENV_VERSION": "3.12"}, "3.12.10"),
            "PYENV_VERSION system": (parent, {"PYENV_VERSION": "system"}, "system"),
            "PYENV_VERSION empty": (parent, {"PYENV_VERSION": ""}, "3.10.4"),
            "PYENV_VERSION list": (plain, {"PYENV_VERSION": "3.11:3.9.1"}, "3.9.1"),
            "PYENV_DIR": (plain, {"PYENV_DIR": str(child)}, "3.10.4"),
            "PYENV_DIR without a file": (parent, {"PYENV_DIR": str(plain)}, "3.10.4"),
            "PYENV_DIR missing": (parent, {"PYENV_DIR": "/nonexistent"}, None),
            "relative PATH entry": (plain, {"PATH": f"{self.root}/shims:.:{self.system}:/opt/homebrew/bin:/usr/bin:/bin"}, "system"),
        }

        def compare(item):
            directory, extra, _ = item[1]
            return [self.call(c / "python3", directory, extra) for c in (self.scripts, self.root / "shims")]

        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(compare, cases.items()))
        for (name, (_, _, label)), (expected, actual) in zip(cases.items(), results):
            with self.subTest(name):
                self.assertEqual(expected, actual)
                if label:
                    self.assertEqual(label, actual[1])

    def test_default_version_file(self):
        directory = self.directory("default")
        version = self.root / "version"
        version.write_text("3.9.1\n")
        self.addCleanup(version.unlink)
        self.assertEqual(self.call(self.scripts / "python3", directory, {}),
                         self.call(self.root / "shims" / "python3", directory, {}))

    def test_plain_choices_do_not_start_pyenv(self):
        with tempfile.TemporaryDirectory() as name:
            launcher = Path(name) / "python3"
            install.build(self.root, "/nonexistent/pyenv", launcher)
            for version, label in ((None, "system"), ("3.12\n", "3.12.10"), ("3.10.4\n", "3.10.4")):
                with self.subTest(label):
                    result = self.call(launcher, self.directory(f"direct-{label}", version), {})
                    self.assertEqual((7, label), result[:2])
            result = self.call(launcher, self.directory("direct-fallback", "3.11\n"), {})
            self.assertEqual(127, result[0])
            self.assertIn("cannot start /nonexistent/pyenv", result[2])

    def test_rehash_keeps_and_restores_the_launcher(self):
        shims = self.root / "shims"
        self.assertEqual([], install.outdated(self.root))
        self.assertTrue((shims / "pip").read_bytes().startswith(b"#!"))
        install.rehash(self.root, PYENV)
        self.assertEqual([], install.outdated(self.root))
        # An upgrade of pyenv changes its shim text, and the next rehash then removes every shim.
        for name in ("pip", "python3"):
            (shims / name).write_text("#!/bin/sh\n# older shim\n")
        install.rehash(self.root, PYENV)
        self.assertEqual([], install.outdated(self.root))
        self.assertIn(b"exec", (shims / "pip").read_bytes())

    def test_remove_restores_the_scripts(self):
        install.remove(self.root, PYENV)
        try:
            self.assertEqual((self.scripts / "python3").read_bytes(), (self.root / "shims" / "python3").read_bytes())
        finally:
            install.install(self.root, PYENV)


if __name__ == "__main__":
    unittest.main()
