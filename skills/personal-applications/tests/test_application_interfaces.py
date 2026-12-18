import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from application_interfaces import read_interfaces


class InterfaceTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.app = self.home / "example"
        self.skill = self.app / "skills/example"
        self.skill.mkdir(parents=True)
        (self.skill / "SKILL.md").write_text("---\nname: example\n---\n")
        (self.app / "test.py").touch()
        self.manifest = dict(version=1, owner="example", standalone="./",
            components=dict(module="controls.js", example="example.html", elements=["example-toggle"]),
            actions=dict(state="state", submit="actions", operations={"pause":{"description":"Pause"}}),
            agent=dict(command="example", skill="skills/example/SKILL.md"),
            history=dict(read="history", cursor="after", maxDays=30, maxEvents=200),
            verification=["test.py"])

    def read(self, **changes):
        (self.app / "interfaces.json").write_text(json.dumps({**self.manifest, **changes}))
        return read_interfaces(self.app)

    def test_missing_declarations_and_invalid_history(self):
        for field in self.manifest:
            with self.subTest(field), self.assertRaises(ValueError):
                self.read(**{field: None})
        with self.assertRaises(ValueError):
            self.read(history=dict(read="history",cursor="after",maxDays=True,maxEvents=0))

    def test_files_must_belong_to_application(self):
        (self.home / "external").touch()
        (self.app / "link").symlink_to(self.home / "external")
        for entry in ["link", "../external", "missing"]:
            with self.assertRaises(ValueError):
                self.read(verification=[entry])

    def test_strict_installation(self):
        self.assertEqual(self.read(), self.manifest)
        with patch("pathlib.Path.home", return_value=self.home), patch("shutil.which", return_value=None) as which:
            with self.assertRaisesRegex(ValueError,"symlink"):
                read_interfaces(self.app,installed=True)
            link = self.home / ".agents/skills/example"
            link.parent.mkdir(parents=True)
            link.symlink_to(self.skill)
            with self.assertRaisesRegex(ValueError,"PATH"):
                read_interfaces(self.app,installed=True)
            which.return_value = "example"
            self.assertEqual(read_interfaces(self.app,installed=True), self.manifest)
