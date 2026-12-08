"""Exercise the browser pairing parser without a DOM or a live Ribbon Field instance."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node.js is required for the JavaScript unit tests")
class InlinePairingTests(unittest.TestCase):
    def evaluate(self, tokens=(), navigator=None):
        source = Path(__file__).resolve().parents[1] / "assets/asks.js"
        program = r"""
const fs = require('node:fs'), vm = require('node:vm');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const source = fs.readFileSync(input.source, 'utf8').replace('window.StatusAsks = {',
  'window.StatusAsks = {extractPairingToken, pairingDeviceName,');
const context = {window: {StatusControls: {}}, location: {hostname: 'status.ts.net', origin: 'https://status.ts.net'},
  navigator: input.navigator || {}, URL, URLSearchParams};
vm.runInNewContext(source, context);
const api = context.window.StatusAsks;
console.log(JSON.stringify({name: api.pairingDeviceName(), tokens: input.tokens.map(value => {
  try { return {token: api.extractPairingToken(value)}; } catch (error) { return {error: error.message}; }
})}));
"""
        result = subprocess.run(["node", "-e", program], input=json.dumps({"source": str(source), "tokens": tokens,
                                "navigator": navigator}), text=True, capture_output=True, check=True)
        return json.loads(result.stdout)

    def test_pairing_links_fragments_parameters_and_raw_tokens(self):
        token = "Abc_012-xyz"
        variants = [token, "  " + token + "  ", "#pair=" + token, "pair=" + token,
                    "https://status.ts.net/pair#pair=" + token,
                    "https://status.ts.net/pair?pair=" + token,
                    "https://status.ts.net/pair#other=value&pair=" + token,
                    "https://status.ts.net/pair#pair=Abc%5F012-xyz"]
        for value, result in zip(variants, self.evaluate(variants)["tokens"]):
            with self.subTest(value=value):
                self.assertEqual(result, {"token": token})

    def test_missing_ambiguous_foreign_and_malformed_tokens_are_refused(self):
        variants = ["", "#pair=", "pair=first&pair=second", "https://status.ts.net/pair", "invalid token",
                    "https://other.ts.net/pair#pair=secret", "https://status.ts.net/other#pair=secret",
                    "https://user:password@status.ts.net/pair#pair=secret", "#pair=%ZZ", "#pair=bad%0Atoken",
                    "https://status.ts.net/pair#pair=first&pair=second", "a" * 101]
        for value, result in zip(variants, self.evaluate(variants)["tokens"]):
            with self.subTest(value=value):
                self.assertIn("error", result)
                self.assertNotIn("secret", result["error"])

    def test_device_names_include_ipados_desktop_user_agent(self):
        variants = [({"platform": "iPhone"}, "Status on iPhone"),
                    ({"userAgent": "Mozilla iPad"}, "Status on iPad"),
                    ({"platform": "MacIntel", "maxTouchPoints": 5}, "Status on iPad"),
                    ({"platform": "MacIntel", "maxTouchPoints": 0}, "Status browser"),
                    ({"userAgent": "Android Mobile"}, "Status mobile"), ({}, "Status browser")]
        for navigator, expected in variants:
            with self.subTest(navigator=navigator):
                self.assertEqual(self.evaluate(navigator=navigator)["name"], expected)
