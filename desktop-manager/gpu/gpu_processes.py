#!/usr/bin/env python3
"""Processes popup rendered on the GPU.

Same behaviour as processes_popup.py — CPU-ordered process list, End
terminates — but rendered through libpopupgpu instead of GTK3. Sampling still
comes from process_list.ProcessSampler, unchanged.

Run it directly to feature-test alongside the GTK popup; Escape closes it.
"""
import os
import signal
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib

from process_list import ProcessSampler
from popup_gpu import GpuPopup

REFRESH_MS = 1500
MAX_ROWS = 400
BAR_HEIGHT = 30


def main():
    sampler = ProcessSampler()
    loop = GLib.MainLoop()

    def end_process(pid: int):
        try:
            os.kill(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        GLib.timeout_add(200, lambda: refresh() and False)

    popup = GpuPopup("processes-gpu", BAR_HEIGHT, on_end=end_process)
    popup.attach(GLib, on_closed=loop.quit)

    def refresh():
        procs = sampler.sample()[:MAX_ROWS]
        popup.set_rows((p.name, p.user or "?", p.pid, p.cpu_percent, p.mem_bytes)
                       for p in procs)
        return True

    refresh()
    GLib.timeout_add(REFRESH_MS, refresh)
    signal.signal(signal.SIGTERM, lambda *_: loop.quit())
    signal.signal(signal.SIGINT, lambda *_: loop.quit())
    loop.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
