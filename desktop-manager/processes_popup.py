#!/usr/bin/env python3
"""Layer-shell process monitor: all processes, scrollable, by CPU usage.

Windows Task Manager in spirit — a fixed header (Name / CPU / Memory)
over a scrollable list sorted by CPU — dressed in the same Mocha popup
shell as the wifi/usb/bluetooth popups (rounded shoulder, #313244 body,
#1e1e2e rows). Hosted inside popupd like the other transient popups.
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

from popup_theme import BAR_HEIGHT, BAR_OVERLAP, JOIN_MASK_HEIGHT, center_popup, draw_attached_shell, themed_css

from process_list import ProcessInfo, ProcessSampler, format_bytes


BAR_ID = "mainbar"
POPUP_NAME = "processes"
ACTIVE_FILE = f"{os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')}/waybar-popup-active"
ROW_HEIGHT = 30
ROW_SPACING = 2
# Vertical distance between the tops of two consecutive rows.
ROW_PITCH = ROW_HEIGHT + ROW_SPACING
# Rows kept bound just outside the viewport so a fast scroll doesn't flash
# empty space before the next bind lands.
OVERSCAN_ROWS = 2
HEADER_HEIGHT = 24
CORNER_RADIUS = 15
# The popup tucks up under the bar by this much so its straight top edge
# meets the bar as one clean line (no stepped shoulder).
WINDOW_WIDTH = 500
CONTENT_MARGIN_TOP = 10 + JOIN_MASK_HEIGHT
CONTENT_MARGIN_BOTTOM = 10
CONTENT_SPACING = 4
CONTENT_SIDE_MARGIN = 16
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
    # Preserve the list viewport after reserving the shared join clearance.
    height_cap = max(fixed_height + ROW_HEIGHT,
                     output_height // 2 + JOIN_MASK_HEIGHT)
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


class _Row:
    """Widgets for one list row, reused as the list scrolls and refreshes."""

    __slots__ = ("box", "name", "pid", "cpu", "mem", "end",
                 "proc", "cpu_class", "tooltip", "margin")

    def __init__(self):
        self.proc = None
        self.cpu_class = None
        self.tooltip = None
        self.margin = -1


def _set_text(label, text: str):
    """Set a label only when it changed — skips a needless Pango relayout."""
    if label.get_text() != text:
        label.set_text(text)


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

        # Rows are recycled, not rebuilt. The pool holds just enough rows to
        # cover the viewport plus overscan; two spacers stand in for the rows
        # scrolled off above and below, so the scrollbar still spans the whole
        # process list. Row spacing lives in each row's bottom margin rather
        # than the box's, keeping the spacer arithmetic a multiple of the pitch.
        self.list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._rows: list[_Row] = []
        self._row_start = -1
        self._list_height = 0
        self._geometry_rows = -1
        self._output_height = None
        self._empty_label = None
        self._top_spacer = self._make_spacer()
        self._bottom_spacer = self._make_spacer()
        self.list_box.pack_start(self._top_spacer, False, False, 0)
        self.list_box.pack_start(self._bottom_spacer, False, False, 0)
        self.scroller = Gtk.ScrolledWindow()
        self.scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroller.set_overlay_scrolling(False)
        self.scroller.add(self.list_box)
        self.scroller.get_style_context().add_class("popup-scroller")
        self.scroller.get_vadjustment().connect(
            "value-changed", lambda *_: self._bind_visible())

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
        return draw_attached_shell(cr, float(widget.get_allocated_width()),
                                   float(widget.get_allocated_height()), inset=10)


    def apply_css(self):
        provider = Gtk.CssProvider()
        provider.load_from_data(themed_css(b"""
        window, .popup-scroller, .popup-scroller viewport { background: transparent; background-image: none; }
        label { color: #cdd6f4; }
        .proc-header { padding: 0 6px 0 8px; border-bottom: 1px solid #585b70; }
        .col-head { color: #89b4fa; font: 600 9px "Adwaita Sans"; }
        .proc-row { background: #1e1e2e; border-radius: 7px; padding: 0 6px 0 8px; }
        .proc-name { color: #cdd6f4; font: 600 10px "Adwaita Sans"; }
        .proc-pid { color: #7f849c; font: 9px "Adwaita Mono", monospace; }
        .proc-cpu { color: #cdd6f4; font: 600 10px "Adwaita Mono", monospace; }
        .proc-cpu.busy { color: #f9e2af; }
        .proc-cpu.hot { color: #f38ba8; }
        .proc-mem { color: #a6adc8; font: 10px "Adwaita Mono", monospace; }
        .empty { color: #a6adc8; font: 600 10px "Adwaita Sans"; }
        button.end { background: #45475a; color: #cdd6f4; border-radius: 5px; border: 1px solid transparent; box-shadow: none; padding: 1px 8px; min-height: 18px; font: 600 9px "Adwaita Sans"; }
        button.end:hover { background: #f38ba8; color: #181825; }
        button.end:focus, button.end:active { border-color: transparent; box-shadow: none; outline: none; background-image: none; }
        scrollbar slider { min-width: 6px; background: #7f849c; border-radius: 9999px; }
        scrollbar trough { background: transparent; }
        """))
        self.css_provider = provider
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def position_window(self):
        if self.args.center_bar and center_popup(self):
            return
        rect = focused_output_rect()
        if self.args.center_bar and rect:
            x, y = rect[0] + rect[2] // 2 - WINDOW_WIDTH // 2, rect[1] + BAR_HEIGHT - BAR_OVERLAP
        else:
            x = self.args.x if self.args.x is not None else 0
            y = self.args.y if self.args.y is not None else BAR_HEIGHT - BAR_OVERLAP
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.LEFT, max(0, x))
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, max(0, y))

    # -- bar sync + refresh ---------------------------------------------

    def watch_bar(self):
        # Reading the active-popup file is cheap and stays on the 0.2s beat.
        # bar_is_visible() forks swaymsg, so it runs once a second instead —
        # a bar that disappears is never more than that stale.
        tick = 0
        while not self._closing:
            try:
                active = Path(ACTIVE_FILE).read_text(encoding="utf-8").strip()
            except OSError:
                active = POPUP_NAME
            if active and active != POPUP_NAME:
                GLib.idle_add(self.close)
                return
            if tick % 5 == 0 and not bar_is_visible():
                GLib.idle_add(self.close)
                return
            tick += 1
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
        # Forks swaymsg, so resolve it once: this popup is transient and the
        # output it sits on cannot change while it's up.
        if self._output_height is None:
            rect = focused_output_rect()
            if rect:
                self._output_height = rect[3]
            else:
                screen = self.get_screen()
                self._output_height = (
                    screen.get_height() if screen is not None else 1080)
        return self._output_height

    def update_geometry(self, row_count: int):
        # Resizing a layer-shell surface forces a reconfigure and a full
        # cairo redraw of the shell, so only do it when the row count has
        # actually moved — usually it hasn't.
        if row_count == self._geometry_rows:
            return
        self._geometry_rows = row_count
        list_height, window_height = popup_geometry(row_count, self.output_height())
        self._list_height = list_height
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
        """Rebind the pool to `processes`. No widget is built or destroyed."""
        self._processes = processes
        total = len(processes)
        scroll = self.scroller.get_vadjustment().get_value()
        self.update_geometry(max(1, total))
        self._sync_empty(total)
        self._ensure_pool(total)
        self._row_start = -1  # the data moved: force every slot to rebind
        self._bind_visible()
        GLib.idle_add(self._restore_scroll, scroll)

    def _restore_scroll(self, value):
        self.scroller.get_vadjustment().set_value(value)
        self._bind_visible()
        return GLib.SOURCE_REMOVE

    def _make_spacer(self):
        """Filler whose height stands in for the rows that aren't built."""
        spacer = Gtk.Box()
        spacer.show()
        return spacer

    def _sync_empty(self, total: int):
        if total:
            if self._empty_label is not None:
                self._empty_label.hide()
            return
        if self._empty_label is None:
            label = Gtk.Label(label="No processes to show")
            label.set_xalign(0)
            label.get_style_context().add_class("empty")
            label.set_size_request(-1, ROW_HEIGHT)
            self.list_box.pack_start(label, False, False, 0)
            self.list_box.reorder_child(self._bottom_spacer, -1)
            label.show()
            label.set_no_show_all(True)
            self._empty_label = label
        self._empty_label.show()

    def _ensure_pool(self, total: int):
        """Grow the pool to cover the viewport; it never needs to shrink."""
        if not total:
            return
        needed = min(total,
                     math.ceil(self._list_height / ROW_PITCH) + OVERSCAN_ROWS)
        while len(self._rows) < needed:
            self._rows.append(self._create_row())

    def _bind_visible(self):
        """Point the pool at the slice of the list the viewport sits over."""
        total = len(self._processes)
        if not total or not self._rows:
            for row in self._rows:
                row.box.hide()
            return
        offset = self.scroller.get_vadjustment().get_value()
        max_start = max(0, total - len(self._rows))
        start = min(max_start, max(0, int(offset // ROW_PITCH)))
        if start == self._row_start:
            return
        self._row_start = start

        shown = min(len(self._rows), total - start)
        for slot, row in enumerate(self._rows):
            if slot < shown:
                self._bind_row(row, self._processes[start + slot],
                               start + slot, total)
                row.box.show()
            else:
                row.box.hide()

        # The final row carries no bottom margin, so a run ending on it is one
        # ROW_SPACING shorter than a plain multiple of the pitch.
        rows_height = shown * ROW_PITCH
        if start + shown == total:
            rows_height -= ROW_SPACING
        virtual_height = total * ROW_PITCH - ROW_SPACING
        top = start * ROW_PITCH
        self._top_spacer.set_size_request(-1, top)
        self._bottom_spacer.set_size_request(
            -1, max(0, virtual_height - top - rows_height))

    def _create_row(self) -> _Row:
        """Build one empty row; its content arrives via :meth:`_bind_row`."""
        row = _Row()
        row.box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.box.get_style_context().add_class("proc-row")
        row.box.set_size_request(-1, ROW_HEIGHT)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        info.set_hexpand(True)
        info.set_valign(Gtk.Align.CENTER)
        row.name = Gtk.Label()
        row.name.set_xalign(0)
        row.name.set_ellipsize(Pango.EllipsizeMode.END)
        row.name.get_style_context().add_class("proc-name")
        row.pid = Gtk.Label()
        row.pid.set_xalign(0)
        row.pid.set_ellipsize(Pango.EllipsizeMode.END)
        row.pid.get_style_context().add_class("proc-pid")
        info.pack_start(row.name, False, False, 0)
        info.pack_start(row.pid, False, False, 0)
        row.box.pack_start(info, True, True, 0)

        row.cpu = Gtk.Label()
        row.cpu.set_xalign(1)
        row.cpu.set_size_request(CPU_COL_WIDTH, -1)
        row.cpu.set_valign(Gtk.Align.CENTER)
        row.cpu.get_style_context().add_class("proc-cpu")
        row.box.pack_start(row.cpu, False, False, 0)

        row.mem = Gtk.Label()
        row.mem.set_xalign(1)
        row.mem.set_size_request(MEM_COL_WIDTH, -1)
        row.mem.set_valign(Gtk.Align.CENTER)
        row.mem.get_style_context().add_class("proc-mem")
        row.box.pack_start(row.mem, False, False, 0)

        row.end = Gtk.Button(label="End")
        row.end.get_style_context().add_class("end")
        row.end.set_size_request(END_COL_WIDTH, -1)
        row.end.set_valign(Gtk.Align.CENTER)
        # Connected once: the handler reads whichever process the row holds at
        # click time, so rebinding never has to re-wire signals.
        row.end.connect("clicked", lambda *_: self._end_clicked(row))
        row.box.pack_end(row.end, False, False, 0)

        self.list_box.pack_start(row.box, False, False, 0)
        self.list_box.reorder_child(self._bottom_spacer, -1)
        row.box.show_all()
        # Keep an ancestor's show_all() from undoing a hide on a spare row.
        row.box.set_no_show_all(True)
        return row

    def _bind_row(self, row: _Row, proc: ProcessInfo, index: int, total: int):
        row.proc = proc
        _set_text(row.name, proc.name)
        _set_text(row.pid, f"PID {proc.pid}"
                  + (f" · {proc.user}" if proc.user else ""))
        _set_text(row.cpu, f"{proc.cpu_percent:.1f}%")
        _set_text(row.mem, format_bytes(proc.mem_bytes))

        if proc.cpu_percent >= 50:
            heat = "hot"
        elif proc.cpu_percent >= 10:
            heat = "busy"
        else:
            heat = None
        if heat != row.cpu_class:
            context = row.cpu.get_style_context()
            if row.cpu_class:
                context.remove_class(row.cpu_class)
            if heat:
                context.add_class(heat)
            row.cpu_class = heat

        tooltip = f"Terminate {proc.name} (PID {proc.pid})"
        if row.tooltip != tooltip:
            row.end.set_tooltip_text(tooltip)
            row.tooltip = tooltip

        margin = 0 if index == total - 1 else ROW_SPACING
        if row.margin != margin:
            row.box.set_margin_bottom(margin)
            row.margin = margin

    def _end_clicked(self, row: _Row):
        if row.proc is not None:
            self.end_process(row.proc)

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
