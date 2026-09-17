"""ctypes binding for libpopupgpu, integrated into a GLib main loop.

The popup's logic stays in Python — sampling, sorting, business rules — and
only rendering and input live in C, so this can run inside popupd alongside
the GTK3 popups rather than replacing the daemon.
"""
import ctypes
import os
from collections import namedtuple

_LIB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "libpopupgpu.so")
lib = ctypes.CDLL(_LIB)

CLICK_CB = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_void_p)

lib.pg_open.argtypes = [ctypes.c_char_p, ctypes.c_int]; lib.pg_open.restype = ctypes.c_int
lib.pg_fd.restype = ctypes.c_int
lib.pg_running.restype = ctypes.c_int
lib.pg_dispatch.restype = ctypes.c_int
lib.pg_frames.restype = ctypes.c_long
lib.pg_clicks.restype = ctypes.c_int
lib.pg_set_click_cb.argtypes = [CLICK_CB, ctypes.c_void_p]
lib.pg_add_row.argtypes = ([ctypes.c_char_p] * 5 + [ctypes.c_int, ctypes.c_uint]
                           + [ctypes.c_char_p, ctypes.c_int])
lib.pg_set_layout.argtypes = [ctypes.c_int] * 8
lib.pg_set_header.argtypes = [ctypes.c_char_p] * 3
lib.pg_set_style.argtypes = [ctypes.c_int] + [ctypes.c_float] * 4 + [ctypes.c_int] * 2
lib.pg_set_font.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
lib.pg_add_icon.argtypes = [ctypes.c_uint]
lib.pg_resize.argtypes = [ctypes.c_int]

# Font slots, matching the enum in popupgpu.c.
F_TITLE, F_SUBTITLE, F_VALUE, F_META, F_BUTTON = 0, 1, 2, 3, 4

# Row flags, mirroring the enum in popupgpu.c.
SUB_ACCENT = 1 << 0     # subtitle in the accent colour (e.g. "connected")
ACTION_OFF = 1 << 1     # button drawn disabled and not clickable
ACTION_ALT = 1 << 2     # button in the "connected" style
VALUE_BUSY = 1 << 3
VALUE_HOT = 1 << 4

#: One list row. Only `title` is required; a popup that has no numeric columns
#: or no button simply leaves those empty. `action2` is a second button drawn
#: to the left of `action` -- a click on it reports `alt_id` instead of `id`,
#: so one callback still tells the two apart.
Row = namedtuple(
    "Row", "title subtitle value meta action id flags action2 alt_id")
Row.__new__.__defaults__ = ("", "", "", "", 0, 0, "", 0)

#: Geometry for a popup. `col_*` widths of 0 omit that column entirely, and
#: `header` of 0 drops the header row and its rule.
Layout = namedtuple(
    "Layout", "width height row_h row_gap col_value col_meta col_action header")
Layout.__new__.__defaults__ = (500, 408, 30, 2, 66, 84, 56, 1)


def _enc(value: str) -> bytes:
    return (value or "").encode("utf-8")


class GpuPopup:
    def __init__(self, namespace="popupgpu", margin_top=30, on_end=None,
                 layout=None, header=None, style=None, fonts=None, icons=None):
        # All of this must be set before the surface is created: the buffer
        # size and the glyph atlas are derived from it.
        if layout is not None:
            lib.pg_set_layout(*layout)
        if header is not None:
            lib.pg_set_header(*(_enc(h) for h in header))
        if style is not None:
            lib.pg_set_style(int(style["side_margin"]),
                             float(style["shell_radius"]),
                             float(style["row_radius"]),
                             float(style["btn_radius"]),
                             float(style["btn_h"]),
                             int(style.get("btn_auto", 0)),
                             int(style.get("btn_pad", 8)))
        for slot, (pattern, px, weight) in (fonts or {}).items():
            lib.pg_set_font(int(slot), _enc(pattern), int(px), int(weight))
        for codepoint in (icons or ()):
            lib.pg_add_icon(int(codepoint))
        rc = lib.pg_open(namespace.encode(), margin_top)
        if rc != 0:
            raise RuntimeError(f"pg_open failed: {rc}")
        self._on_end = on_end
        # Keep a reference: ctypes callbacks are garbage-collected otherwise.
        self._cb = CLICK_CB(self._clicked)
        lib.pg_set_click_cb(self._cb, None)

    def _clicked(self, pid, _user):
        if self._on_end:
            self._on_end(int(pid))

    def set_rows(self, rows):
        """rows: iterable of Row."""
        lib.pg_clear_rows()
        for r in rows:
            lib.pg_add_row(_enc(r.title), _enc(r.subtitle), _enc(r.value),
                           _enc(r.meta), _enc(r.action), int(r.id), int(r.flags),
                           _enc(r.action2), int(r.alt_id))
        lib.pg_commit_rows()

    def attach(self, GLib, on_closed=None):
        """Wire the wayland fd into the host GLib main loop.

        pg_dispatch returns the surface's running flag; when it drops (Escape,
        or the compositor closing the layer surface) we notify the host and
        drop the watch.
        """
        def pump(*_args):
            alive = lib.pg_dispatch()
            if alive <= 0:
                if on_closed:
                    on_closed()
                return False
            return True
        return GLib.unix_fd_add_full(
            GLib.PRIORITY_DEFAULT, lib.pg_fd(), GLib.IOCondition.IN, pump, None)

    def resize(self, height):
        """Grow or shrink the surface; these lists size to their content."""
        lib.pg_resize(int(height))

    def close(self):
        lib.pg_close()

    running = property(lambda self: bool(lib.pg_running()))
    frames  = property(lambda self: lib.pg_frames())
    clicks  = property(lambda self: lib.pg_clicks())
