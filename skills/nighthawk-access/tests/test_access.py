import contextlib
import io
import json
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import nighthawk_access as access
import router_access as transport
from router_access import AccessError, parse_policy

ADDRESS = "02:00:00:00:00:01"
DEVICE = {"mac": ADDRESS, "name": "TEST", "peer": "test-peer", "verified": True}
ONLINE = {"enabled": True, "connected": True, "rule": "Allowed", "name": "TEST", "ip": "192.0.2.10"}


def table(connected="", offline="", connected_count=0, offline_count=0):
    return (f'var enable_block_device="1";var access_control_device_num={connected_count};'
            f'var allowed_no_connect_num={offline_count};var blocked_no_connect_num=0;' + connected + offline)


class RouterTests(unittest.TestCase):
    def test_offline_record_is_distinct_from_attachment(self):
        data = table(offline=f'var allowed_no_connect0="FONE {ADDRESS} Wireless";', offline_count=1)
        record = parse_policy(data, ADDRESS)
        self.assertEqual(("FONE", False, None, "Allowed"), tuple(record[k] for k in ("name", "connected", "ip", "rule")))
        with mock.patch.object(access.subprocess, "run") as network:
            self.assertFalse(access.identify("fone", DEVICE, record))
            network.assert_not_called()

    def test_incomplete_list_rejected(self):
        with self.assertRaises(AccessError):
            parse_policy(table(offline_count=1), ADDRESS)

    def test_connected_row_with_nonsequential_or_duplicate_id_is_rejected(self):
        row = f'var access_control_device5="Allowed*192.0.2.10*{ADDRESS}*x";var access_control_device_name5="TEST";'
        with self.assertRaises(AccessError):
            parse_policy(table(connected=row, connected_count=1), ADDRESS)

    def test_device_writer_addresses_only_selected_device(self):
        response = b"<Envelope><ResponseCode>0</ResponseCode></Envelope>"
        client = mock.Mock(cookie=None)
        client.opener.open.side_effect = lambda *args, **kwargs: io.BytesIO(response)
        with mock.patch.object(transport.soap, "ReadOnlyRouter", return_value=client), mock.patch.object(transport.time, "sleep"):
            transport.change_rule(DEVICE, "Block")
        client.authenticate.assert_called_once()
        actions = []
        for call in client.opener.open.call_args_list:
            root = ET.fromstring(call.args[0].data)
            method = list(root.find("{*}Body"))[0]
            actions.append((method.tag.split("}")[-1], {child.tag: child.text for child in method}))
        self.assertEqual(["ConfigurationStarted", "SetBlockDeviceByMAC", "ConfigurationFinished"],
                         [name for name, fields in actions])
        self.assertEqual({"NewMACAddress": ADDRESS, "NewAllowOrBlock": "Block"}, actions[1][1])

    def test_unacknowledged_allow_keeps_recovery_active(self):
        with mock.patch.object(access, "change_rule", side_effect=TimeoutError), mock.patch.object(access, "audit"), mock.patch.object(access, "read_policy", return_value=ONLINE):
            with self.assertRaises(AccessError):
                access.apply_and_verify(DEVICE, "Allow")


class PauseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pending = self.root / "pending"
        self.pending.mkdir()
        options = {"PENDING": self.pending, "STATE": self.root, "DEVICES": self.root / "devices.json", "SHARED_STATE": self.root / "previous"}
        patcher = mock.patch.multiple(access, **options)
        patcher.start()
        self.addCleanup(patcher.stop)
        access.save(access.DEVICES, {"ipad": DEVICE, "fone": DEVICE})
        for name in ("install_recovery", "audit", "boot_id"):
            patcher = mock.patch.object(access, name, return_value="boot")
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_pause_and_restore_change_only_registered_target(self):
        def apply(device, rule):
            self.assertEqual(ADDRESS, device["mac"])
            self.assertTrue((self.pending / "ipad.json").exists())
            return {**ONLINE, "rule": "Blocked" if rule == "Block" else "Allowed"}
        with mock.patch.object(access, "read_policy", return_value=ONLINE), mock.patch.object(access, "apply_and_verify", side_effect=apply) as change:
            self.assertEqual("Blocked", access.pause("ipad", 2)["rule"])
            self.assertEqual("Allowed", access.restore("ipad")["rule"])
            self.assertFalse((self.pending / "ipad.json").exists())
            self.assertEqual(["Block", "Allow"], [c.args[1] for c in change.call_args_list])

    def test_offline_phone_cannot_be_paused(self):
        with mock.patch.object(access, "read_policy", return_value={**ONLINE, "connected": False}), mock.patch.object(access, "change_rule") as change:
            with self.assertRaises(AccessError):
                access.pause("fone", 1)
            self.assertFalse(list(self.pending.iterdir()))
            change.assert_not_called()

    def test_failed_block_is_queued_for_immediate_recovery(self):
        with mock.patch.object(access, "read_policy", return_value=ONLINE), mock.patch.object(access, "apply_and_verify", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                access.pause("ipad", 1)
        self.assertEqual(0, json.loads((self.pending / "ipad.json").read_text())["until"])

    def test_failed_device_does_not_starve_another_restore(self):
        for alias in access.ALIASES:
            access.save(self.pending / (alias + ".json"), {"until": 0})
        def restore(alias):
            if alias == "ipad":
                raise TimeoutError
            (self.pending / "fone.json").unlink()
        def stop(_):
            self.assertFalse((self.pending / "fone.json").exists())
            (self.pending / "ipad.json").unlink()
        with mock.patch.object(access, "restore", side_effect=restore), mock.patch.object(access, "lock", return_value=contextlib.nullcontext()), mock.patch.object(access.time, "sleep", side_effect=stop):
            access.recover()


    def register_both(self):
        ipad_mac = "02:00:00:00:00:02"
        access.save(access.DEVICES, {
            "ipad": {"mac": ipad_mac, "name": "IPAD", "peer": "ipad-peer", "verified": True},
            "fone": DEVICE,
        })
        return ipad_mac

    def test_summary_reads_html_table_once_when_attached_list_fails(self):
        ipad_mac = self.register_both()
        html = table(
            connected=f'var access_control_device0="Allowed*192.0.2.10*{ADDRESS}*x";var access_control_device_name0="TEST";',
            offline=f'var allowed_no_connect0="IPAD {ipad_mac} Wireless";',
            connected_count=1,
            offline_count=1,
        )
        with mock.patch.object(access, "read_attached_policies", side_effect=AccessError("router-transport-failure")) as soap_fetch, \
                mock.patch.object(access, "read_access_table", return_value=html) as fetch:
            report = access.summary(if_configured=True)
        soap_fetch.assert_called_once()
        fetch.assert_called_once()
        self.assertEqual("ok", report["status"])
        self.assertEqual({"connected": True, "rule": "Allowed", "home_identity_verified": True}, report["devices"]["fone"])
        self.assertEqual({"connected": False, "rule": "Allowed", "home_identity_verified": True}, report["devices"]["ipad"])
        serialized = json.dumps(report)
        self.assertNotIn(ADDRESS, serialized)
        self.assertNotIn("192.0.2.10", serialized)

    def test_summary_fails_when_both_router_reads_fail(self):
        with mock.patch.object(access, "read_attached_policies", side_effect=AccessError("router-transport-failure")), \
                mock.patch.object(access, "read_access_table", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                access.summary(if_configured=True)

    def test_summary_uses_soap_alone_when_all_registered_devices_are_attached(self):
        ipad_mac = "02:00:00:00:00:02"
        access.save(access.DEVICES, {
            "ipad": {"mac": ipad_mac, "name": "IPAD", "peer": "ipad-peer", "verified": True},
            "fone": DEVICE,
        })
        attached = {
            ADDRESS: ONLINE,
            ipad_mac: {**ONLINE, "name": "IPAD", "ip": "192.0.2.11"},
        }
        with mock.patch.object(access, "read_attached_policies", return_value=(True, attached)) as soap_fetch, \
                mock.patch.object(access, "read_access_table", side_effect=AssertionError("HTML table should not be read")):
            report = access.summary(if_configured=True)
        soap_fetch.assert_called_once()
        self.assertEqual("ok", report["status"])
        self.assertTrue(report["access_control_enabled"])
        self.assertTrue(report["devices"]["fone"]["connected"])
        self.assertTrue(report["devices"]["ipad"]["connected"])

    def test_summary_does_not_wait_for_html_table_when_a_device_is_away(self):
        self.register_both()
        for master, paused, rule in ((True, False, "Unknown"), (True, True, "Blocked"), (False, False, "Allowed")):
            with self.subTest(rule=rule):
                if paused:
                    access.save(self.pending / "ipad.json", {"until": 0})
                with mock.patch.object(access, "read_attached_policies", return_value=(master, {ADDRESS: {**ONLINE, "enabled": master}})), \
                        mock.patch.object(access, "read_access_table", side_effect=AssertionError("HTML table should not be read")):
                    report = access.summary(if_configured=True)
                (self.pending / "ipad.json").unlink(missing_ok=True)
                self.assertEqual({"connected": True, "rule": "Allowed", "home_identity_verified": True}, report["devices"]["fone"])
                self.assertEqual({"connected": False, "rule": rule, "home_identity_verified": True}, report["devices"]["ipad"])

    def test_lock_timeout_is_recorded_with_its_diagnostic(self):
        with mock.patch.object(access, "lock", side_effect=access.FocusError("local-control-lock-timeout")), \
                mock.patch.object(sys, "argv", ["nighthawk-access", "summary"]), \
                contextlib.redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(1, access.main())
        access.audit.assert_called_once_with("summary", None, diagnostic="local-control-lock-timeout")
        self.assertIn("local-control-lock-timeout", errors.getvalue())

    def test_summary_if_configured_returns_unconfigured_when_missing(self):
        access.DEVICES.unlink()
        self.assertEqual({"status": "unconfigured"}, access.summary(if_configured=True))


if __name__ == "__main__":
    unittest.main()
