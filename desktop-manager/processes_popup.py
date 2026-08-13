#!/usr/bin/env python3
"""Layer-shell process monitor: all processes, scrollable, by CPU usage.

Windows Task Manager in spirit — a fixed header (Name / CPU / Memory)
over a scrollable list sorted by CPU — dressed in the same Mocha popup
shell as the wifi/usb/bluetooth popups (rounded shoulder, #494D64 body,
#232634 rows). Hosted inside popupd like the other transient popups.
"""

from __future__ import annotations

import argparse
import math
import os
from pathlib import Path
import signal
import subprocess
import threading
import time

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, GLib, Gtk, GtkLayerShell, Pango

from process_list import ProcessInfo, ProcessSampler, format_bytes


BAR_HEIGHT = 30
BAR_ID = "mainbar"
POPUP_NAME = "processes"
ACTIVE_FILE = f"{os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')}/waybar-popup-active"
ROW_HEIGHT = 30
ROW_SPACING = 2
HEADER_HEIGHT = 24
BODY_WIDTH = 470
SIDE_INSET = 24
SHOULDER_H = 22
WINDOW_WIDTH = BODY_WIDTH + SIDE_INSET * 2
CONTENT_MARGIN_TOP = SHOULDER_H + 6
CONTENT_MARGIN_BOTTOM = 7
CONTENT_SPACING = 4
CONTENT_SIDE_MARGIN = SIDE_INSET + 7
CONTENT_WIDTH = WINDOW_WIDTH - CONTENT_SIDE_MARGIN * 2
REFRESH_MS = 1500
# Column widths inside a row (name column takes the remaining space).
CPU_COL_WIDTH = 66
MEM_COL_WIDTH = 84
END_COL_WIDTH = 56

DUMMY_PROCESSES = [
    ProcessInfo(1421, "firefox", 38.4, 1_284_000_000, "user"),
    ProcessInfo(880, "Xorg", 12.1, 214_000_000, "user"),
    ProcessInfo(2033, "code", 9.7, 642_000_000, "user"),
    ProcessInfo(311, "pipewire", 3.2, 41_000_000, "user"),
    ProcessInfo(1002, "sway", 2.8, 96_000_000, "user"),
    ProcessInfo(1550, "waybar", 1.4, 58_000_000, "user"),
    ProcessInfo(77, "systemd", 0.6, 12_000_000, "root"),
    ProcessInfo(2410, "python3", 0.3, 33_000_000, "user"),
]


def popup_geometry(row_count: int, output_height: int) -> tuple[int, int]:
    """Return (list viewport height, total window height) for the content.

    The whole popup — shoulder, header, rows — is capped at half the
    focused output; extra rows scroll inside the viewport.
    """
    rows = max(1, row_count)
    desired_list_height = rows * ROW_HEIGHT + max(0, rows - 1) * ROW_SPACING
    fixed_height = (CONTENT_MARGIN_TOP + CONTENT_MARGIN_BOTTOM
                    + HEADER_HEIGHT + CONTENT_SPACING)
    height_cap = max(fixed_height + ROW_HEIGHT, output_height // 2)
    list_height = min(desired_list_height, height_cap - fixed_height)
    return list_height, fixed_height + list_height


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dummy", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--x", type=int)
    parser.add_argument("--y", type=int)
    parser.add_argument("--center-bar", action="store_true")
    parser.add_argument("--hosted", action="store_true")
    return parser.parse_args()


def focused_output_rect():
    result = subprocess.run(["swaymsg", "-t", "get_outputs"],
                            capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return None
    import json
    try:
        outputs = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    output = next((item for item in outputs if item.get("focused")), None)
    if output is None:
        output = next((item for item in outputs if item.get("active")), None)
    if not output:
        return None
    rect = output["rect"]
    return rect["x"], rect["y"], rect["width"], rect["height"]


def bar_is_visible() -> bool:
    result = subprocess.run(["swaymsg", "-t", "get_bar_config", BAR_ID, "-r"],
                            capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return True
    import json
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return True
    return payload.get("hidden_state") == "show" or payload.get("mode") == "dock"


class ProcessesPopup(Gtk.Window):
    def __init__(self, args):
        super().__init__(title="Processes")
        self.args = args
        self._hosted = bool(args.hosted)
        self._closing = False
        self._refreshing = False
        self._sampler = ProcessSampler()
        self._processes: list[ProcessInfo] = list(DUMMY_PROCESSES) if args.dummy else []
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_app_paintable(True)
        self.set_type_hint(Gdk.WindowTypeHint.POPUP_MENU)
        self.connect("destroy", self.on_destroy)
        self.connect("key-press-event", self.on_key_press)
        visual = self.get_screen().get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)

        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.TOP)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.ON_DEMAND)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.TOP, True)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.LEFT, True)

        header = self.make_header()

        self.list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                                spacing=ROW_SPACING)
        self.scroller = Gtk.ScrolledWindow()
        self.scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroller.set_overlay_scrolling(False)
        self.scroller.add(self.list_box)
        self.scroller.get_style_context().add_class("popup-scroller")

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                          spacing=CONTENT_SPACING)
        content.set_margin_top(CONTENT_MARGIN_TOP)
        content.set_margin_bottom(CONTENT_MARGIN_BOTTOM)
        content.set_margin_start(CONTENT_SIDE_MARGIN)
        content.set_margin_end(CONTENT_SIDE_MARGIN)
        content.pack_start(header, False, False, 0)
        content.pack_start(self.scroller, False, False, 0)

        self.shell = Gtk.DrawingArea()
        self.shell.connect("draw", self.on_draw)
        overlay = Gtk.Overlay()
        overlay.add(self.shell)
        overlay.add_overlay(content)
        overlay.set_overlay_pass_through(content, False)
        self.add(overlay)

        self.apply_css()
        self.position_window()
        self.populate(self._processes)
        if not args.dummy:
            self.refresh()
        GLib.timeout_add(REFRESH_MS, self.periodic_refresh)
        if not args.dummy:
            threading.Thread(target=self.watch_bar, daemon=True).start()

    # -- chrome ----------------------------------------------------------

    def make_header(self):
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.get_style_context().add_class("proc-header")
        header.set_size_request(-1, HEADER_HEIGHT)

        name = Gtk.Label(label="Name")
        name.set_xalign(0)
        name.set_hexpand(True)
        name.get_style_context().add_class("col-head")
        header.pack_start(name, True, True, 0)

        cpu = Gtk.Label(label="CPU")
        cpu.set_xalign(1)
        cpu.set_size_request(CPU_COL_WIDTH, -1)
        cpu.get_style_context().add_class("col-head")
        header.pack_start(cpu, False, False, 0)

        mem = Gtk.Label(label="Memory")
        mem.set_xalign(1)
        mem.set_size_request(MEM_COL_WIDTH, -1)
        mem.get_style_context().add_class("col-head")
        header.pack_start(mem, False, False, 0)

        spacer = Gtk.Label(label="")
        spacer.set_size_request(END_COL_WIDTH, -1)
        header.pack_start(spacer, False, False, 0)
        return header

    def on_destroy(self, *_args):
        self._closing = True
        if not self._hosted:
            Gtk.main_quit()

    def on_key_press(self, _widget, event):
        if event.keyval == Gdk.KEY_Escape:
            self.close()
            return True
        return False

    def on_draw(self, widget, cr):
        w, h = float(widget.get_allocated_width()), float(widget.get_allocated_height())
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        radius, body_left, body_right = 15.0, float(SIDE_INSET), w - SIDE_INSET
        cr.new_path()
        cr.move_to(radius, 0); cr.line_to(w - radius, 0); cr.arc(w - radius, radius, radius, -math.pi / 2, 0)
        cr.line_to(w, SHOULDER_H); cr.line_to(body_right, SHOULDER_H); cr.line_to(body_right, h - 8)
        cr.arc(body_right - 8, h - 8, 8, 0, math.pi / 2); cr.line_to(body_left + 8, h)
        cr.arc(body_left + 8, h - 8, 8, math.pi / 2, math.pi); cr.line_to(body_left, SHOULDER_H)
        cr.line_to(0, SHOULDER_H); cr.line_to(0, radius); cr.arc(radius, radius, radius, math.pi, 3 * math.pi / 2); cr.close_path()
        cr.set_source_rgba(0x49 / 255, 0x4D / 255, 0x64 / 255, 1); cr.fill_preserve()
        cr.set_source_rgba(0, 0, 0, .35); cr.set_line_width(1); cr.stroke()
        return False

    def apply_css(self):
        provider = Gtk.CssProvider()
        provider.load_from_data(b"""
        window, .popup-scroller, .popup-scroller viewport { background: transparent; background-image: none; }
        label { color: #cdd6f4; }
        .proc-header { padding: 0 6px 0 8px; border-bottom: 1px solid #383b4d; }
        .col-head { color: #96cdfb; font: 600 9px "Adwaita Sans"; }
        .proc-row { background: #232634; border-radius: 7px; padding: 0 6px 0 8px; }
        .proc-name { color: #f5f5f5; font: 600 10px "Adwaita Sans"; }
        .proc-pid { color: #7f849c; font: 9px "Adwaita Mono", monospace; }
        .proc-cpu { color: #cdd6f4; font: 600 10px "Adwaita Mono", monospace; }
        .proc-cpu.busy { color: #f9e2af; }
        .proc-cpu.hot { color: #f38ba8; }
        .proc-mem { color: #aeb6c8; font: 10px "Adwaita Mono", monospace; }
        .empty { color: #aeb6c8; font: 600 10px "Adwaita Sans"; }
        button.end { background: #4c566a; color: #f5f5f5; border-radius: 5px; border: 1px solid transparent; box-shadow: none; padding: 1px 8px; min-height: 18px; font: 600 9px "Adwaita Sans"; }
        button.end:hover { background: #7d3b48; color: #ffe1e6; }
        button.end:focus, button.end:active { border-color: transparent; box-shadow: none; outline: none; background-image: none; }
        scrollbar slider { min-width: 6px; background: #7f849c; border-radius: 9999px; }
        scrollbar trough { background: transparent; }
        """)
        self.css_provider = provider
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def position_window(self):
        rect = focused_output_rect()
        if self.args.center_bar and rect:
            x, y = rect[0] + rect[2] // 2 - WINDOW_WIDTH // 2, rect[1] + BAR_HEIGHT - 10
        else:
            x = self.args.x if self.args.x is not None else 0
            y = self.args.y if self.args.y is not None else BAR_HEIGHT - 10
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.LEFT, max(0, x))
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, max(0, y))

    # -- bar sync + refresh ---------------------------------------------

    def watch_bar(self):
        while not self._closing:
            try:
                active = Path(ACTIVE_FILE).read_text(encoding="utf-8").strip()
            except OSError:
                active = POPUP_NAME
            if (active and active != POPUP_NAME) or not bar_is_visible():
                GLib.idle_add(self.close)
                return
            time.sleep(.2)

    def periodic_refresh(self):
        if self._closing:
            return GLib.SOURCE_REMOVE
        if not self.args.dummy:
            self.refresh()
        return GLib.SOURCE_CONTINUE

    def refresh(self):
        if self._refreshing:
            return
        self._refreshing = True
        threading.Thread(target=self._refresh_worker, daemon=True).start()

    def _refresh_worker(self):
        try:
            processes = self._sampler.sample()
        except Exception:
            processes = self._processes
        GLib.idle_add(self._finish_refresh, processes)

    def _finish_refresh(self, processes):
        self._refreshing = False
        if not self._closing:
            self._processes = processes
            self.populate(processes)
        return GLib.SOURCE_REMOVE

    # -- geometry + rows -------------------------------------------------

    def output_height(self) -> int:
        rect = focused_output_rect()
        if rect:
            return rect[3]
        screen = self.get_screen()
        return screen.get_height() if screen is not None else 1080

    def update_geometry(self, row_count: int):
        list_height, window_height = popup_geometry(row_count, self.output_height())
        self.scroller.set_min_content_height(-1)
        self.scroller.set_max_content_height(-1)
        self.scroller.set_min_content_height(list_height)
        self.scroller.set_max_content_height(list_height)
        self.scroller.set_size_request(-1, list_height)
        self.shell.set_size_request(WINDOW_WIDTH, window_height)
        self.set_default_size(WINDOW_WIDTH, window_height)
        self.set_size_request(WINDOW_WIDTH, window_height)
        self.resize(WINDOW_WIDTH, window_height)

    def populate(self, processes):
        scroll = self.scroller.get_vadjustment().get_value()
        for child in list(self.list_box.get_children()):
            self.list_box.remove(child)
        if not processes:
            empty = Gtk.Label(label="No processes to show")
            empty.set_xalign(0)
            empty.get_style_context().add_class("empty")
            empty.set_size_request(-1, ROW_HEIGHT)
            self.list_box.pack_start(empty, False, False, 0)
            self.update_geometry(1)
        else:
            for proc in processes:
                self.list_box.pack_start(self.make_row(proc), False, False, 0)
            self.update_geometry(len(processes))
        self.list_box.show_all()
        GLib.idle_add(lambda: self.scroller.get_vadjustment().set_value(scroll) or GLib.SOURCE_REMOVE)

    def make_row(self, proc: ProcessInfo):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.get_style_context().add_class("proc-row")
        row.set_size_request(-1, ROW_HEIGHT)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        info.set_hexpand(True)
        info.set_valign(Gtk.Align.CENTER)
        name = Gtk.Label(label=proc.name)
        name.set_xalign(0)
        name.set_ellipsize(Pango.EllipsizeMode.END)
        name.get_style_context().add_class("proc-name")
        pid = Gtk.Label(label=f"PID {proc.pid}"
                        + (f" · {proc.user}" if proc.user else ""))
        pid.set_xalign(0)
        pid.set_ellipsize(Pango.EllipsizeMode.END)
        pid.get_style_context().add_class("proc-pid")
        info.pack_start(name, False, False, 0)
        info.pack_start(pid, False, False, 0)
        row.pack_start(info, True, True, 0)

        cpu = Gtk.Label(label=f"{proc.cpu_percent:.1f}%")
        cpu.set_xalign(1)
        cpu.set_size_request(CPU_COL_WIDTH, -1)
        cpu.set_valign(Gtk.Align.CENTER)
        cpu_ctx = cpu.get_style_context()
        cpu_ctx.add_class("proc-cpu")
        if proc.cpu_percent >= 50:
            cpu_ctx.add_class("hot")
        elif proc.cpu_percent >= 10:
            cpu_ctx.add_class("busy")
        row.pack_start(cpu, False, False, 0)

        mem = Gtk.Label(label=format_bytes(proc.mem_bytes))
        mem.set_xalign(1)
        mem.set_size_request(MEM_COL_WIDTH, -1)
        mem.set_valign(Gtk.Align.CENTER)
        mem.get_style_context().add_class("proc-mem")
        row.pack_start(mem, False, False, 0)

        end = Gtk.Button(label="End")
        end.get_style_context().add_class("end")
        end.set_size_request(END_COL_WIDTH, -1)
        end.set_valign(Gtk.Align.CENTER)
        end.set_tooltip_text(f"Terminate {proc.name} (PID {proc.pid})")
        end.connect("clicked", lambda *_: self.end_process(proc))
        row.pack_end(end, False, False, 0)
        return row

    def end_process(self, proc: ProcessInfo):
        if self.args.dummy:
            self._processes = [p for p in self._processes if p.pid != proc.pid]
            self.populate(self._processes)
            return
        try:
            os.kill(proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        GLib.timeout_add(200, lambda: self.refresh() or GLib.SOURCE_REMOVE)


def main():
    args = parse_args()
    if args.x is None and args.y is None:
        args.center_bar = True
    win = ProcessesPopup(args)
    signal.signal(signal.SIGTERM, lambda *_: GLib.idle_add(win.close))
    signal.signal(signal.SIGINT, lambda *_: GLib.idle_add(win.close))
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
