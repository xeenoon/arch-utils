#!/usr/bin/env python3
"""Unit coverage for the waybar '+' button's next-workspace pick."""

from __future__ import annotations

import unittest

import new_workspace


class NextFreeNumTests(unittest.TestCase):
    def ws(self, num, focused=False):
        return {"num": num, "focused": focused}

    def test_fills_the_lowest_gap_in_a_single_desktop(self) -> None:
        workspaces = [self.ws(1, focused=True), self.ws(2), self.ws(4)]
        self.assertEqual(new_workspace.next_free_num(workspaces), 3)

    def test_extends_past_the_end_of_a_full_desktop(self) -> None:
        workspaces = [self.ws(n, focused=(n == 1)) for n in range(1, 3)]
        self.assertEqual(new_workspace.next_free_num(workspaces), 3)

    def test_stays_in_the_current_desktops_band(self) -> None:
        """A gap in desktop 1 must not steal the click while standing on
        desktop 2 - the bug this file exists to catch."""
        workspaces = [self.ws(3), self.ws(11, focused=True), self.ws(12)]
        self.assertEqual(new_workspace.next_free_num(workspaces), 13)

    def test_a_gap_free_desktop_two_still_fills_low(self) -> None:
        workspaces = [self.ws(n) for n in range(1, 11)] + \
            [self.ws(12, focused=True)]
        self.assertEqual(new_workspace.next_free_num(workspaces), 11)

    def test_no_workspaces_defaults_to_desktop_ones_first_slot(self) -> None:
        self.assertEqual(new_workspace.next_free_num([]), 1)


if __name__ == "__main__":
    unittest.main()
