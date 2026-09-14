#!/usr/bin/env python3
"""GPU-rendered processes popup, hosted by popupd like the GTK ones.

Renders through libpopupgpu (direct Wayland + layer-shell + EGL) instead of
GTK widgets, but presents the same surface popupd expects from a transient
popup: a css_provider, a "destroy" signal, show_all()/close()/get_visible().

The Gtk.Window here is never realised — it exists only to carry the signal and
the CSS provider. The visible surface is the GPU one.
"""

from __future__ import annotations

import os
import signal
import sys

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "gpu"))

from process_list import ProcessSampler
from popup_theme import BAR_HEIGHT

REFRESH_MS = 1500
MAX_ROWS = 400
# Set to 1 to log where the refresh time actually goes (sampler vs ctypes).
PROFILE = os.environ.get("POPUPGPU_PROFILE") == "1"


class ProcessesGpuPopup(Gtk.Window):
    def __init__(self, args):
        super().__init__(title="Processes (GPU)")
        self.args = args
        self._popup = None
        self._timer = 0
        self._watch = 0
        self._visible = False
        self._sampler = ProcessSampler()
        # popupd installs/uninstalls this around visibility; the GPU surface
        # does not use GTK styling, so an empty provider keeps that bookkeeping
        # working without affecting anything.
        self.css_provider = Gtk.CssProvider()

    # -- popupd contract -------------------------------------------------
    def show_all(self):
        if self._visible:
            return
        from popup_gpu import GpuPopup
        self._popup = GpuPopup("processes-gpu", BAR_HEIGHT, on_end=self.end_process)
        self._watch = self._popup.attach(GLib, on_closed=self.close)
        self._visible = True
        self.refresh()
        self._timer = GLib.timeout_add(REFRESH_MS, self.refresh)

    def get_visible(self):
        return self._visible

    def close(self, *_args):
        if not self._visible:
            return
        self._visible = False
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0
        if self._watch:
            GLib.source_remove(self._watch)
            self._watch = 0
        if self._popup is not None:
            self._popup.close()
            self._popup = None
        self.destroy()          # popupd's on_transient_destroyed clears the slot

    # -- content ---------------------------------------------------------
    def refresh(self):
        if not self._visible:
            return False
        if PROFILE:
            import time
            t0 = time.perf_counter()
            procs = self._sampler.sample()[:MAX_ROWS]
            t1 = time.perf_counter()
            self._push(procs)
            t2 = time.perf_counter()
            print(f"popupgpu: sample {(t1-t0)*1000:.2f}ms  "
                  f"ctypes push {(t2-t1)*1000:.2f}ms  rows={len(procs)}",
                  file=sys.stderr, flush=True)
        else:
            self._push(self._sampler.sample()[:MAX_ROWS])
        return True

    def _push(self, procs):
        self._popup.set_rows((p.name, p.user or "?", p.pid, p.cpu_percent,
                              p.mem_bytes) for p in procs)

    def end_process(self, pid: int):
        try:
            os.kill(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        GLib.timeout_add(200, lambda: self.refresh() and False)
