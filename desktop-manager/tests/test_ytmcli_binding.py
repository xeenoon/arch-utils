#!/usr/bin/env python3
"""Regression coverage for the Python YouTube Music Sway binding."""

from __future__ import annotations

from pathlib import Path
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]


class YtmcliBindingTests(unittest.TestCase):
    def test_ytmcli_has_no_keyboard_binding(self) -> None:
        config = (REPO_ROOT / "config/sway/config").read_text()

        self.assertNotIn("focus-ytmcli.sh", config)

    def test_ytmcli_uses_a_dedicated_ephemeral_workspace(self) -> None:
        config = (REPO_ROOT / "config/sway/config").read_text()

        self.assertNotIn("exec_always ~/.config/sway/scripts/start-ytmcli.sh", config)
        focus = (REPO_ROOT / "config/sway/scripts/focus-ytmcli.sh").read_text()
        self.assertIn('workspace="0:__ytmcli"', focus)
        self.assertIn("move container to workspace $workspace", focus)
        self.assertIn("floating disable", focus)
        self.assertIn("fullscreen enable", focus)
        self.assertIn("exec_always python3 __REPO_DIR__/ytmcli_workspace.py", config)

    def test_ytmcli_uses_the_music_youtube_favicon_in_a_clickable_waybar_button(self) -> None:
        config = (REPO_ROOT / "config/waybar/config").read_text()

        self.assertIn('"0:__ytmcli": ""', config)
        self.assertIn('"persistent-workspaces"', config)
        self.assertTrue((REPO_ROOT / "config/waybar/ytmcli.ico").is_file())


if __name__ == "__main__":
    unittest.main()
