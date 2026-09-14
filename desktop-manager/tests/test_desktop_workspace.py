#!/usr/bin/env python3
"""Unit coverage for resolving $mod+N inside the current desktop."""

from __future__ import annotations

import unittest
from unittest import mock

import desktop_workspace
from desktops import sway_num


class FocusedNumTests(unittest.TestCase):
    def payload(self, text):
        return mock.patch.object(
            desktop_workspace.subprocess, "run",
            return_value=mock.Mock(stdout=text, returncode=0))

    def test_reads_the_focused_workspace_number(self) -> None:
        with self.payload('[{"num": 4, "focused": false},'
                          ' {"num": 13, "focused": true}]'):
            self.assertEqual(desktop_workspace.focused_num(), 13)

    def test_falls_back_to_one_when_sway_says_nothing_useful(self) -> None:
        """A missing or unhappy compositor must leave $mod+N behaving
        like plain sway rather than raising into the keybinding."""
        for text in ("", "not json", "[]", "{}", '[{"num": null, "focused": true}]'):
            with self.subTest(text=text), self.payload(text):
                self.assertEqual(desktop_workspace.focused_num(), 1)

    def test_a_missing_swaymsg_is_not_an_error(self) -> None:
        with mock.patch.object(desktop_workspace.subprocess, "run",
                               side_effect=FileNotFoundError):
            self.assertEqual(desktop_workspace.focused_num(), 1)


class ResolutionTests(unittest.TestCase):
    def resolve(self, action, n, focused):
        calls = []
        with mock.patch.object(desktop_workspace, "focused_num",
                               return_value=focused), \
             mock.patch.object(desktop_workspace, "run",
                               side_effect=lambda *a: calls.append(a) or 0):
            desktop_workspace.main([action, str(n)])
        return calls[0] if calls else None

    def test_on_desktop_one_a_digit_is_sways_own_number(self) -> None:
        self.assertEqual(self.resolve("switch", 3, focused=1),
                         ("workspace", "number", "3"))

    def test_on_desktop_two_the_same_digit_lands_in_that_band(self) -> None:
        self.assertEqual(self.resolve("switch", 3, focused=11),
                         ("workspace", "number", str(sway_num(2, 3))))

    def test_moving_a_container_uses_the_same_band(self) -> None:
        self.assertEqual(
            self.resolve("move", 2, focused=25),
            ("move", "container", "to", "workspace", "number", str(sway_num(3, 2))))

    def test_jumping_to_a_desktop_lands_on_its_first_slot(self) -> None:
        self.assertEqual(self.resolve("desktop", 3, focused=1),
                         ("workspace", "number", str(sway_num(3, 1))))

    def test_a_bad_invocation_reports_usage_instead_of_switching(self) -> None:
        for argv in ([], ["switch"], ["switch", "x"], ["wat", "1"]):
            with self.subTest(argv=argv):
                self.assertEqual(desktop_workspace.main(argv), 2)


if __name__ == "__main__":
    unittest.main()
