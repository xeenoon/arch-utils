#!/usr/bin/env python3
"""Regression coverage for the Python YouTube Music Sway binding."""

from __future__ import annotations

from pathlib import Path
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]


class YtmcliBindingTests(unittest.TestCase):
    def test_binding_targets_the_checked_in_launcher(self) -> None:
        config = (REPO_ROOT / "config/sway/config").read_text()
        launcher = "config/sway/scripts/focus-ytmcli.sh"

        command = "exec ~/.config/sway/scripts/focus-ytmcli.sh"
        self.assertIn(f"bindsym $mod+y {command}", config)
        self.assertIn(f"bindcode Mod4+29 {command}", config)
        self.assertIn(f"bindsym Control+Mod1+y {command}", config)
        self.assertTrue((REPO_ROOT / launcher).is_file())

    def test_sway_starts_ytmcli_without_stealing_focus_on_reload(self) -> None:
        config = (REPO_ROOT / "config/sway/config").read_text()

        self.assertIn("exec_always ~/.config/sway/scripts/start-ytmcli.sh", config)
        start = (REPO_ROOT / "config/sway/scripts/start-ytmcli.sh").read_text()
        focus = (REPO_ROOT / "config/sway/scripts/focus-ytmcli.sh").read_text()
        self.assertIn("move container to workspace __ytmcli_background", start)
        self.assertIn("move container to workspace $current_workspace", focus)


if __name__ == "__main__":
    unittest.main()
