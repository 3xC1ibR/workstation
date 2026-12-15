"""Exercise the command at its UDP boundary without touching any real device."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import govee_control as control
import govee_lan as lan

FIRST = "01:02:03:04:05:06:07:08"
SECOND = "01:02:03:04:05:06:07:09"
THIRD = "01:02:03:04:05:06:07:10"


class SimulatedNetwork:
    def __init__(self):
        self.model = "H6008"
        self.hosts = {FIRST: "192.168.2.10", SECOND: "192.168.2.11", THIRD: "192.168.2.12"}
        self.states = {
            key: {"onOff": 1, "brightness": 25, "colorTemInKelvin": 3000} for key in self.hosts
        }
        self.queue = []
        self.writes = []
        self.ignore = set()
        self.silent = set()

    def settimeout(self, remaining):
        pass

    def respond(self, address, command, data):
        packet = json.dumps({"msg": {"cmd": command, "data": data}}).encode()
        self.queue.append((packet, (address, lan.DEVICE_PORT)))

    def recvfrom(self, size):
        if not self.queue:
            raise TimeoutError()
        return self.queue.pop(0)

    def sendto(self, packet, destination):
        message = json.loads(packet)["msg"]
        command, data = message["cmd"], message["data"]
        if command == "scan":
            assert destination == ("239.255.255.250", 4001)
            assert data == {"account_topic": "reserve"}
            for key, host in self.hosts.items():
                self.respond(host, "scan", {"ip": host, "device": key, "sku": self.model})
            return
        address, port = destination
        assert port == 4003
        identifier = next(key for key, host in self.hosts.items() if host == address)
        state = self.states[identifier]
        if command == "devStatus":
            if identifier not in self.silent:
                self.respond(address, command, state)
            return
        self.writes.append((identifier, command, data))
        if identifier in self.ignore:
            return
        if command == "turn":
            state["onOff"] = data["value"]
        elif command == "brightness":
            state["brightness"] = data["value"]
        elif command == "colorwc":
            state.update(data)
        else:
            raise AssertionError("Unexpected command")


class CommandTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.umask, os.umask(0o077))
        self.transport = SimulatedNetwork()
        self.network = lan.LocalNetwork(self.transport)
        self.enterContext(patch.object(control, "STATE", Path(directory.name)))
        self.enterContext(
            patch.object(control, "connection", lambda: contextlib.nullcontext(self.network))
        )
        self.enterContext(patch("time.sleep"))

    def invoke(self, *args, success=True):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = control.main(args)
        result = json.loads(output.getvalue())
        self.assertEqual(code, 0 if success else 1, result)
        return result

    def register_pair(self):
        self.invoke("register", FIRST, "desk", "--room", "study")
        self.invoke("register", SECOND, "shelf", "--room", "study")

    def test_discovery_is_read_only_and_filters_invalid_packets(self):
        self.transport.queue.append((b"invalid", ("192.168.2.20", 4003)))
        self.transport.respond(
            "192.168.2.20", "scan", {"ip": "192.168.2.21", "sku": "H6008", "device": FIRST}
        )
        self.assertEqual(self.invoke("discover")["responding"], 3)
        self.assertEqual(self.transport.writes, [])
        self.assertEqual(control.read_registry(), {})

    def test_conflicting_identities_stop_discovery(self):
        host = "192.168.2.14"
        self.transport.respond(host, "scan", {"ip": host, "sku": "H6008", "device": FIRST})
        self.assertIn("Conflicting", self.invoke("discover", success=False)["error"])

    def test_no_replies_and_invalid_input_are_logged_without_raw_arguments(self):
        self.transport.hosts.clear()
        self.assertEqual(self.invoke("discover", success=False)["responding"], 0)
        self.invoke("set", "desk", "--brightness", "private-input", success=False)
        log = (control.STATE / "failures.jsonl").read_text()
        self.assertNotIn("private-input", log)
        self.assertEqual(
            [json.loads(line)["operation"] for line in log.splitlines()], ["discover", "set"]
        )

    def test_floor_lamp_reports_only_reliable_fields(self):
        self.transport.model = "H6076"
        self.transport.states[FIRST].update(
            color={"r": 255, "g": 255, "b": 255}, colorTemInKelvin=0
        )
        for device in self.invoke("discover")["devices"]:
            self.assertEqual(device["state"], {"power": "on", "brightness": 25, "color": "unknown"})
        self.register_pair()
        result = self.invoke("set", "desk", "--brightness", "1")
        self.assertTrue(result["lights"]["desk"]["verified"])
        self.assertEqual(self.invoke("status")["lights"]["desk"]["state"]["brightness"], 1)
        self.assertEqual(self.invoke("status")["lights"]["shelf"]["state"]["color"], "unknown")

    def test_floor_lamp_does_not_skip_or_claim_matching_color(self):
        self.transport.model = "H6076"
        self.register_pair()
        for field, value in (("kelvin", "3000"), ("rgb", "FFFFFF")):
            self.transport.writes.clear()
            result = self.invoke("set", "desk", "--" + field, value, success=False)
            self.assertEqual(len(self.transport.writes), 1)
            self.assertEqual(self.transport.writes[0][1], "colorwc")
            self.assertFalse(result["lights"]["desk"]["verified"])
            self.assertEqual(result["lights"]["desk"]["unverified"], [field])

    def test_duplicate_names_are_rejected(self):
        self.register_pair()
        self.invoke("register", THIRD, "desk", success=False)
        self.assertEqual(len(control.read_registry()), 2)

    def test_room_and_all_use_only_registered_devices_after_address_change(self):
        self.register_pair()
        self.transport.hosts[FIRST] = "192.168.2.39"
        result = self.invoke("set", "@study", "desk", "--brightness", "40", "--kelvin", "2700")
        self.assertEqual(set(result["lights"]), {"desk", "shelf"})
        self.assertEqual(len(self.transport.writes), 4)
        for entry in result["lights"].values():
            self.assertTrue(entry["verified"])
            self.assertEqual(entry["state"], {"brightness": 40, "kelvin": 2700, "power": "on"})
        self.invoke("set", "all", "--power", "off")
        self.assertEqual(self.transport.states[THIRD]["onOff"], 1)
        self.assertEqual(self.invoke("status")["lights"]["desk"]["state"]["power"], "off")

    def test_dry_run_and_unchanged_state_do_not_send_changes(self):
        self.register_pair()
        self.invoke("set", "all", "--power", "off", "--dry-run")
        self.invoke("set", "desk", "--brightness", "25")
        self.assertFalse(self.transport.writes)

    def test_bad_targets_and_out_of_range_settings(self):
        self.register_pair()
        for args in (
            ["all", "desk", "--power", "on"],
            ["desk", "--brightness", "0"],
            ["desk", "--kelvin", "9001"],
            ["desk", "--rgb", "12XX45"],
            ["desk", "--power", "off", "--brightness", "12"],
            ["desk", "--rgb", "FF0000", "--kelvin", "2700"],
            ["desk", "unknown", "--power", "off"],
            ["@unknown", "--power", "off"],
        ):
            with self.subTest(args=args):
                self.invoke("set", *args, success=False)
        self.assertFalse(self.transport.writes)

    def test_off_light_needs_explicit_power_and_rgb_is_verified(self):
        self.register_pair()
        self.transport.states[FIRST]["onOff"] = 0
        self.invoke("set", "desk", "--rgb", "F01000", success=False)
        self.assertFalse(self.transport.writes)
        result = self.invoke("set", "desk", "--power", "on", "--rgb", "f01000")
        self.assertEqual(
            self.transport.writes[-1],
            (FIRST, "colorwc", {"color": {"r": 240, "g": 16, "b": 0}, "colorTemInKelvin": 0}),
        )
        self.assertEqual(result["lights"]["desk"]["state"]["rgb"], "F01000")

    def test_missing_or_silent_member_aborts_entire_write(self):
        self.register_pair()
        self.transport.silent.add(SECOND)
        self.invoke("set", "all", "--power", "off", success=False)
        del self.transport.hosts[SECOND]
        self.invoke("set", "@study", "--power", "off", success=False)
        self.assertFalse(self.transport.writes)

    def test_mismatch_is_reported_without_replaying_commands(self):
        self.register_pair()
        self.transport.ignore.add(SECOND)
        result = self.invoke("set", "all", "--power", "off", success=False)
        self.assertTrue(result["lights"]["desk"]["verified"])
        self.assertFalse(result["lights"]["shelf"]["verified"])
        self.assertEqual(len(self.transport.writes), 2)


if __name__ == "__main__":
    unittest.main()
