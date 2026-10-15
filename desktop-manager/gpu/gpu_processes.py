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

from process_list import ProcessSampler, format_bytes
from popup_gpu import GpuPopup, Layout, Row, VALUE_BUSY, VALUE_HOT

REFRESH_MS = 1500
MAX_ROWS = 400



def main():
    sampler = ProcessSampler()
    loop = GLib.MainLoop()

    def end_process(pid: int):
        try:
            os.kill(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        GLib.timeout_add(200, lambda: refresh() and False)

    popup = GpuPopup("processes-gpu", 27, on_end=end_process,
                     layout=Layout(), header=("Name", "CPU", "Memory"))
    popup.attach(GLib, on_closed=loop.quit)

    def refresh():
        procs = sampler.sample()[:MAX_ROWS]
        popup.set_rows(
            Row(title=p.name,
                subtitle=f"PID {p.pid} \u00b7 {p.user or '?'}",
                value=f"{p.cpu_percent:.1f}%",
                meta=format_bytes(p.mem_bytes),
                action="End", id=p.pid,
                flags=(VALUE_HOT if p.cpu_percent >= 50
                       else VALUE_BUSY if p.cpu_percent >= 10 else 0))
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
