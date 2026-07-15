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
