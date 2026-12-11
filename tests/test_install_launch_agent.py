"""LaunchAgent installation: the definition is validated, copied, reloaded and confirmed."""
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import install_launch_agent

LABEL = "com.example.job"


class InstallLaunchAgentTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.definitions, self.agents = self.root / "launchd", self.root / "LaunchAgents"
        self.definitions.mkdir()
        self.logs = self.root / "state/logs"
        self.define(LABEL)
        self.calls, self.loaded, self.bootstrap_failures = [], False, 0

    def define(self, name, label=None):
        definition = {"Label": label or name, "ProgramArguments": ["/usr/bin/true"],
                      "StandardOutPath": str(self.logs / "stdout.log"), "StandardErrorPath": str(self.logs / "stderr.log")}
        (self.definitions / f"{name}.plist").write_bytes(plistlib.dumps(definition))

    def launchctl(self, arguments, **options):
        self.calls.append(arguments[1:])
        status = 0
        if arguments[1] == "print":
            status = 0 if self.loaded else 113
        elif arguments[1] == "bootout":
            self.loaded = False
        elif arguments[1] == "bootstrap":
            if self.bootstrap_failures:
                self.bootstrap_failures -= 1
                status = 5
            else:
                self.loaded = True
        return subprocess.CompletedProcess(arguments, status, "", "Bootstrap failed: 5: Input/output error")

    def install(self, label=LABEL, **options):
        with patch("install_launch_agent.time.sleep"):
            return install_launch_agent.install(label, definitions=self.definitions, agents=self.agents, run=self.launchctl,
                                                uid=501, **options)

    def test_first_installation_copies_creates_log_directory_and_loads(self):
        destination = self.install()
        self.assertEqual(destination, self.agents / f"{LABEL}.plist")
        self.assertEqual(destination.read_bytes(), (self.definitions / f"{LABEL}.plist").read_bytes())
        self.assertTrue(self.logs.is_dir())
        self.assertEqual(self.calls, [["print", f"gui/501/{LABEL}"], ["bootstrap", "gui/501", str(destination)],
                                      ["print", f"gui/501/{LABEL}"]])
        self.assertEqual(list(self.agents.glob("*.pending")), [])

    def test_loaded_agent_is_unloaded_first_and_bootstrap_is_retried(self):
        self.loaded, self.bootstrap_failures = True, 2
        self.install(start=True)
        self.assertEqual([call[0] for call in self.calls],
                         ["print", "bootout", "bootstrap", "bootstrap", "bootstrap", "print", "kickstart"])
        self.assertEqual(self.calls[-1], ["kickstart", f"gui/501/{LABEL}"])

    def test_refuses_unknown_mislabelled_and_unloadable_definitions(self):
        self.define("com.example.other", label="com.example.different")
        for label in ("com.example.absent", "com.example.other", "../launchd/" + LABEL):
            with self.subTest(label=label), self.assertRaises(ValueError):
                self.install(label)
        self.assertFalse(self.agents.exists())
        self.bootstrap_failures = 99
        with self.assertRaises(RuntimeError):
            self.install()

    def test_repository_definitions_declare_their_own_file_names(self):
        for path in sorted(install_launch_agent.DEFINITIONS.glob("*.plist")):
            self.assertEqual(plistlib.loads(path.read_bytes())["Label"], path.stem)


if __name__ == "__main__":
    unittest.main()
