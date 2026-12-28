"""Check the event path shared by workspace previews, Waybar and the wallpaper."""

from unittest import TestCase
from unittest.mock import call, patch

import ghost_wallpaper
import popupd


class WorkspaceFeedTests(TestCase):
    @patch.object(popupd, "ENABLE_WALLPAPER", True)
    @patch.object(popupd.GLib, "idle_add")
    def test_membership_and_workspace_changes_reach_the_right_listeners(self, idle):
        popupd.on_workspace_event({"change": "close", "container": {}})
        idle.assert_called_once_with(ghost_wallpaper.schedule_recompute)
        idle.reset_mock()
        popupd.on_workspace_event({"change": "focus", "current": {"num": 3}})
        self.assertEqual(
            idle.call_args_list,
            [call(popupd.refresh_workspaces), call(ghost_wallpaper.schedule_recompute)],
        )

    @patch.object(popupd, "write_module")
    @patch("workspace_shots.sway", return_value="")
    def test_unavailable_sway_keeps_last_good_slots(self, sway, publish):
        popupd.refresh_workspaces()
        publish.assert_not_called()

    @patch.object(ghost_wallpaper, "_set_idle_screenoff")
    @patch.object(ghost_wallpaper, "_ipc_recv", side_effect=[[], {}, TimeoutError()])
    @patch.object(ghost_wallpaper, "_ipc_connect")
    def test_incomplete_snapshot_preserves_wallpaper_and_idle_state(self, connect, receive, idle):
        ghost_wallpaper._recompute_visibility()
        connect.assert_called_once()
        connect.return_value.close.assert_called_once()
        idle.assert_not_called()
