#!/usr/bin/env python3
"""GPU-rendered processes popup, hosted by popupd like the GTK ones.

Renders through libpopupgpu (direct Wayland + layer-shell + EGL) instead of
GTK widgets, but presents the same surface popupd expects from a transient
popup: a css_provider, a "destroy" signal, show_all()/close()/get_visible().

The Gtk.Window here is never realised — it exists only to carry the signal and
the CSS provider. The visible surface is the GPU one.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "gpu"))

from process_list import ProcessSampler, format_bytes
from popup_theme import BAR_HEIGHT, BAR_OVERLAP

REFRESH_MS = 1500
MAX_ROWS = 400
BAR_ID = "mainbar"
POPUP_NAME = "processes-gpu"
ACTIVE_FILE = (f"{os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')}"
               "/waybar-popup-active")


def log(message: str) -> None:
    """Goes to popupd.log alongside popupd's own lines."""
    print(f"popupgpu: {message}", file=sys.stderr, flush=True)


def bar_is_visible() -> bool:
    result = subprocess.run(["swaymsg", "-t", "get_bar_config", BAR_ID, "-r"],
                            capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return True
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return True
    return payload.get("hidden_state") == "show" or payload.get("mode") == "dock"


# Set to 1 to log where the refresh time actually goes (sampler vs ctypes).
PROFILE = os.environ.get("POPUPGPU_PROFILE") == "1"


class ProcessesGpuPopup(Gtk.Window):
    def __init__(self, args):
        super().__init__(title="Processes (GPU)")
        self.args = args
        self._popup = None
        self._timer = 0
        self._watch = 0
        self._bar_watch = 0
        self._bar_tick = 0
        self._visible = False
        self._closed = False
        self._sampler = ProcessSampler()
        # popupd installs/uninstalls this around visibility; the GPU surface
        # does not use GTK styling, so an empty provider keeps that bookkeeping
        # working without affecting anything.
        self.css_provider = Gtk.CssProvider()

    # -- popupd contract -------------------------------------------------
    def show_all(self):
        if self._visible:
            log("show_all: already visible, ignoring")
            return
        # Reset the close guard: popupd hands back the same window object if
        # on_transient_destroyed never cleared the slot, and a stale _closed
        # would make every later close() a no-op - leaving the tray lit.
        self._closed = False
        log("show_all: opening")
        from popup_gpu import GpuPopup
        try:
            from popup_gpu import Layout
            self._popup = GpuPopup(
                POPUP_NAME, BAR_HEIGHT - BAR_OVERLAP, on_end=self.end_process,
                layout=Layout(width=500, height=408, row_h=30, row_gap=2,
                              col_value=66, col_meta=84, col_action=56,
                              header=1),
                header=("Name", "CPU", "Memory"))
        except Exception:
            # show_popup() already lit the tray icon; don't strand it.
            self.release_highlight()
            raise
        self._watch = self._popup.attach(GLib, on_closed=self.on_surface_closed)
        self._visible = True
        self.refresh()
        self._timer = GLib.timeout_add(REFRESH_MS, self.refresh)
        self._bar_watch = GLib.timeout_add(200, self.watch_bar)

    def watch_bar(self):
        """Self-dismiss like the GTK popups do.

        Every other popup runs this; without it the GPU popup outlives the bar
        and the tray highlight stays lit after the popup is gone. The active
        file is a cheap read on the 0.2s beat, the bar query forks swaymsg so
        it runs once a second.
        """
        if not self._visible:
            return False
        try:
            active = Path(ACTIVE_FILE).read_text(encoding="utf-8").strip()
        except OSError:
            active = POPUP_NAME
        if active and active != POPUP_NAME:
            log(f"watch_bar: active file says {active!r}, closing")
            self.close()
            return False
        if self._bar_tick % 5 == 0 and not bar_is_visible():
            log("watch_bar: bar hidden, closing")
            self.close()
            return False
        self._bar_tick += 1
        return True

    def on_surface_closed(self):
        """The fd source returned False, so GLib has already dropped it."""
        self._watch = 0
        self.close()

    def release_highlight(self):
        """Mirror popupd's on_transient_destroyed so the icon can never stay
        lit without us: clear the active file if it still names this popup."""
        try:
            with open(ACTIVE_FILE, encoding="utf-8") as fh:
                holder = fh.read().strip()
        except OSError:
            log("release_highlight: active file already gone")
            return
        if holder != POPUP_NAME:
            log(f"release_highlight: active file holds {holder!r}, leaving it")
            return
        try:
            os.remove(ACTIVE_FILE)
            log("release_highlight: cleared")
        except OSError:
            pass

    def get_visible(self):
        return self._visible

    def close(self, *_args):
        # Guard on a dedicated flag, not on _visible: if teardown ever fails
        # part-way, destroy() must still run or popupd never learns the popup
        # is gone and the tray icon stays highlighted for good.
        if self._closed:
            log("close: already closed, ignoring")
            return
        log("close: tearing down")
        self._closed = True
        self._visible = False
        for attr in ("_timer", "_watch", "_bar_watch"):
            source_id = getattr(self, attr)
            setattr(self, attr, 0)
            if source_id:
                try:
                    GLib.source_remove(source_id)
                except (ValueError, TypeError):
                    pass        # already dropped itself by returning False
        try:
            if self._popup is not None:
                self._popup.close()
        finally:
            self._popup = None
            self.release_highlight()
            self.destroy()      # popupd's on_transient_destroyed clears the slot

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
        from popup_gpu import Row, VALUE_BUSY, VALUE_HOT
        self._popup.set_rows(
            Row(title=p.name,
                subtitle=f"PID {p.pid} \u00b7 {p.user or '?'}",
                value=f"{p.cpu_percent:.1f}%",
                # format_bytes is what the GTK popup uses, so "0 B" and
                # "1.2 GB" render the same rather than always "MB".
                meta=format_bytes(p.mem_bytes),
                action="End",
                id=p.pid,
                flags=(VALUE_HOT if p.cpu_percent >= 50
                       else VALUE_BUSY if p.cpu_percent >= 10 else 0))
            for p in procs)

    def end_process(self, pid: int):
        try:
            os.kill(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        GLib.timeout_add(200, lambda: self.refresh() and False)
