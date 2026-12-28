"""Device discovery must not cross phone and tablet histories."""

import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from clipboard import clipboard_links as links


class WirelessTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(links, "state_dir", return_value=Path(root)))
        self.run = self.enterContext(patch.object(links.subprocess, "run"))
        self.link = links.AdbLink({"name": "Phone", "serials": ["ABC"], "wireless": True}, Mock())
        self.state = self.enterContext(
            patch.object(self.link, "_device_state", return_value="offline")
        )
        self.service = "adb-ABC-xyz._adb-tls-connect._tcp"
        self.listing = Mock(stdout="adb-ABC-xyz _adb-tls-connect._tcp 192.0.2.1:32145\n")

    def test_no_unconfigured_devices_pairing_or_plain_tcp(self):
        listing = """adb-ABCD-xyz _adb-tls-connect._tcp 192.0.2.2:45678
adb-ABC-xyz _adb-tls-pairing._tcp 192.0.2.2:45678
adb-ABC-xyz _adb._tcp 192.0.2.2:5555
adb-ABC-xyz _adb-tls-connect._tcp. 192.0.2.2:45678
"""
        self.assertEqual(list(links.wireless_services(listing, ["ABC"])), [(self.service, "ABC")])

    def test_authorized_usb_needs_no_discovery(self):
        self.state.return_value = "device"
        self.assertEqual(self.link._connect(), "ABC")
        self.run.assert_not_called()

    def test_wireless_is_opt_in(self):
        del self.link.config["wireless"]
        self.assertIsNone(self.link._connect())
        self.run.assert_not_called()

    def test_fallback_verifies_the_actual_device_after_connecting(self):
        self.run.side_effect = [self.listing, Mock(), Mock(stdout="ABC\n", returncode=0)]
        self.assertEqual(self.link._connect(), self.service)
        self.assertEqual(self.run.call_args_list[1].args[0], ["adb", "connect", self.service])
        self.assertEqual(
            self.run.call_args.args[0],
            ["adb", "-s", self.service, "shell", "getprop", "ro.serialno"],
        )

    def test_wrong_hardware_serial_rejected_even_if_already_connected(self):
        self.state.side_effect = ["offline", "device"]
        self.run.side_effect = [self.listing, Mock(stdout="OTHER", returncode=0)]
        self.assertIsNone(self.link._connect())
        self.assertEqual(self.run.call_count, 2)

    def test_discovery_timeout_leaves_usb_recovery_possible(self):
        self.run.side_effect = subprocess.TimeoutExpired("adb", 5)
        self.assertIsNone(self.link._connect())
        self.state.return_value = "device"
        self.assertEqual(self.link._connect(), "ABC")

    def test_stale_service_does_not_hide_renamed_service_after_wifi_change(self):
        self.listing.stdout += "adb-ABC-xyz (2)\t_adb-tls-connect._tcp\t192.0.2.2:40001\n"
        self.run.side_effect = [
            self.listing,
            subprocess.TimeoutExpired("adb", 5),
            Mock(),
            Mock(stdout="ABC", returncode=0),
        ]
        self.assertEqual(self.link._connect(), "adb-ABC-xyz (2)._adb-tls-connect._tcp")

    def test_service_suffix_cannot_change_the_device_identifier(self):
        listing = "adb-ABC-xyz (other) _adb-tls-connect._tcp 192.0.2.1:40001"
        self.assertEqual(list(links.wireless_services(listing, ["ABC"])), [])
