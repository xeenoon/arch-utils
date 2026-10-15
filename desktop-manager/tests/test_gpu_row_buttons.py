"""A row can carry two action buttons, and a click tells them apart.

The bluetooth list needs "Forget" beside "Reconnect": a bond the remote end
has dropped can only be cleared from the row it belongs to. Both buttons come
off one row through one click callback, so what matters is that the hit test
keeps them apart -- pressing Forget must never report the id that connects.

No compositor needed, like test_gpu_hover_pin: the geometry, the model and
the hit testing are all live before pg_open(), and the pg_test_* hooks drive
the same handlers the Wayland callbacks do.
"""
import ctypes
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "gpu"))

WIDTH, HEIGHT = 500, 408
ROW_H, ROW_GAP = 30, 2
SIDE_MARGIN = 16
AWAY = -1.0                     # pointer outside the surface
NEITHER, PRIMARY, SECONDARY = 0, 1, 2

ACTION_OFF = 1 << 1


@pytest.fixture
def lib():
    from popup_gpu import lib
    for name, args, ret in (
            ("pg_test_motion", [ctypes.c_double] * 2, None),
            ("pg_test_button", [ctypes.c_int], None),
            ("pg_test_hover_button", [], ctypes.c_int),
            ("pg_geom", [ctypes.POINTER(ctypes.c_float)] * 4, None)):
        getattr(lib, name).argtypes = args
        if ret is not None:
            getattr(lib, name).restype = ret
    # The bluetooth popup's shape: no numeric columns, no header, and buttons
    # sized to their labels rather than given a fixed column.
    lib.pg_set_layout(WIDTH, HEIGHT, ROW_H, ROW_GAP, 0, 0, 0, 0)
    lib.pg_set_style(SIDE_MARGIN, 24.0, 8.0, 6.0, 24.0, 1, 8)
    yield lib
    lib.pg_test_motion(AWAY, AWAY)      # never leave a hover behind
    lib.pg_clear_rows()
    lib.pg_commit_rows()
    # The library is a singleton shared with every other test in this
    # process, so hand back the defaults it was loaded with.
    lib.pg_set_layout(WIDTH, HEIGHT, ROW_H, ROW_GAP, 66, 84, 56, 1)
    lib.pg_set_style(SIDE_MARGIN, 10.0, 7.0, 5.0, 22.0, 0, 8)


def commit(lib, action=b"Reconnect", action2=b"Forget", flags=0):
    """One device row, with whichever buttons the case under test wants."""
    lib.pg_clear_rows()
    lib.pg_add_row(b"WH-XB910N", b"paired", b"", b"", action, 1, flags,
                   action2, 2)
    lib.pg_commit_rows()


def row_span(lib):
    """The x range a row covers, read off the live layout."""
    v = [ctypes.c_float() for _ in range(4)]
    lib.pg_geom(*[ctypes.byref(x) for x in v])
    return v[3].value, WIDTH - SIDE_MARGIN


def sweep(lib):
    """What the pointer is over at every x across the first row."""
    left, right = row_span(lib)
    v = [ctypes.c_float() for _ in range(4)]
    lib.pg_geom(*[ctypes.byref(x) for x in v])
    y = v[0].value + ROW_H / 2
    seen = []
    for x in range(int(left), int(right)):
        lib.pg_test_motion(float(x), y)
        seen.append((x, lib.pg_test_hover_button()))
    return seen


def regions(seen):
    """Each run of one hover state, as (state, first x, last x)."""
    out = []
    for x, state in seen:
        if out and out[-1][0] == state:
            out[-1][2] = x
        else:
            out.append([state, x, x])
    return [tuple(r) for r in out]


def click_at(lib, x, y):
    """Press and release at one point; returns the id the popup reported."""
    lib.pg_test_motion(x, y)
    lib.pg_test_button(1)
    lib.pg_test_button(0)


@pytest.fixture
def clicks(lib):
    """Record the ids pg_on_click hands out, the way the popup receives them."""
    from popup_gpu import CLICK_CB
    seen = []
    cb = CLICK_CB(lambda row_id, _user: seen.append(int(row_id)))
    lib.pg_set_click_cb(cb, None)
    yield seen
    lib.pg_set_click_cb(CLICK_CB(0), None)


def button_x(lib, which):
    """The middle of one of the row's two buttons."""
    for state, first, last in regions(sweep(lib)):
        if state == which:
            return (first + last) / 2.0
    raise AssertionError(f"no button {which} in the row")


def row_y(lib):
    v = [ctypes.c_float() for _ in range(4)]
    lib.pg_geom(*[ctypes.byref(x) for x in v])
    return v[0].value + ROW_H / 2


def test_both_buttons_are_hittable(lib):
    commit(lib)

    states = {state for state, _, _ in regions(sweep(lib))}

    assert states == {NEITHER, PRIMARY, SECONDARY}


def test_the_second_button_sits_left_of_the_first(lib):
    commit(lib)

    order = [state for state, _, _ in regions(sweep(lib)) if state != NEITHER]

    assert order == [SECONDARY, PRIMARY], "Forget belongs left of Reconnect"


def test_the_buttons_do_not_overlap(lib):
    commit(lib)

    runs = regions(sweep(lib))
    secondary = next(r for r in runs if r[0] == SECONDARY)
    primary = next(r for r in runs if r[0] == PRIMARY)

    assert secondary[2] < primary[1], "a gap must separate the two buttons"


def test_a_row_with_one_button_has_only_the_first(lib):
    commit(lib, action2=b"")

    states = {state for state, _, _ in regions(sweep(lib))}

    assert states == {NEITHER, PRIMARY}


def test_a_disabled_row_offers_neither_button(lib):
    commit(lib, action=b"Connecting...", flags=ACTION_OFF)

    states = {state for state, _, _ in regions(sweep(lib))}

    assert states == {NEITHER}, "a row mid-action is not clickable at all"


def test_clicking_the_second_button_reports_its_own_id(lib, clicks):
    commit(lib)

    click_at(lib, button_x(lib, SECONDARY), row_y(lib))

    assert clicks == [2], "Forget must not report the id that connects"


def test_clicking_the_first_button_reports_the_row_id(lib, clicks):
    commit(lib)

    click_at(lib, button_x(lib, PRIMARY), row_y(lib))

    assert clicks == [1]


def test_a_press_that_slides_onto_the_other_button_fires_nothing(lib, clicks):
    commit(lib)
    y = row_y(lib)
    lib.pg_test_motion(button_x(lib, SECONDARY), y)
    lib.pg_test_button(1)

    lib.pg_test_motion(button_x(lib, PRIMARY), y)   # slid off Forget
    lib.pg_test_button(0)

    assert clicks == [], "releasing elsewhere must cancel, not switch action"
