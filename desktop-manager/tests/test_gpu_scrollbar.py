"""Scrollbar interaction tests for the GPU popup.

wlroots will not let a script inject a wl_pointer axis event, and it delivers
warped motion out of order with button events, so neither scrolling nor
dragging can be driven through swaymsg. These drive the real handlers through
pg_test_* shims instead, which is the only way this logic gets covered.

Needs a wayland display (the popup really opens); skipped without one.
"""
import ctypes
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "gpu"))

pytestmark = pytest.mark.skipif(
    not os.environ.get("WAYLAND_DISPLAY"),
    reason="needs a wayland session")


@pytest.fixture
def popup():
    from popup_gpu import GpuPopup, Layout, Row, lib
    lib.pg_test_motion.argtypes = [ctypes.c_double, ctypes.c_double]
    lib.pg_test_button.argtypes = [ctypes.c_int]
    lib.pg_test_scroll.restype = ctypes.c_float
    lib.pg_test_dragging.restype = ctypes.c_int
    lib.pg_scroll_max.restype = ctypes.c_float
    lib.pg_geom.argtypes = [ctypes.POINTER(ctypes.c_float)] * 4
    p = GpuPopup("test-scrollbar", 27, layout=Layout(),
                 header=("Name", "CPU", "Memory"))
    p.set_rows(Row(title=f"proc-{i}", subtitle="user", value="0.0%",
                   meta="1.0 MB", action="End", id=1000 + i)
               for i in range(300))
    yield p, lib
    p.close()


def geom(lib):
    """Read the live layout out of the library; it tracks the GTK box model."""
    v = [ctypes.c_float() for _ in range(4)]
    lib.pg_geom(*[ctypes.byref(x) for x in v])
    return tuple(x.value for x in v)   # list_top, list_h, sbar_cx, row_x


def test_list_is_scrollable(popup):
    _, lib = popup
    assert lib.pg_scroll_max() > 0, "300 rows should overflow the viewport"


def test_drag_thumb_scrolls(popup):
    _, lib = popup
    LIST_TOP, LIST_H, THUMB_X, _ = geom(lib)
    lib.pg_test_motion(THUMB_X, LIST_TOP + 5)      # onto the thumb
    lib.pg_test_button(1)
    assert lib.pg_test_dragging() == 1, "press on thumb must start a drag"
    lib.pg_test_motion(THUMB_X, LIST_TOP + 200)    # drag down
    moved = lib.pg_test_scroll()
    lib.pg_test_button(0)
    assert lib.pg_test_dragging() == 0, "release must end the drag"
    assert moved > 0, f"drag should scroll the list, got {moved}"


def test_drag_clamps_at_ends(popup):
    _, lib = popup
    LIST_TOP, LIST_H, THUMB_X, _ = geom(lib)
    lib.pg_test_motion(THUMB_X, LIST_TOP + 5)
    lib.pg_test_button(1)
    lib.pg_test_motion(THUMB_X, LIST_TOP + LIST_H * 4)   # far past the bottom
    assert lib.pg_test_scroll() == pytest.approx(lib.pg_scroll_max(), rel=1e-3)
    lib.pg_test_motion(THUMB_X, LIST_TOP - LIST_H * 4)   # far above the top
    assert lib.pg_test_scroll() == 0
    lib.pg_test_button(0)


def test_trough_click_jumps(popup):
    _, lib = popup
    LIST_TOP, LIST_H, THUMB_X, _ = geom(lib)
    lib.pg_test_motion(THUMB_X, LIST_TOP + LIST_H - 20)  # trough, near bottom
    lib.pg_test_button(1)
    jumped = lib.pg_test_scroll()
    lib.pg_test_button(0)
    assert jumped > 0, "clicking the trough should jump the view"


def test_row_click_is_not_a_drag(popup):
    _, lib = popup
    LIST_TOP, _, _, ROW_X = geom(lib)
    lib.pg_test_motion(ROW_X, LIST_TOP + 10)       # over a row, not the bar
    lib.pg_test_button(1)
    assert lib.pg_test_dragging() == 0, "row press must not start a drag"
    lib.pg_test_button(0)


def test_scroll_survives_a_shrinking_list(popup):
    """A bluetooth scan that briefly drops a device must not reset the view.

    The list shrinking makes scroll_max 0, so clamping the live value would
    throw the position away; it has to be re-derived from what the user asked
    for once the rows come back.
    """
    from popup_gpu import Row
    p, lib = popup
    full = [Row(title=f"dev-{i}", subtitle="x", value="0.0%", meta="1.0 MB",
                action="End", id=i) for i in range(300)]
    p.set_rows(full)
    bottom = lib.pg_scroll_max()
    lib.pg_scroll_by(ctypes.c_float(9999))
    assert lib.pg_test_scroll() == pytest.approx(bottom, rel=1e-3)

    p.set_rows(full[:2])                       # a refresh loses almost everything
    assert lib.pg_test_scroll() == 0           # nothing to scroll: clamped

    p.set_rows(full)                           # and they come back
    assert lib.pg_test_scroll() == pytest.approx(bottom, rel=1e-3), \
        "scroll position was lost when the list shrank"
