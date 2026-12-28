"""Safety checks for the overview, including Sway's reuse of workspace numbers."""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

import workspace_actions as actions
from workspace_shots import Window, Workspace


def ws(number, *ids, output="left", visible=False, focused=False):
    rect = (0, 0, 1280, 800)
    windows = [Window(cid, "foot", "Notes", rect, False) for cid in ids]
    return Workspace(str(number), number, output, rect, visible, focused, windows, number + 100)


class RemovalTests(TestCase):
    def setUp(self):
        self.live = [ws(1, 5), ws(2, 6, 7, visible=True, focused=True)]
        self.snapshot = self.enterContext(patch.object(actions, "snapshot", return_value=self.live))
        self.sway = self.enterContext(patch.object(actions, "sway"))
        self.load = self.enterContext(patch("desktops.load", return_value=[2, 3]))
        self.save = self.enterContext(patch("desktops.save", return_value=True))
        self.enterContext(patch("time.sleep"))

    def test_desktop_one_and_last_workspace_are_protected(self):
        with self.assertRaisesRegex(actions.ActionError, "always available"):
            actions.plan(self.live, [1], 1)
        with self.assertRaisesRegex(actions.ActionError, "needs a workspace"):
            actions.plan([ws(1, visible=True), ws(2, output="right")], [], 1, 1)
        self.sway.assert_not_called()

    def test_reservation_is_removed_without_sway_or_other_reservations(self):
        review = actions.plan(self.live, [2, 3], 2)
        actions.remove(review)
        self.save.assert_called_once_with([3])
        self.sway.assert_not_called()

    def test_failed_reservation_write_is_reported(self):
        self.save.return_value = False
        with self.assertRaisesRegex(actions.ActionError, "save"):
            actions.remove(actions.plan(self.live, [2, 3], 2))

    def test_empty_workspace_switches_away_without_closing(self):
        before = [ws(1, 5), ws(2, visible=True)]
        self.snapshot.side_effect = [before, [ws(1, 5, visible=True)]]
        actions.remove(actions.plan(before, [], 1, 2))
        self.sway.assert_called_once_with("workspace --no-auto-back-and-forth number 1")
        self.save.assert_not_called()

    def test_default_moves_only_the_reviewed_windows(self):
        self.snapshot.side_effect = [self.live, [ws(1, 5, 6, 7, visible=True)]]
        actions.remove(actions.plan(self.live, [], 1, 2))
        command = self.sway.call_args.args[0]
        self.assertNotIn("kill", command)
        self.assertNotIn("[con_id=5]", command)
        for cid in (6, 7):
            self.assertIn(
                f"[con_id={cid}] move --no-auto-back-and-forth container to workspace number 1",
                command,
            )

    def test_two_outputs_get_distinct_destinations_and_restore_focus(self):
        before = [
            ws(1, 2),
            ws(11, 3, visible=True, focused=True),
            ws(12, 4, output="right", visible=True),
            ws(13, 5, output="right"),
        ]
        after = [ws(1, 2, 3, visible=True), ws(2, 4, 5, output="right", visible=True)]
        self.snapshot.side_effect = [before, [*before, ws(2, output="right")], after]
        review = actions.plan(before, [2], 2)
        self.assertEqual([r.number for r in review.routes], [1, 2])
        actions.remove(review)
        command = self.sway.call_args.args[0]
        self.assertIn(
            "number 12; workspace --no-auto-back-and-forth number 2",
            self.sway.call_args_list[0].args[0],
        )
        self.assertIn(
            "[con_id=4] move --no-auto-back-and-forth container to workspace number 2", command
        )
        self.assertTrue(command.endswith("workspace --no-auto-back-and-forth number 1"))
        self.save.assert_called_once_with([3])

    def test_conflicting_personal_assignment_does_not_move_clients(self):
        before = [ws(1, 4), ws(11, 7, output="right", visible=True)]
        self.snapshot.side_effect = [before, [*before, ws(2, output="left")]]
        with self.assertRaisesRegex(actions.ActionError, "different screen"):
            actions.remove(actions.plan(before, [], 2))
        self.sway.assert_called_once()
        self.assertNotIn("move", self.sway.call_args.args[0])
        self.save.assert_not_called()

    def test_empty_removal_checks_new_destination_output(self):
        before = [ws(1, 4), ws(11, output="right", visible=True)]
        self.snapshot.side_effect = [before, [*before, ws(2, output="left")]]
        with self.assertRaisesRegex(actions.ActionError, "different screen"):
            actions.remove(actions.plan(before, [2], 2))
        self.sway.assert_called_once()
        self.save.assert_not_called()

    def test_close_removal_checks_new_destination_output(self):
        before = [ws(1, 4), ws(11, 7, output="right", visible=True)]
        closed = [before[0], ws(11, output="right", visible=True)]
        self.snapshot.side_effect = [before, closed, [*closed, ws(2, output="left")]]
        with self.assertRaisesRegex(actions.ActionError, "different screen"):
            actions.remove(actions.plan(before, [2], 2), close=True)
        self.assertEqual(self.sway.call_args_list[0].args[0], "[con_id=7] kill")
        self.assertIn("workspace --no-auto-back-and-forth number 2", self.sway.call_args.args[0])
        self.save.assert_not_called()

    def test_hidden_source_keeps_both_displays_in_place(self):
        before = [
            ws(1, 3, visible=True),
            ws(2, 4, output="right", visible=True, focused=True),
            ws(11, 5),
        ]
        self.snapshot.side_effect = [before, [ws(1, 3, 5), before[1]]]
        actions.remove(actions.plan(before, [2], 2))
        self.sway.assert_called_once_with(
            "[con_id=5] move --no-auto-back-and-forth container to workspace number 1"
        )

    def test_reject_stale_source_destination_window_or_output(self):
        review = actions.plan(self.live, [], 1, 2)
        first, target = self.live
        for version in (
            [first, replace(target, con_id=999)],
            [first, ws(2, 6, 7, 8, visible=True)],
            [replace(first, con_id=999), target],
            [first, replace(target, output="right")],
            [first, replace(target, name="2: named")],
        ):
            with self.subTest(version=version), self.assertRaises(actions.ActionError):
                self.snapshot.return_value = version
                actions.remove(review, close=True)
        self.sway.assert_not_called()
        self.save.assert_not_called()

    def test_single_close_is_targeted_and_fails_if_moved(self):
        with self.assertRaises(actions.ActionError):
            actions.close_window(102, 5)
        self.sway.assert_not_called()
        self.snapshot.side_effect = [self.live, [ws(1, 5), ws(2, 7)]]
        actions.close_window(102, 6)
        self.sway.assert_called_once_with("[con_id=6] kill")

    def test_only_confirmed_close_requests_target_reviewed_ids(self):
        review = actions.plan(self.live, [], 1, 2)
        self.snapshot.side_effect = [self.live, [ws(1, 5), ws(2, visible=True)], [ws(1, 5)]]
        actions.remove(review, close=True)
        self.assertEqual(self.sway.call_args_list[0].args[0], "[con_id=6] kill; [con_id=7] kill")
        self.assertNotIn("kill", self.sway.call_args_list[1].args[0])

    def test_refused_close_does_not_retry_or_forget_desktop(self):
        live = [ws(1, 2), ws(11, 3, visible=True)]
        self.snapshot.return_value = live
        with self.assertRaisesRegex(actions.ActionError, "stayed open"):
            actions.remove(actions.plan(live, [2], 2), close=True)
        self.sway.assert_called_once_with("[con_id=3] kill")
        self.save.assert_not_called()

    def test_failed_move_or_incomplete_removal_keeps_reservation(self):
        live = [ws(1, 2), ws(11, 3, visible=True)]
        self.snapshot.return_value = live
        review = actions.plan(live, [2], 2)
        with self.assertRaisesRegex(actions.ActionError, "still in use"):
            actions.remove(review)
        self.sway.side_effect = RuntimeError("IPC failed")
        with self.assertRaisesRegex(RuntimeError, "IPC failed"):
            actions.remove(review)
        self.save.assert_not_called()


class ReviewTests(TestCase):
    def setUp(self):
        from control_center.ui import Gtk
        from overview_controls import Controls
        from overview_popup import build_rows

        if not Gtk.init_check()[0]:
            self.skipTest("GTK display required")
        owner = Gtk.Window()
        self.addCleanup(owner.destroy)
        overlay = Gtk.Overlay()
        owner.add(overlay)
        owner.workspaces = [ws(1, 5), ws(11, 7, 8, visible=True)]
        owner.reserved = [2]
        slot = build_rows(owner.workspaces, [2])[1][0]
        owner.current_slot = lambda: slot
        owner.current_window = lambda: slot.windows[0]
        owner.args = type("Args", (), {"dummy": False})
        owner.header_text = lambda: ("Notes", "Desktop 2")
        owner.win_index = 0
        owner._hover = None
        owner.output_size = lambda: (1280, 800)
        owner.open_t = 0
        self.controls = Controls(owner, overlay)
        self.run = self.enterContext(patch.object(self.controls, "run"))

    def test_group_close_needs_a_distinct_confirmation_and_defaults_to_cancel(self):
        from control_center.ui import Gdk

        self.controls.review_desktop()
        self.controls.choices[1].clicked()
        self.run.assert_not_called()
        self.assertEqual(self.controls.choices[0].get_accessible().get_name(), "Close 2 windows")
        self.controls.handle_key(Gdk.KEY_Return)
        self.run.assert_not_called()
        self.assertFalse(self.controls.active)
        self.controls.review_desktop()
        self.controls.choices[1].clicked()
        self.controls.handle_key(Gdk.KEY_Up)
        self.controls.handle_key(Gdk.KEY_Return)
        self.run.assert_called_once()
        self.assertTrue(self.run.call_args.args[0].keywords["close"])

    def test_single_close_cancel_and_keyboard_move(self):
        from control_center.ui import Gdk

        self.controls.review_selected()
        self.controls.handle_key(Gdk.KEY_Escape)
        self.run.assert_not_called()
        self.controls.review_workspace()
        self.controls.handle_key(Gdk.KEY_Tab)
        self.controls.handle_key(Gdk.KEY_space)
        self.run.assert_called_once()
        self.assertFalse(self.run.call_args.args[0].keywords.get("close", False))
