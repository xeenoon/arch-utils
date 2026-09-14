"""ctypes binding for libpopupgpu, integrated into a GLib main loop.

The popup's logic stays in Python — sampling, sorting, business rules — and
only rendering and input live in C, so this can run inside popupd alongside
the GTK3 popups rather than replacing the daemon.
"""
import ctypes, os, sys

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
lib.pg_add_row.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int,
                           ctypes.c_float, ctypes.c_float]


class GpuPopup:
    def __init__(self, namespace="popupgpu", margin_top=30, on_end=None):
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
        """rows: iterable of (name, user, pid, cpu_percent, mem_bytes)."""
        lib.pg_clear_rows()
        for name, user, pid, cpu, mem in rows:
            lib.pg_add_row(name.encode()[:47], user.encode()[:31], int(pid),
                           ctypes.c_float(cpu), ctypes.c_float(mem / 1e6))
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

    def close(self):
        lib.pg_close()

    running = property(lambda self: bool(lib.pg_running()))
    frames  = property(lambda self: lib.pg_frames())
    clicks  = property(lambda self: lib.pg_clicks())
