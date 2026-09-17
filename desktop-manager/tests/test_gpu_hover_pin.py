"""The hovered row holds its place while the list re-sorts underneath it.

A process list re-sorted by CPU every 1.5s moves rows out from under the
pointer — you read one, and by the time you reach for End it is three rows
up and you kill something else. So whichever row the pointer is on is
pinned to its slot until the pointer leaves it.

No compositor needed: the library's geometry, model and hit testing are all
live before pg_open(), and the pg_test_* hooks drive the same handlers the
Wayland callbacks do.
"""
import ctypes
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "gpu"))

ROW_H, ROW_GAP = 30, 2
PITCH = ROW_H + ROW_GAP
AWAY = -1.0                     # pointer outside the surface


@pytest.fixture
def lib():
    from popup_gpu import lib
    for name, args, ret in (
            ("pg_test_motion", [ctypes.c_double] * 2, None),
            ("pg_test_slot_id", [ctypes.c_int], ctypes.c_int),
            ("pg_test_slots", [], ctypes.c_int),
            ("pg_test_hover_row", [], ctypes.c_int),
            ("pg_geom", [ctypes.POINTER(ctypes.c_float)] * 4, None)):
        getattr(lib, name).argtypes = args
        if ret is not None:
            getattr(lib, name).restype = ret
    lib.pg_set_layout(500, 408, ROW_H, ROW_GAP, 66, 84, 56, 1)
    yield lib
    lib.pg_test_motion(AWAY, AWAY)      # never leave a pin behind
    lib.pg_clear_rows()
    lib.pg_commit_rows()


def commit(lib, ids):
    lib.pg_clear_rows()
    for i in ids:
        lib.pg_add_row(f"proc-{i}".encode(), b"user", b"0.0%", b"1.0 MB",
                       b"End", i, 0, b"", 0)
    lib.pg_commit_rows()


def list_top(lib):
    v = [ctypes.c_float() for _ in range(4)]
    lib.pg_geom(*[ctypes.byref(x) for x in v])
    return v[0].value


def hover_slot(lib, slot):
    """Put the pointer over the middle of a display slot's label area."""
    lib.pg_test_motion(60.0, list_top(lib) + slot * PITCH + ROW_H / 2)


def shown(lib, count=None):
    """The ids in display order; -1 for a slot left standing empty."""
    return [lib.pg_test_slot_id(i)
            for i in range(count if count is not None else lib.pg_test_slots())]


def test_the_hovered_row_is_the_highlighted_one(lib):
    commit(lib, range(100, 110))
    hover_slot(lib, 3)

    assert lib.pg_test_hover_row() == 3


def test_an_untouched_list_is_shown_in_the_order_it_was_given(lib):
    commit(lib, range(100, 110))

    assert shown(lib) == list(range(100, 110))


def test_a_resort_under_the_pointer_leaves_the_hovered_row_alone(lib):
    commit(lib, range(100, 110))
    hover_slot(lib, 3)                       # id 103

    commit(lib, reversed(range(100, 110)))

    assert lib.pg_test_slot_id(3) == 103
    # Everything else falls in around it, in the order it was committed.
    assert shown(lib) == [109, 108, 107, 103, 106, 105, 104, 102, 101, 100]


def test_the_pinned_row_stays_put_when_the_list_shrinks_past_it(lib):
    """Hovering the 9th of ten rows, then only six are left: the row under
    the pointer does not get dragged up to meet them."""
    commit(lib, range(100, 110))
    hover_slot(lib, 8)                       # id 108

    commit(lib, [100, 101, 102, 103, 104, 108])

    assert lib.pg_test_slot_id(8) == 108
    assert shown(lib) == [100, 101, 102, 103, 104, -1, -1, -1, 108]


def test_the_gaps_left_behind_hover_nothing(lib):
    commit(lib, range(100, 110))
    hover_slot(lib, 8)
    commit(lib, [100, 101, 102, 103, 104, 108])

    hover_slot(lib, 6)                       # into a gap

    assert lib.pg_test_hover_row() == -1


def test_leaving_a_gap_puts_the_list_back_in_order(lib):
    commit(lib, range(100, 110))
    hover_slot(lib, 8)
    commit(lib, [100, 101, 102, 103, 104, 108])

    hover_slot(lib, 6)

    assert shown(lib) == [100, 101, 102, 103, 104, 108]


def test_moving_away_releases_the_row(lib):
    commit(lib, range(100, 110))
    hover_slot(lib, 3)
    commit(lib, reversed(range(100, 110)))

    lib.pg_test_motion(AWAY, AWAY)

    assert lib.pg_test_hover_row() == -1
    assert shown(lib) == list(reversed(range(100, 110)))


def test_a_row_that_ends_while_hovered_is_not_kept_alive(lib):
    """Pinning holds a place, not a process: End the hovered one and the
    list closes over it."""
    commit(lib, range(100, 110))
    hover_slot(lib, 3)

    commit(lib, [i for i in range(100, 110) if i != 103])

    assert shown(lib) == [100, 101, 102, 104, 105, 106, 107, 108, 109]


def test_the_row_that_lands_under_the_pointer_takes_over_the_pin(lib):
    """Whichever row is under the pointer is the pinned one, including the
    one that slid in when the last one ended."""
    commit(lib, range(100, 110))
    hover_slot(lib, 3)
    commit(lib, [i for i in range(100, 110) if i != 103])
    assert lib.pg_test_hover_row() == 3      # now showing 104

    commit(lib, reversed([i for i in range(100, 110) if i != 103]))

    assert lib.pg_test_slot_id(3) == 104
