#!/usr/bin/env python3
"""Unit coverage for contiguous numeric workspace renumbering."""

from __future__ import annotations

import unittest

from workspace_compactor import compact_commands


class WorkspaceCompactorTests(unittest.TestCase):
    def test_closes_a_gap_by_renaming_later_workspaces_in_order(self) -> None:
        workspaces = [
            {"num": 1, "name": "1"},
            {"num": 3, "name": "3"},
            {"num": 4, "name": "4"},
        ]

        self.assertEqual(
            compact_commands(workspaces),
            ["rename workspace 3 to 2", "rename workspace 4 to 3"],
        )

    def test_keeps_named_and_non_positive_workspaces_out_of_renumbering(self) -> None:
        workspaces = [
            {"num": 1, "name": "1"},
            {"num": 3, "name": "3: code"},
            {"num": -1, "name": "__i3_scratch"},
            {"num": 4, "name": "4"},
        ]

        self.assertEqual(compact_commands(workspaces), ["rename workspace 4 to 2"])

    def test_does_nothing_when_numeric_workspaces_are_already_contiguous(self) -> None:
        self.assertEqual(
            compact_commands([{"num": 1, "name": "1"}, {"num": 2, "name": "2"}]),
            [],
        )


if __name__ == "__main__":
    unittest.main()


class BandAwareCompactionTests(unittest.TestCase):
    """Each desktop owns a band of sway's numbering, so gaps must close
    inside a band and never across one."""

    @staticmethod
    def ws(*nums):
        return [{"num": n, "name": str(n)} for n in nums]

    def test_a_gap_in_a_later_band_closes_within_that_band(self) -> None:
        self.assertEqual(compact_commands(self.ws(1, 2, 11, 13)),
                         ["rename workspace 13 to 12"])

    def test_a_workspace_never_migrates_between_desktops(self) -> None:
        """The bug this guards: compacting globally renames desktop 2's
        first workspace (11) down to 3, silently moving it to desktop 1
        because an unrelated workspace closed."""
        self.assertEqual(compact_commands(self.ws(1, 2, 11, 12)), [])

    def test_closing_a_gap_on_one_desktop_leaves_the_others_alone(self) -> None:
        self.assertEqual(compact_commands(self.ws(1, 3, 11, 12)),
                         ["rename workspace 3 to 2"])

    def test_a_band_compacts_down_to_its_own_first_number(self) -> None:
        self.assertEqual(compact_commands(self.ws(1, 13, 15)),
                         ["rename workspace 13 to 11",
                          "rename workspace 15 to 12"])

    def test_a_third_desktop_compacts_independently(self) -> None:
        self.assertEqual(compact_commands(self.ws(1, 11, 23)),
                         ["rename workspace 23 to 21"])
