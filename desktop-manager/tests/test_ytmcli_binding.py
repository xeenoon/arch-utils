"""Regression coverage for the Python YouTube Music Sway binding."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import patch

import popupd
import ytmcli_workspace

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

    def test_waybar_exposes_only_local_numbered_workspace_buttons(self) -> None:
        bars = json.loads((REPO_ROOT / "config/waybar/config").read_text())
        bar = next(item for item in bars if item["id"] == "mainbar")
        modules = [name for side in ("left", "center", "right") for name in bar[f"modules-{side}"]]
        self.assertNotIn("sway/workspaces", modules)
        self.assertNotIn(ytmcli_workspace.WORKSPACE, json.dumps(bar))
        for slot in range(1, 11):
            name = f"custom/ws{slot}"
            self.assertEqual(modules.count(name), 1)
            self.assertEqual(
                bar[name]["on-click"], f"python3 __REPO_DIR__/desktop_workspace.py switch {slot}"
            )

    def test_music_workspace_does_not_displace_or_renumber_desktop_slots(self) -> None:
        workspaces = [
            {"num": 0, "name": ytmcli_workspace.WORKSPACE, "visible": True},
            {"num": 1, "name": "1"},
            {"num": 12, "name": "12", "focused": True},
        ]
        with (
            patch("workspace_shots.sway", return_value=json.dumps(workspaces)),
            patch.object(popupd, "write_module") as publish,
        ):
            popupd.refresh_workspaces()

        visible = [call.args for call in publish.call_args_list if call.args[1]]
        self.assertEqual(visible, [("ws2", "2", ["focused"])])
        self.assertEqual(publish.call_count, 10)

    @patch("ytmcli_workspace.subprocess.Popen")
    def test_only_focusing_the_music_workspace_activates_the_player(self, launch) -> None:
        music = ytmcli_workspace.WORKSPACE
        for name, focused in [("1", True), (music, False)]:
            ytmcli_workspace.activate_if_selected({"current": {"name": name, "focused": focused}})
        launch.assert_not_called()

        ytmcli_workspace.activate_if_selected({"current": {"name": music, "focused": True}})
        launch.assert_called_once()
        self.assertEqual(launch.call_args.args[0], [ytmcli_workspace.FOCUS_SCRIPT])

    def test_packaged_music_icon_exists(self) -> None:
        self.assertTrue((REPO_ROOT / "config/waybar/ytmcli.ico").is_file())


if __name__ == "__main__":
    unittest.main()
