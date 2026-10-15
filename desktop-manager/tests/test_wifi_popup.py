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
    def commands(self, run):
        return [call.args[0] for call in run.call_args_list]

    def test_freshly_typed_password_is_written_to_the_saved_profile(self):
        """A stale secret must still lose, or the join fails whatever is typed."""
        with mock.patch.object(wifi_popup, "connection_is_secured",
                               return_value=True), \
                mock.patch.object(wifi_popup.subprocess, "run",
                                  return_value=fake_result()) as run, \
                mock.patch.object(wifi_popup, "ensure_autoconnect") as ensure:
            wifi_popup.run_connect("HomeNet-5G", "correct horse battery staple")
        self.assertEqual(
            self.commands(run),
            [["nmcli", "connection", "modify", "id", "HomeNet-5G",
              "wifi-sec.psk", "correct horse battery staple"],
             ["nmcli", "connection", "up", "id", "HomeNet-5G"]],
        )
        ensure.assert_called_once_with("HomeNet-5G")

    def test_a_failed_join_never_deletes_the_saved_profile(self):
        """The bug this replaced: one flaky handshake forgot the network.

        wpa_supplicant reports a 4-way handshake timeout as WRONG_KEY, so a
        stalling AP prompts for a password that was right all along — and the
        retype must not be what destroys the profile."""
        with mock.patch.object(wifi_popup, "connection_is_secured",
                               return_value=True), \
                mock.patch.object(wifi_popup.subprocess, "run",
                                  return_value=fake_result(returncode=4)) as run, \
                mock.patch.object(wifi_popup, "ensure_autoconnect"):
            result = wifi_popup.run_connect("HomeNet-5G", "typed again")
        self.assertEqual(result.returncode, 4)
        for command in self.commands(run):
            self.assertNotIn("delete", command)

    def test_a_password_for_an_unsaved_network_builds_a_fresh_profile(self):
        """Nothing saved carries a secret here, so nmcli detects the security."""
        with mock.patch.object(wifi_popup, "connection_is_secured",
                               return_value=False), \
                mock.patch.object(wifi_popup.subprocess, "run",
                                  return_value=fake_result()) as run, \
                mock.patch.object(wifi_popup, "ensure_autoconnect"):
            wifi_popup.run_connect("Cafe Downstairs", "hunter2")
        self.assertEqual(
            self.commands(run),
            [["nmcli", "connection", "delete", "id", "Cafe Downstairs"],
             ["nmcli", "device", "wifi", "connect", "Cafe Downstairs",
              "password", "hunter2"]],
        )

    def test_autoconnect_is_synced_even_when_the_join_fails(self):
        """`device wifi connect` saves the profile before it activates, so a
        failed join still leaves one behind — and NetworkManager arms it. An
        open network left armed is one that rejoins with no one asking."""
        with mock.patch.object(wifi_popup, "connection_is_secured",
                               return_value=False), \
                mock.patch.object(wifi_popup.subprocess, "run",
                                  return_value=fake_result(returncode=10)), \
                mock.patch.object(wifi_popup, "ensure_autoconnect") as ensure:
            wifi_popup.run_connect("Cafe Downstairs", None)
        ensure.assert_called_once_with("Cafe Downstairs")

    def test_reconnect_to_known_network_does_not_delete_saved_profile(self):
        with mock.patch.object(wifi_popup, "connection_is_secured",
                               return_value=True), \
                mock.patch.object(wifi_popup.subprocess, "run",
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
