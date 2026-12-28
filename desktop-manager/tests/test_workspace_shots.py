#!/usr/bin/env python3
"""Unit coverage for the $mod+Tab overview's cached workspace previews."""

from __future__ import annotations

import unittest
from unittest import mock

import workspace_shots
from workspace_shots import (
    capture_argv,
    needs_fresh_shot,
    parse_tree,
    shot_path,
    should_capture,
    skip_capture,
    workspace_states,
)


def workspace_node(num, name, visible=False, focused=False, nodes=(),
                   floating=()):
    return {
        "type": "workspace", "num": num, "name": name,
        "visible": visible, "focused": focused,
        "rect": {"x": 0, "y": 0, "width": 1280, "height": 800},
        "nodes": list(nodes), "floating_nodes": list(floating),
    }


def window_node(con_id, app_id, title, rect, focused=False, nodes=()):
    x, y, w, h = rect
    return {
        "id": con_id, "type": "con", "app_id": app_id, "name": title,
        "focused": focused, "rect": {"x": x, "y": y, "width": w, "height": h},
        "nodes": list(nodes), "floating_nodes": [],
    }


def split_node(rect, nodes):
    """A tiling container: no app_id, no window_properties, no pid."""
    x, y, w, h = rect
    return {
        "id": 900, "type": "con", "layout": "splith",
        "rect": {"x": x, "y": y, "width": w, "height": h},
        "nodes": list(nodes), "floating_nodes": [],
    }


def tree(workspaces, output_rect=(0, 0, 1280, 800), output="eDP-1"):
    x, y, w, h = output_rect
    return {
        "type": "root", "name": "root",
        "rect": {"x": 0, "y": 0, "width": w, "height": h},
        "nodes": [{
            "type": "output", "name": output,
            "rect": {"x": x, "y": y, "width": w, "height": h},
            "nodes": list(workspaces), "floating_nodes": [],
        }],
        "floating_nodes": [],
    }


class ParseTreeTests(unittest.TestCase):
    def test_collects_windows_nested_under_split_containers(self) -> None:
        left = window_node(18, "foot", "~/repos", (9, 9, 627, 782))
        right = window_node(19, "chromium", "Docs", (645, 9, 626, 782))
        parsed = parse_tree(tree([
            workspace_node(4, "4", visible=True, focused=True,
                           nodes=[split_node((9, 9, 1262, 782), [left, right])]),
        ]))

        self.assertEqual(len(parsed), 1)
        self.assertEqual([w.con_id for w in parsed[0].windows], [18, 19])
        self.assertEqual([w.app_id for w in parsed[0].windows],
                         ["foot", "chromium"])

    def test_split_containers_are_not_mistaken_for_windows(self) -> None:
        parsed = parse_tree(tree([
            workspace_node(1, "1", nodes=[split_node(
                (9, 9, 1262, 782), [window_node(5, "foot", "sh", (9, 9, 600, 782))])]),
        ]))

        self.assertEqual(len(parsed[0].windows), 1)

    def test_xwayland_windows_are_named_from_window_properties(self) -> None:
        xwin = window_node(7, None, "Blender", (0, 0, 1280, 800))
        xwin.pop("app_id")
        xwin["window_properties"] = {"class": "Blender", "instance": "blender"}
        parsed = parse_tree(tree([workspace_node(2, "2", nodes=[xwin])]))

        self.assertEqual(parsed[0].windows[0].app_id, "Blender")

    def test_floating_windows_are_included(self) -> None:
        parsed = parse_tree(tree([
            workspace_node(3, "3",
                           floating=[window_node(42, "pavucontrol", "Volume",
                                                 (300, 200, 600, 400))]),
        ]))

        self.assertEqual([w.con_id for w in parsed[0].windows], [42])

    def test_scratchpad_workspace_is_dropped(self) -> None:
        parsed = parse_tree(tree([
            workspace_node(-1, "__i3_scratch"),
            workspace_node(1, "1"),
        ]))

        self.assertEqual([ws.name for ws in parsed], ["1"])

    def test_helper_workspaces_parked_at_zero_are_not_destinations(self) -> None:
        """The ytmcli player lives on workspace 0; the overview lists only
        workspaces you would actually switch to."""
        parsed = parse_tree(tree([
            workspace_node(0, "0:__ytmcli"),
            workspace_node(1, "1"),
        ]))

        self.assertEqual([ws.name for ws in parsed], ["1"])

    def test_unnumbered_workspaces_are_dropped(self) -> None:
        parsed = parse_tree(tree([
            workspace_node(-1, "scratch-notes"),
            workspace_node(3, "3"),
        ]))

        self.assertEqual([ws.name for ws in parsed], ["3"])

    def test_workspaces_come_back_in_numeric_order(self) -> None:
        parsed = parse_tree(tree([
            workspace_node(10, "10"),
            workspace_node(2, "2"),
            workspace_node(1, "1"),
        ]))

        self.assertEqual([ws.num for ws in parsed], [1, 2, 10])

    def test_window_rects_stay_in_output_coordinates(self) -> None:
        """The thumbnail frames the whole output, so window geometry must
        not be rebased onto the (gap-inset) workspace rect."""
        parsed = parse_tree(tree([
            workspace_node(1, "1",
                           nodes=[window_node(8, "foot", "sh", (9, 9, 1262, 782))]),
        ]))

        self.assertEqual(parsed[0].windows[0].rect, (9, 9, 1262, 782))
        self.assertEqual(parsed[0].rect, (0, 0, 1280, 800))

    def test_workspace_carries_its_output_name(self) -> None:
        parsed = parse_tree(tree([workspace_node(1, "1")], output="DP-3"))

        self.assertEqual(parsed[0].output, "DP-3")

    def test_empty_tree_yields_no_workspaces(self) -> None:
        self.assertEqual(parse_tree({"type": "root", "nodes": []}), [])


class WorkspaceStateTests(unittest.TestCase):
    def test_get_tree_alone_cannot_say_which_workspace_is_visible(self) -> None:
        """Regression: sway's get_tree carries no `visible` on workspace
        nodes, so reading it off the tree silently marks every workspace
        hidden and nothing is ever captured."""
        parsed = parse_tree(tree([workspace_node(1, "1", visible=True,
                                                 focused=True)]))

        self.assertFalse(parsed[0].visible)
        self.assertFalse(parsed[0].focused)

    def test_states_from_get_workspaces_are_applied(self) -> None:
        states = workspace_states(
            '[{"name": "1", "visible": false, "focused": false},'
            ' {"name": "2", "visible": true, "focused": true}]')
        parsed = parse_tree(tree([workspace_node(1, "1"),
                                  workspace_node(2, "2")]), states)

        self.assertEqual([(ws.name, ws.visible, ws.focused) for ws in parsed],
                         [("1", False, False), ("2", True, True)])

    def test_a_workspace_missing_from_the_state_map_is_hidden(self) -> None:
        parsed = parse_tree(tree([workspace_node(9, "9")]),
                            workspace_states('[{"name": "1", "visible": true}]'))

        self.assertFalse(parsed[0].visible)

    def test_malformed_state_payloads_yield_no_states(self) -> None:
        for payload in ("", "not json", "{}", "[1, 2]"):
            with self.subTest(payload=payload):
                self.assertEqual(workspace_states(payload), {})


class FreshShotTests(unittest.TestCase):
    def test_a_workspace_with_no_shot_always_needs_one(self) -> None:
        self.assertTrue(needs_fresh_shot("1", float("inf"), pending=False))

    def test_a_settled_screen_never_recaptures_however_old_the_shot(self) -> None:
        """The whole point of the watcher: if nothing has moved, the old
        pixels are still the right pixels, so opening costs nothing."""
        self.assertFalse(needs_fresh_shot("1", 3600.0, pending=False))

    def test_a_moving_screen_recaptures_even_with_a_fresh_shot(self) -> None:
        self.assertTrue(needs_fresh_shot("1", 0.05, pending=True))

    def test_without_a_watcher_it_falls_back_to_age(self) -> None:
        self.assertTrue(needs_fresh_shot("1", 9.0, pending=None, stale=1.5))
        self.assertFalse(needs_fresh_shot("1", 0.2, pending=None, stale=1.5))


class ShotPathTests(unittest.TestCase):
    def test_workspace_names_that_differ_only_in_punctuation_do_not_collide(self) -> None:
        self.assertNotEqual(shot_path("0:__ytmcli"), shot_path("0__ytmcli"))

    def test_path_separators_cannot_escape_the_cache_directory(self) -> None:
        path = shot_path("../../etc/passwd")

        self.assertEqual(path.parent, workspace_shots.CACHE_DIR)

    def test_extension_matches_the_captured_format(self) -> None:
        self.assertTrue(shot_path("1").name.endswith(workspace_shots.SHOT_SUFFIX))


class CaptureArgvTests(unittest.TestCase):
    def test_captures_the_named_output_to_the_given_path(self) -> None:
        argv = capture_argv("eDP-1", "/tmp/ws1.jpg")

        self.assertEqual(argv[0], "grim")
        self.assertIn("-o", argv)
        self.assertEqual(argv[argv.index("-o") + 1], "eDP-1")
        self.assertEqual(argv[-1], "/tmp/ws1.jpg")

    def test_native_resolution_capture_passes_no_scale_flag(self) -> None:
        """The overview opens with a shot filling the screen at 1:1, so a
        downscaled capture is upscaled at exactly the wrong moment. No -s
        leaves grim on the output's own scale."""
        self.assertIsNone(workspace_shots.SHOT_SCALE)
        self.assertNotIn("-s", capture_argv("eDP-1", "/tmp/ws1.jpg"))

    def test_an_explicit_scale_is_passed_through_when_set(self) -> None:
        original = workspace_shots.SHOT_SCALE
        workspace_shots.SHOT_SCALE = 0.5
        try:
            argv = capture_argv("eDP-1", "/tmp/ws1.jpg")
            self.assertEqual(argv[argv.index("-s") + 1], "0.5")
        finally:
            workspace_shots.SHOT_SCALE = original

    def test_every_argument_is_a_string(self) -> None:
        self.assertTrue(all(isinstance(part, str)
                            for part in capture_argv("eDP-1", "/tmp/a.jpg")))


class SkipCaptureTests(unittest.TestCase):
    @staticmethod
    def ws(name, apps=()):
        return workspace_shots.Workspace(
            name=name, num=1, output="eDP-1", rect=(0, 0, 1280, 800),
            visible=True, focused=True,
            windows=[workspace_shots.Window(i, app, app, (0, 0, 10, 10), False)
                     for i, app in enumerate(apps)])

    def test_the_ytmcli_workspace_is_never_screenshotted(self) -> None:
        self.assertTrue(skip_capture(self.ws("0:__ytmcli",
                                             ("dev.ytmcli.gui.hybrid",))))

    def test_the_rule_follows_the_app_to_another_workspace(self) -> None:
        """Keyed on window content, not just the workspace name, so moving
        the player somewhere else does not start capturing it there."""
        self.assertTrue(skip_capture(self.ws("7", ("dev.ytmcli.gui.hybrid",))))

    def test_a_workspace_merely_sharing_the_number_is_still_captured(self) -> None:
        self.assertFalse(skip_capture(self.ws("0", ("foot",))))

    def test_matching_is_case_insensitive(self) -> None:
        self.assertTrue(skip_capture(self.ws("0:__YTMCLI")))

    def test_ordinary_workspaces_are_captured(self) -> None:
        self.assertFalse(skip_capture(self.ws("4", ("foot", "chromium"))))

    def test_an_empty_workspace_is_captured(self) -> None:
        self.assertFalse(skip_capture(self.ws("9")))


class CaptureGateTests(unittest.TestCase):
    def test_an_open_popup_blocks_capture(self) -> None:
        """The popup's layer surface would be baked into the preview."""
        self.assertFalse(should_capture(now=100.0, last=0.0, active=True))

    def test_rapid_repeat_capture_is_rate_limited(self) -> None:
        self.assertFalse(should_capture(now=1.0, last=0.5, active=False,
                                        min_interval=2.0))

    def test_capture_resumes_once_the_interval_has_passed(self) -> None:
        self.assertTrue(should_capture(now=3.0, last=0.5, active=False,
                                       min_interval=2.0))

    def test_a_never_captured_workspace_is_always_eligible(self) -> None:
        self.assertTrue(should_capture(now=0.0, last=0.0, active=False,
                                       min_interval=0.0))


class ShotWatcherEventTests(unittest.TestCase):
    def listen(self, lines):
        listener = mock.Mock()
        watcher = workspace_shots.ShotWatcher(on_event=listener)
        with mock.patch("workspace_shots.subprocess.Popen") as popen:
            proc = popen.return_value
            proc.stdout = lines
            proc.wait.side_effect = watcher._stop.set
            watcher._listen()
        self.assertTrue(watcher.pending())
        return listener

    def test_title_burst_dirties_previews_without_layout_callbacks(self):
        listener = self.listen(['{"change":"title","container":{"name":"Playing"}}\n'] * 100)
        listener.assert_not_called()

    def test_layout_events_survive_invalid_lines_and_subscription_replies(self):
        listener = self.listen([
            '{"success":true}', '{', '[]', '{"change":"title","container":{}}',
            '{"change":"new","container":{}}', '{"change":"focus","current":{"num":2}}',
        ])
        self.assertEqual(listener.call_args_list, [
            mock.call({"change": "new", "container": {}}),
            mock.call({"change": "focus", "current": {"num": 2}}),
        ])


class RetryDelayTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cache = workspace_shots.ShotCache.__new__(workspace_shots.ShotCache)
        self.cache.available = True
        self.cache._last = {"1": 9.0}
        self.workspace = SkipCaptureTests.ws("1", ("foot",))

    def test_rate_limited_dirty_capture_is_scheduled_for_retry(self) -> None:
        with mock.patch.object(workspace_shots, "popup_active", return_value=False):
            self.assertEqual(self.cache.retry_delay(self.workspace, now=10.0), 1.0)

    def test_popup_blocked_dirty_capture_is_scheduled_for_retry(self) -> None:
        with mock.patch.object(workspace_shots, "popup_active", return_value=True):
            self.assertEqual(self.cache.retry_delay(self.workspace, now=20.0),
                             workspace_shots.DEBOUNCE_S)

    def test_excluded_workspace_is_not_retried_forever(self) -> None:
        workspace = SkipCaptureTests.ws("7", ("ytmcli",))
        self.assertIsNone(self.cache.retry_delay(workspace, now=20.0))


if __name__ == "__main__":
    unittest.main()
