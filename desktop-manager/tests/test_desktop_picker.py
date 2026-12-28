#!/usr/bin/env python3
"""The Ctrl+$mod desktop picker, as a state machine.

Every key of the chord is an ordinary sway binding that turns into one
popupd verb, so the whole interaction is testable without a compositor:
feed it the verbs sway would send and assert on the workspace switch that
comes out the other end. The window itself is stubbed — what matters here
is which digit means a desktop, which means a tab, and that letting go
always leaves nothing armed.
"""

from __future__ import annotations

import unittest
from unittest import mock

import popupd


class PickerHarness(unittest.TestCase):
    def setUp(self) -> None:
        # Two desktops: 1 with tabs 1-3, 2 with tabs 1-2, focused on 1/2.
        self.entries = [
            {"num": 1, "name": "1"},
            {"num": 2, "name": "2", "focused": True, "visible": True},
            {"num": 3, "name": "3"},
            {"num": 11, "name": "11"},
            {"num": 12, "name": "12", "visible": True},
        ]
        self.switches = []
        self.window = mock.Mock()
        patches = [
            mock.patch.object(popupd, "workspace_entries",
                              side_effect=lambda: list(self.entries)),
            mock.patch.object(popupd, "ensure_window",
                              return_value=self.window),
            mock.patch.object(popupd, "install_css"),
            mock.patch.object(popupd, "hide_others"),
            mock.patch.object(popupd, "set_active"),
            mock.patch.object(popupd, "clear_active"),
            mock.patch.object(popupd, "sway_bar"),
            mock.patch.object(popupd, "arm_desktop_timeout"),
            mock.patch.object(popupd, "cancel_desktop_timeout"),
            mock.patch.object(popupd, "go_to_workspace",
                              side_effect=self.switches.append),
            mock.patch.dict(popupd.windows, {"desktop": None}),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        popupd.desktop_selection = None
        self.addCleanup(setattr, popupd, "desktop_selection", None)

    def chord(self, *digits):
        """Hold Ctrl+$mod, press each digit, then let go."""
        popupd.set_desktop_picker()
        for digit in digits:
            popupd.desktop_key(digit)
        popupd.desktop_release()


class PickerTests(PickerHarness):
    def test_opening_arms_nothing(self) -> None:
        popupd.set_desktop_picker()
        self.assertEqual(popupd.desktop_selection, 0)
        self.assertEqual(self.switches, [])

    def test_the_first_digit_picks_a_desktop_and_waits(self) -> None:
        popupd.set_desktop_picker()
        popupd.desktop_key(2)
        self.assertEqual(popupd.desktop_selection, 2)
        self.assertEqual(self.switches, [], "a desktop alone must not jump")

    def test_the_second_digit_is_a_tab_in_that_desktop(self) -> None:
        self.chord(2, 2)
        self.assertEqual(self.switches, [12])

    def test_releasing_after_one_digit_commits_the_desktop(self) -> None:
        """Desktop 2's workspace 12 is the one on screen, so that is where
        letting go lands — not blindly on its first slot."""
        self.chord(2)
        self.assertEqual(self.switches, [12])

    def test_releasing_with_nothing_picked_switches_nothing(self) -> None:
        self.chord()
        self.assertEqual(self.switches, [])

    def test_a_desktop_that_does_not_exist_is_ignored(self) -> None:
        popupd.set_desktop_picker()
        popupd.desktop_key(7)
        self.assertEqual(popupd.desktop_selection, 0)
        popupd.desktop_release()
        self.assertEqual(self.switches, [])

    def test_an_empty_tab_of_a_real_desktop_is_a_destination(self) -> None:
        """$mod+N makes the workspace it lands on; the picker's second
        digit is the same key and must behave the same way."""
        self.chord(2, 5)
        self.assertEqual(self.switches, [15])

    def test_a_digit_with_no_picker_open_still_goes_to_the_desktop(self) -> None:
        """The fallback that keeps a missed open/release binding from
        turning the chord into a dead key."""
        popupd.desktop_key(2)
        self.assertEqual(self.switches, [12])
        self.assertIsNone(popupd.desktop_selection)


class PickerTeardownTests(PickerHarness):
    def test_every_exit_leaves_nothing_armed(self) -> None:
        for name, exit_path in (
                ("release", popupd.desktop_release),
                ("escape", popupd.cancel_desktop_picker),
                ("timeout", popupd.on_desktop_timeout),
                ("another popup", lambda: popupd.hide_popup("desktop", True)),
                ("close-all", popupd.close_all)):
            with self.subTest(exit=name):
                popupd.set_desktop_picker(2)
                exit_path()
                self.assertIsNone(popupd.desktop_selection)

    def test_review_disarms_the_chord_before_switching_to_overview(self):
        overview = mock.Mock()
        with mock.patch.dict(popupd.windows, {"overview": overview}), \
                mock.patch.object(popupd, "show_popup") as show:
            popupd.set_desktop_picker(2)
            popupd.manage_desktop_target(2, None)
            popupd.desktop_release()
            show.assert_called_once_with("overview", flash=False)
            overview.review_target.assert_called_once_with(2, None)
            self.assertIsNone(popupd.desktop_selection)
            self.assertEqual(self.switches, [])

    def test_a_stale_picker_never_swallows_the_next_digit(self) -> None:
        """Whatever closed the picker, the next Ctrl+$mod+N is a fresh
        desktop pick and not the tab of a desktop nobody is looking at."""
        popupd.set_desktop_picker(2)
        popupd.hide_popup("desktop", hide_bar=False)
        popupd.desktop_key(1)
        self.assertEqual(self.switches, [2], "should jump to desktop 1, not 21")


if __name__ == "__main__":
    unittest.main()
