import base64
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

SCRIPT = Path(__file__).parents[1] / "scripts/filter_credential_output.py"
SPECIFICATION = importlib.util.spec_from_file_location("filter_credential_output", SCRIPT)
module = importlib.util.module_from_spec(SPECIFICATION)
SPECIFICATION.loader.exec_module(module)



def synthetic(label, length):
    """Return a repeatable random-looking value, so that no credential-shaped text is stored here."""
    text = base64.b64encode(hashlib.sha512(label.encode()).digest()).decode()
    return re.sub("[^A-Za-z0-9]", "0", text)[:length]


KEY = "apikey_" + synthetic("service", 45)
SIGNED = ".".join([base64.urlsafe_b64encode(part).decode().rstrip("=") for part in (b'{"alg":"HS256"}', b'{"sub":"public-claims"}')]
                  + [synthetic("signature", 43)])
PAYMENT = "sk" + "_live_" + "51" + synthetic("account", 14) + synthetic("payment", 32)
PASSWORD = "p!ss|w0rd?" + synthetic("password", 2)
FIELD_TOKEN, MAIL_KEY, SINGLE = (synthetic(label, 14) for label in ("field", "mail", "single"))


class FilterTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "secrets").mkdir()
        for name, text in {"service": KEY + "\n", "signed": SIGNED, "payment": PAYMENT,
                           "console": "username: someone-public\npassword: " + PASSWORD + "\n",
                           "service.pub": "ssh-ed25519 " + "A" * 40,
                           "settings.json": json.dumps({"key_id": "PUBLICIDENTIFIER01", "api_token": FIELD_TOKEN}),
                           }.items():
            (self.root / "secrets" / name).write_text(text)
        (self.root / "profile").write_text('export #UNUSED\nexport MAIL_API_KEY="' + MAIL_KEY + '"  # note\n'
                                           "export MAIL_KEY_FILE=/not/a/secret\nexport EDITOR=some-long-editor-name\n")
        (self.root / "single").write_text("SERVICE_TOKEN=" + SINGLE + "\n")
        self.values = module.load_values(str(self.root / "secrets"), (str(self.root / "profile"), str(self.root / "single")))

    def filtered(self, text):
        return module.Filter(self.values).text(text)

    def test_loads_credentials_and_leaves_public_fields(self):
        self.assertEqual(set(self.values), {KEY, SIGNED, PAYMENT, PASSWORD, FIELD_TOKEN, MAIL_KEY, SINGLE})

    def test_withholds_whole_values_and_keeps_surrounding_text(self):
        self.assertEqual(self.filtered(f"a={KEY}; b={PASSWORD}!"),
                         "a=[credential withheld: service]; b=[credential withheld: console:password]!")

    def test_withholds_a_truncated_value(self):
        # December 24: a masking expression that did not match, then a cut at 60 characters.
        for fragment in (KEY[:40], KEY[9:], KEY[13:13 + module.FRAGMENT]):
            with self.subTest(length=len(fragment)):
                self.assertNotIn(fragment, self.filtered("x " + fragment + " y"))

    def test_leaves_hashes_identifiers_and_public_parts(self):
        for text in ("9d7cf957" * 5, "acct_1" + PAYMENT[10:24], "pk_live_" + PAYMENT[8:24] + "OtherPublicTail0000",
                     SIGNED.rsplit(".", 1)[0], KEY[:12], "PUBLICIDENTIFIER01", "some-long-editor-name"):
            with self.subTest(text=text):
                self.assertEqual(self.filtered(text), text)

    def test_claude_output_keeps_its_shape(self):
        response = {"stdout": "v " + KEY, "stderr": "", "interrupted": False, "isImage": False}
        output, found = module.respond("claude", {"hook_event_name": "PostToolUse", "tool_response": response}, self.values)
        self.assertEqual(output["hookSpecificOutput"]["updatedToolOutput"],
                         {**response, "stdout": "v [credential withheld: service]"})
        self.assertEqual(found, {"service": 1})

    def test_codex_receives_the_filtered_output(self):
        output, _ = module.respond("codex", {"hook_event_name": "PostToolUse", "tool_response": "v " + KEY}, self.values)
        self.assertEqual(output["decision"], "block")
        self.assertTrue(output["reason"].endswith("\nv [credential withheld: service]"))

    def test_failed_command_is_reported_as_exposed(self):
        output, found = module.respond("claude", {"hook_event_name": "PostToolUseFailure", "error": KEY}, self.values)
        self.assertIsNone(output)
        self.assertEqual(found, {"service": 1})

    def test_log_and_failures_never_contain_a_value(self):
        log = self.root / "log/events.jsonl"
        event = {"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_response": KEY}
        with patch.object(module, "LOG_PATH", str(log)), patch.object(module, "load_values", return_value=self.values):
            for text in (json.dumps(event), KEY + " is not JSON"):
                with patch.object(module.sys, "stdin", io.StringIO(text)), redirect_stdout(io.StringIO()) as output:
                    module.main(["claude"])
                self.assertNotIn(KEY, output.getvalue())
        entries = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual([entry["outcome"] for entry in entries], ["withheld", "failed"])
        self.assertNotIn(KEY, log.read_text())

    def test_ordinary_output_produces_nothing(self):
        result = subprocess.run([sys.executable, "-I", "-S", str(SCRIPT), "claude"], capture_output=True, text=True,
                                input=json.dumps({"hook_event_name": "PostToolUse", "tool_response": {"stdout": "ok"}}))
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
