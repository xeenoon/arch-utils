#!/usr/bin/env python3
"""Regression coverage for launcher popup sizing."""

from __future__ import annotations

import unittest

from launcher_popup import WrappingTextView, set_scroller_content_height


class ConstraintCheckingScroller:
    def __init__(self, height: int) -> None:
        self.minimum = height
        self.maximum = height
        self.size_request = None

    def set_min_content_height(self, height: int) -> None:
        if height != -1 and self.maximum != -1 and height > self.maximum:
            raise AssertionError("minimum exceeds maximum")
        self.minimum = height

    def set_max_content_height(self, height: int) -> None:
        if height != -1 and self.minimum != -1 and height < self.minimum:
            raise AssertionError("maximum is below minimum")
        self.maximum = height

    def set_size_request(self, width: int, height: int) -> None:
        self.size_request = (width, height)


class LauncherPopupSizingTests(unittest.TestCase):
    def test_wrapping_text_view_does_not_request_content_width(self) -> None:
        self.assertEqual(
            WrappingTextView.do_get_preferred_width(None),
            (0, 0),
        )
        self.assertEqual(
            WrappingTextView.do_get_preferred_width_for_height(None, 120),
            (0, 0),
        )

    def test_scroller_constraints_can_grow(self) -> None:
        scroller = ConstraintCheckingScroller(58)

        set_scroller_content_height(scroller, 120)

        self.assertEqual((scroller.minimum, scroller.maximum), (120, 120))
        self.assertEqual(scroller.size_request, (-1, 120))

    def test_scroller_constraints_can_shrink(self) -> None:
        scroller = ConstraintCheckingScroller(120)

        set_scroller_content_height(scroller, 58)

        self.assertEqual((scroller.minimum, scroller.maximum), (58, 58))
        self.assertEqual(scroller.size_request, (-1, 58))


if __name__ == "__main__":
    unittest.main()
