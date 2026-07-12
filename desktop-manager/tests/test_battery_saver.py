from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from unittest import mock

import battery_saver


def output(name: str, active: bool = True) -> dict:
    return {"name": name, "active": active}


class ExternalMonitorConnectedTests(unittest.TestCase):
    def test_laptop_panel_alone_is_not_external(self):
        with mock.patch.object(battery_saver, "list_outputs",
                               return_value=[output("eDP-1")]):
            self.assertFalse(battery_saver.external_monitor_connected())

    def test_hdmi_counts_as_external(self):
        with mock.patch.object(battery_saver, "list_outputs",
                               return_value=[output("eDP-1"),
                                             output("HDMI-A-1")]):
            self.assertTrue(battery_saver.external_monitor_connected())

    def test_disabled_panel_with_monitor_still_external(self):
        # lid closed: bindswitch disabled eDP-1, only the monitor is active
        with mock.patch.object(battery_saver, "list_outputs",
                               return_value=[output("eDP-1", active=False),
                                             output("DP-3")]):
            self.assertTrue(battery_saver.external_monitor_connected())

    def test_no_outputs_means_no_external(self):
        with mock.patch.object(battery_saver, "list_outputs",
                               return_value=[]):
            self.assertFalse(battery_saver.external_monitor_connected())


class IdleScreenOffTests(unittest.TestCase):
    def test_powers_off_when_undocked(self):
        with mock.patch.object(battery_saver, "list_outputs",
                               return_value=[output("eDP-1")]), \
                mock.patch.object(battery_saver.subprocess, "run") as run:
            message = battery_saver.idle_screen_off()
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0],
                         ["swaymsg", "output * power off"])
        self.assertEqual(message, "all outputs powered off")

    def test_never_powers_off_with_monitor_connected(self):
        with mock.patch.object(battery_saver, "list_outputs",
                               return_value=[output("eDP-1"),
                                             output("HDMI-A-1")]), \
                mock.patch.object(battery_saver.subprocess, "run") as run:
            message = battery_saver.idle_screen_off()
        run.assert_not_called()
        self.assertEqual(message,
                         "external monitor connected: screens stay on")


class ScreenTimeoutLeverTests(unittest.TestCase):
    def test_swayidle_fires_the_guard_not_a_bare_power_off(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
        tmp.close()
        os.unlink(tmp.name)
        self.addCleanup(lambda: os.path.exists(tmp.name)
                        and os.unlink(tmp.name))
        popen = mock.Mock()
        popen.return_value.pid = 4242
        with mock.patch.object(battery_saver, "STATE_FILE", tmp.name), \
                mock.patch.object(battery_saver.shutil, "which",
                                  return_value="/usr/bin/swayidle"), \
                mock.patch.object(battery_saver.subprocess, "Popen", popen):
            message = battery_saver.apply_lever("screen_timeout")
        argv = popen.call_args.args[0]
        self.assertEqual(argv[:3],
                         ["swayidle", "timeout",
                          str(battery_saver.get_timeout_seconds())])
        self.assertIn("battery_saver.py", argv[3])
        self.assertIn("idle-screen-off", argv[3])
        self.assertNotIn("power off", " ".join(argv))
        self.assertEqual(argv[4:], ["resume", "swaymsg 'output * power on'"])
        self.assertIn("never while an external monitor is connected",
                      message)


class ListOutputsTests(unittest.TestCase):
    def test_missing_swaymsg_yields_empty_list(self):
        with mock.patch.object(battery_saver.subprocess, "run",
                               side_effect=FileNotFoundError("swaymsg")):
            self.assertEqual(battery_saver.list_outputs(), [])


if __name__ == "__main__":
    unittest.main()
