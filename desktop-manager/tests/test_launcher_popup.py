"""Regression coverage for launcher processes and popup sizing."""

from __future__ import annotations

import subprocess
import unittest
from unittest.mock import patch

from launcher_popup import (
    DesktopApp,
    WrappingTextView,
    launch_desktop_app,
    set_scroller_content_height,
)


class LauncherProcessTests(unittest.TestCase):
    app = DesktopApp("sample.desktop", "Sample", "", "sample", ())

    @patch("launcher_popup.subprocess.run")
    def test_gui_children_cannot_hold_capture_pipes_open(self, run):
        run.return_value.returncode = 0
        self.assertEqual(launch_desktop_app(self.app), (True, ""))
        self.assertIs(run.call_args.kwargs["stdout"], subprocess.DEVNULL)
        self.assertIs(run.call_args.kwargs["stderr"], subprocess.DEVNULL)

    @patch("launcher_popup.subprocess.Popen")
    @patch("launcher_popup.subprocess.run", side_effect=subprocess.TimeoutExpired("gtk-launch", 3))
    def test_timeout_does_not_launch_a_second_copy(self, run, popen):
        self.assertFalse(launch_desktop_app(self.app)[0])
        popen.assert_not_called()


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
