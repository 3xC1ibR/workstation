"""Verify admission against deterministic macOS observations."""
import contextlib
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_local_compute_headroom as gate

VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free: 3721.
Pages speculative: 6708.
Pages wired down: 393229.
Pages occupied by compressor: 352647.
"""


def sample(idle=960, wired=5 * gate.GIB, swap_used=1024, available=50, processes=""):
    return {"hid_idle_seconds": idle, "vm_stat": {"wired_bytes": wired},
            "swap": gate.parse_swap(f"total = 4096M used = {swap_used}M free = {4096-swap_used}M"),
            "memory_free_percent": available, "heavy_processes": gate.parse_processes(processes)}


class AdmissionTests(unittest.TestCase):
    def test_native_counter_formats(self):
        self.assertEqual(gate.parse_vm_stat(VM_STAT), {
            "free_bytes": 3721 * 16384, "speculative_bytes": 6708 * 16384,
            "wired_bytes": 393229 * 16384, "compressor_bytes": 352647 * 16384})
        swap = gate.parse_swap("vm.swapusage: total = 16384.00M  used = 15518.81M  free = 865.19M  (encrypted)")
        self.assertAlmostEqual(swap["used_percent"], 94.7193, places=3)
        self.assertEqual(gate.parse_idle('    "HIDIdleTime" = 900500000000'), 900.5)
        self.assertEqual(gate.parse_memory_pressure("System-wide memory free percentage: 26%"), 26)
        self.assertEqual(gate.parse_swap("total = 0.00M  used = 0.00M  free = 0.00M")["used_percent"], 0)

    def test_incident_defers_with_or_without_interactive_override(self):
        metrics = sample(idle=15, wired=10 * gate.GIB, swap_used=4014, available=5)
        result = gate.evaluate("metal-inference", metrics)
        self.assertFalse(result["admitted"])
        self.assertEqual(result["reasons"], ["interactive_activity", "wired_memory_limit", "memory_pressure", "swap_pressure"])
        self.assertEqual(result["recommended_action"], gate.DEFER_ACTION)
        self.assertFalse(gate.evaluate("metal-inference", metrics, allow_interactive=True)["admitted"])

    def test_idle_rule_and_zero_swap(self):
        metrics = sample(idle=899)
        self.assertFalse(gate.evaluate("metal-inference", metrics)["admitted"])
        self.assertTrue(gate.evaluate("metal-inference", metrics, allow_interactive=True)["admitted"])
        metrics["swap"] = gate.parse_swap("total = 0.00M used = 0.00M free = 0.00M")
        metrics["hid_idle_seconds"] = 900
        self.assertTrue(gate.evaluate("metal-inference", metrics)["admitted"])
        self.assertTrue(gate.evaluate("browser-suite", sample(idle=0))["admitted"])

    def test_process_inventory_and_conflicts(self):
        commands = """ 10 /prefix/llama-server -ngl 99
 11 /prefix/python3 -m mlx_lm.server
 12 /prefix/swiftc -emit-module
 13 /prefix/chrome-headless-shell --headless
 14 node /prefix/bin/playwright test
 15 /bin/zsh -c check a command mentioning llama-server
"""
        self.assertEqual(gate.parse_processes(commands),
                         {"metal-inference": [10, 11], "browser-suite": [13, 14], "heavy-build": [12]})
        self.assertEqual(gate.evaluate("browser-suite", sample(processes=commands))["reason"], "heavy_workload_running")
        self.assertEqual(gate.evaluate("heavy-build", sample(processes="12 /prefix/swiftc"))["reason"], "heavy_workload_running")

    def test_missing_required_probe_fails_closed(self):
        def run(command):
            output = {"vm_stat": VM_STAT, "sysctl": "total = 4096M used = 0M free = 4096M",
                      "ps": "", "memory_pressure": "System-wide memory free percentage: 50%"}
            if Path(command[0]).name == "ioreg":
                raise subprocess.TimeoutExpired(command, 3)
            return output[Path(command[0]).name]
        metrics, errors = gate.measure(run, Path("/nonexistent-cache"))
        result = gate.evaluate("metal-inference", metrics, errors=errors)
        self.assertEqual(result["unavailable_measurements"], ["hid_idle_seconds"])
        self.assertEqual(result["reason"], "required_measurement_unavailable")
        self.assertTrue(gate.evaluate("heavy-build", metrics, errors=errors)["admitted"])

    def test_watcher_cache_uses_sample_age_and_preserves_privacy(self):
        moment = datetime(2026, 12, 11, 8, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_text(json.dumps({"remote_cache": {
                "sampled_at": moment.timestamp() - 60,
                "entry": {"project_name": "sleep", "description": "private note"},
            }}))
            state = gate.read_sleep_cache(path, moment)
            self.assertEqual(state["state"], "sleep")
            self.assertNotIn("private", str(state))
            self.assertIsNone(gate.read_sleep_cache(path, moment.replace(hour=9)))

    def test_wait_backoff_and_return_codes(self):
        elapsed, sleeps = [0], []
        def pause(duration):
            sleeps.append(duration)
            elapsed[0] += duration
        def collect(**unused):
            return sample(idle=900 if elapsed[0] >= 7 else 0), []
        result = gate.await_admission("metal-inference", gate.PROFILES["metal-inference"], False, None,
                                      10, collect=collect, clock=lambda: elapsed[0], pause=pause)
        self.assertTrue(result["admitted"])
        self.assertEqual(sleeps, [1, 2, 4])
        for admitted, expected in ((True, 0), (False, 75)):
            with patch.object(gate, "await_admission", return_value={"admitted": admitted}), contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(gate.main(["--profile", "metal-inference"]), expected)
                self.assertEqual(json.loads(output.getvalue()), {"admitted": admitted})
