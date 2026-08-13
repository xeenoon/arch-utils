from __future__ import annotations

import unittest
from unittest import mock

import wifi_popup


def fake_result(returncode=0, stdout="", stderr=""):
    return mock.Mock(returncode=returncode, stdout=stdout, stderr=stderr)


class ConnectionIsSecuredTests(unittest.TestCase):
    def test_open_network_has_no_key_mgmt(self):
        with mock.patch.object(wifi_popup.subprocess, "run",
                               return_value=fake_result(stdout="\n")) as run:
            self.assertFalse(wifi_popup.connection_is_secured("Cafe Downstairs"))
        self.assertEqual(
            run.call_args.args[0],
            ["nmcli", "-g", "802-11-wireless-security.key-mgmt",
             "connection", "show", "id", "Cafe Downstairs"],
        )

    def test_secured_network_has_key_mgmt(self):
        with mock.patch.object(wifi_popup.subprocess, "run",
                               return_value=fake_result(stdout="wpa-psk\n")):
            self.assertTrue(wifi_popup.connection_is_secured("HomeNet-5G"))


class EnsureAutoconnectTests(unittest.TestCase):
    def test_open_network_gets_autoconnect_disabled(self):
        with mock.patch.object(wifi_popup, "connection_is_secured",
                               return_value=False), \
                mock.patch.object(wifi_popup.subprocess, "run") as run:
            wifi_popup.ensure_autoconnect("Cafe Downstairs")
        run.assert_called_once_with(
            ["nmcli", "connection", "modify", "id", "Cafe Downstairs",
             "connection.autoconnect", "no"],
            capture_output=True, text=True, check=False,
        )

    def test_secured_network_gets_autoconnect_armed_with_infinite_retries(self):
        with mock.patch.object(wifi_popup, "connection_is_secured",
                               return_value=True), \
                mock.patch.object(wifi_popup.subprocess, "run") as run:
            wifi_popup.ensure_autoconnect("HomeNet-5G")
        run.assert_called_once_with(
            ["nmcli", "connection", "modify", "id", "HomeNet-5G",
             "connection.autoconnect", "yes",
             "connection.autoconnect-retries", "0"],
            capture_output=True, text=True, check=False,
        )


class ReenableSavedAutoconnectTests(unittest.TestCase):
    def test_sweeps_every_wireless_connection_regardless_of_current_state(self):
        listing = (
            "HomeNet-5G:802-11-wireless\n"
            "Cafe Downstairs:802-11-wireless\n"
            "Ethernet:802-3-ethernet\n"
        )
        with mock.patch.object(wifi_popup.subprocess, "run",
                               return_value=fake_result(stdout=listing)), \
                mock.patch.object(wifi_popup, "ensure_autoconnect") as ensure:
            wifi_popup.reenable_saved_autoconnect()
        ensure.assert_has_calls(
            [mock.call("HomeNet-5G"), mock.call("Cafe Downstairs")],
            any_order=True,
        )
        self.assertEqual(ensure.call_count, 2)


class RunConnectTests(unittest.TestCase):
    def test_freshly_typed_password_deletes_stale_profile_first(self):
        with mock.patch.object(wifi_popup.subprocess, "run",
                               return_value=fake_result()) as run, \
                mock.patch.object(wifi_popup, "ensure_autoconnect") as ensure:
            wifi_popup.run_connect("HomeNet-5G", "correct horse battery staple")
        first_call = run.call_args_list[0].args[0]
        second_call = run.call_args_list[1].args[0]
        self.assertEqual(
            first_call, ["nmcli", "connection", "delete", "id", "HomeNet-5G"]
        )
        self.assertEqual(
            second_call,
            ["nmcli", "device", "wifi", "connect", "HomeNet-5G",
             "password", "correct horse battery staple"],
        )
        ensure.assert_called_once_with("HomeNet-5G")

    def test_reconnect_to_known_network_does_not_delete_saved_profile(self):
        with mock.patch.object(wifi_popup.subprocess, "run",
                               return_value=fake_result()) as run, \
                mock.patch.object(wifi_popup, "ensure_autoconnect"):
            wifi_popup.run_connect("HomeNet-5G", None)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(
            run.call_args.args[0],
            ["nmcli", "device", "wifi", "connect", "HomeNet-5G"],
        )


if __name__ == "__main__":
    unittest.main()
