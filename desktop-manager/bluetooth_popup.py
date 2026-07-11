#!/usr/bin/env python3
import argparse
import json
import math
import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
gi.require_version("Pango", "1.0")

from gi.repository import Gdk, GLib, Gtk, GtkLayerShell, Pango


VISIBLE_ROWS = 5
ROW_HEIGHT = 44
ROW_SPACING = 6
BODY_WIDTH = 310
BODY_HEIGHT_PAD = 12
SIDE_INSET = 24
SHOULDER_H = 22
OUTER_R = 15
BOTTOM_R = OUTER_R / 2
FILLET_R = 10
BAR_HEIGHT = 30
WINDOW_WIDTH = BODY_WIDTH + SIDE_INSET * 2
WINDOW_HEIGHT = (
    VISIBLE_ROWS * ROW_HEIGHT
    + (VISIBLE_ROWS - 1) * ROW_SPACING
    + BODY_HEIGHT_PAD
    + SHOULDER_H
)
# Initial (collapsed) height so the first rendered frame matches the shell
# size while device data loads — resize_to_rows grows it to actual count.
MIN_WINDOW_HEIGHT = ROW_HEIGHT + BODY_HEIGHT_PAD + SHOULDER_H
MAX_LIST_HEIGHT = VISIBLE_ROWS * ROW_HEIGHT + (VISIBLE_ROWS - 1) * ROW_SPACING
BAR_ID = "mainbar"
ACTIVE_FILE = f"{os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')}/waybar-popup-active"
POPUP_NAME = "bluetooth"
SHELL_R, SHELL_G, SHELL_B = 0x49 / 255.0, 0x4D / 255.0, 0x64 / 255.0
LOAD_WARNING_INTERVAL_MS = 450
WARNING_HEIGHT = 22


@dataclass
class Device:
    mac: str
    name: str
    paired: bool
    trusted: bool
    connected: bool
    blocked: bool
    rssi: int | None = None


DUMMY_DEVICES = [
    Device("AA:BB:CC:DD:EE:01", "WH-1000XM4", True, True, True, False, -42),
    Device("AA:BB:CC:DD:EE:02", "MX Master 3", True, True, False, False, -55),
    Device("AA:BB:CC:DD:EE:03", "DualSense Wireless Controller", False, False, False, False, -63),
    Device("AA:BB:CC:DD:EE:04", "Galaxy Buds", True, True, False, False, -68),
]


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dummy", action="store_true")
    parser.add_argument("--x", type=int)
    parser.add_argument("--y", type=int)
    parser.add_argument("--center-bar", action="store_true")
    parser.add_argument("--hosted", action="store_true",
                        help="Window is hosted by popupd; never quit the GTK main loop.")
    return parser.parse_args()


def current_pointer_position():
    display = Gdk.Display.get_default()
    if not display:
        return (0, 0)
    seat = display.get_default_seat()
    if not seat:
        return (0, 0)
    pointer = seat.get_pointer()
    if not pointer:
        return (0, 0)
    _screen, x, y = pointer.get_position()
    return (x, y)


def bluetoothctl(*args: str):
    return subprocess.run(
        ["bluetoothctl", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def parse_bool_line(output: str, field: str) -> bool:
    prefix = f"{field}:"
    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith(prefix):
            return stripped.split(":", 1)[1].strip().lower() == "yes"
    return False


def parse_int_line(output: str, field: str) -> int | None:
    prefix = f"{field}:"
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped.startswith(prefix):
            continue
        raw = stripped.split(":", 1)[1].strip()
        try:
            return int(raw)
        except ValueError:
            return None
    return None


def parse_name_line(output: str) -> str | None:
    for field in ("Alias", "Name"):
        prefix = f"{field}:"
        for line in output.splitlines():
            stripped = line.strip()
            if stripped.startswith(prefix):
                value = stripped.split(":", 1)[1].strip()
                if value:
                    return value
    return None


def signal_icon(rssi: int | None) -> str:
    if rssi is None:
        return "󰂲"
    if rssi >= -55:
        return "󰂯"
    if rssi >= -67:
        return "󰂟"
    if rssi >= -80:
        return "󰂢"
    return "󰂲"


def load_bluetooth_devices():
    devices_result = bluetoothctl("devices")
    if devices_result.returncode != 0:
        raise RuntimeError(devices_result.stderr.strip() or "bluetoothctl devices failed")

    devices = []
    for raw in devices_result.stdout.splitlines():
        raw = raw.strip()
        if not raw.startswith("Device "):
            continue
        parts = raw.split(" ", 2)
        if len(parts) < 3:
            continue
        _device_label, mac, name = parts
        info_result = bluetoothctl("info", mac)
        if info_result.returncode != 0:
            continue
        info = info_result.stdout
        device = Device(
            mac=mac,
            name=parse_name_line(info) or name,
            paired=parse_bool_line(info, "Paired"),
            trusted=parse_bool_line(info, "Trusted"),
            connected=parse_bool_line(info, "Connected"),
            blocked=parse_bool_line(info, "Blocked"),
            rssi=parse_int_line(info, "RSSI"),
        )
        devices.append(device)

    devices.sort(
        key=lambda d: (
            not d.connected,
            not d.paired,
            d.rssi is None,
            -(d.rssi or -999),
            d.name.lower(),
        )
    )
    return devices


def run_connect(mac: str):
    return bluetoothctl("connect", mac)


def run_disconnect(mac: str):
    return bluetoothctl("disconnect", mac)


def run_pair(mac: str):
    return bluetoothctl("pair", mac)


def bluetooth_is_ready():
    result = bluetoothctl("show")
    if result.returncode != 0:
        return False
    output = result.stdout.strip()
    return bool(output) and "Controller " in output and parse_bool_line(output, "Powered")


def get_focused_output_rect():
    result = subprocess.run(
        ["swaymsg", "-t", "get_outputs"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    try:
        outputs = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    for output in outputs:
        if output.get("focused"):
            rect = output.get("rect") or {}
            return rect.get("x", 0), rect.get("y", 0), rect.get("width", 0), rect.get("height", 0)
    return None


def bar_is_visible():
    waybar = subprocess.run(
        ["pgrep", "-x", "waybar"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if waybar.returncode != 0:
        return False
    result = subprocess.run(
        ["swaymsg", "-t", "get_bar_config", BAR_ID],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return True
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return True
    return payload.get("hidden_state") == "show" or payload.get("mode") == "dock"


class BluetoothPopup(Gtk.Window):
    def __init__(self, args):
        super().__init__(title="Bluetooth")
        self.args = args
        self._hosted = bool(args.hosted)
        self._closing = False
        self._scanner_process = None
        self._scanner_lock = threading.Lock()
        self._refresh_lock = threading.Lock()
        self._refresh_in_progress = False
        self._refresh_pending = False
        self._bluetooth_ready = bool(self.args.dummy)
        self._warning_dots = 1
        self._loading_warning_timer_id = None
        self._busy_devices = {}
        self._last_devices = []
        self._displayed_devices = set()
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_app_paintable(True)
        self.set_default_size(WINDOW_WIDTH, MIN_WINDOW_HEIGHT)
        self.set_size_request(WINDOW_WIDTH, MIN_WINDOW_HEIGHT)
        self.set_type_hint(Gdk.WindowTypeHint.POPUP_MENU)
        self.connect("destroy", self.on_destroy)

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)

        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.TOP)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.ON_DEMAND)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.TOP, True)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.LEFT, True)

        self.list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=ROW_SPACING)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_min_content_height(0)
        scroller.set_max_content_height(MAX_LIST_HEIGHT)
        scroller.set_size_request(-1, ROW_HEIGHT)
        scroller.add(self.list_box)
        scroller.get_style_context().add_class("popup-scroller")
        self.scroller = scroller

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        content.set_margin_top(SHOULDER_H + 6)
        content.set_margin_bottom(6)
        content.set_margin_start(SIDE_INSET + 6)
        content.set_margin_end(SIDE_INSET + 6)
        content.pack_start(scroller, False, False, 0)
        content.set_halign(Gtk.Align.FILL)
        content.set_valign(Gtk.Align.FILL)

        self.shell = Gtk.DrawingArea()
        self.shell.set_size_request(WINDOW_WIDTH, BODY_HEIGHT_PAD + SHOULDER_H + ROW_HEIGHT)
        self.shell.connect("draw", self.on_shell_draw)

        overlay = Gtk.Overlay()
        overlay.add(self.shell)
        overlay.add_overlay(content)
        overlay.set_overlay_pass_through(content, False)

        self.add(overlay)

        self.apply_css()
        self.position_window()
        self.start_bar_watch()
        self.start_discovery_loop()
        self.refresh_devices()

    def on_destroy(self, *_args):
        self._closing = True
        if self._loading_warning_timer_id is not None:
            GLib.source_remove(self._loading_warning_timer_id)
            self._loading_warning_timer_id = None
        self.stop_discovery_loop()
        if not self._hosted:
            Gtk.main_quit()

    def on_shell_draw(self, widget, cr):
        alloc = widget.get_allocation()
        w = float(alloc.width)
        h = float(alloc.height)

        cr.save()
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.restore()

        self._path_shell(cr, w, h)
        cr.set_source_rgba(SHELL_R, SHELL_G, SHELL_B, 1.0)
        cr.fill_preserve()
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.35)
        cr.set_line_width(1.0)
        cr.stroke()
        return False

    def _path_shell(self, cr, w, h):
        o_r = float(OUTER_R)
        btm_r = float(BOTTOM_R)
        f_r = float(FILLET_R)
        sh = float(SHOULDER_H)
        body_left = float(SIDE_INSET)
        body_right = w - float(SIDE_INSET)
        height = float(h)

        cr.new_path()
        cr.move_to(o_r, 0.0)
        cr.line_to(w - o_r, 0.0)
        cr.arc(w - o_r, o_r, o_r, -math.pi / 2, 0.0)
        cr.line_to(w, sh)
        cr.line_to(body_right + f_r, sh)
        cr.arc_negative(body_right + f_r, sh + f_r, f_r, -math.pi / 2, math.pi)
        cr.line_to(body_right, height - btm_r)
        cr.arc(body_right - btm_r, height - btm_r, btm_r, 0.0, math.pi / 2)
        cr.line_to(body_left + btm_r, height)
        cr.arc(body_left + btm_r, height - btm_r, btm_r, math.pi / 2, math.pi)
        cr.line_to(body_left, sh + f_r)
        cr.arc_negative(body_left - f_r, sh + f_r, f_r, 0.0, -math.pi / 2)
        cr.line_to(0.0, sh)
        cr.line_to(0.0, o_r)
        cr.arc(o_r, o_r, o_r, math.pi, 3 * math.pi / 2)
        cr.close_path()

    def apply_css(self):
        css = b"""
        window, .popup-shell, .bluetooth-popup, .popup-scroller,
        .popup-scroller viewport {
          background: transparent;
          background-image: none;
        }
        label {
          color: #cdd6f4;
        }
        .device-row {
          background: #232634;
          border-radius: 8px;
          padding: 4px 8px;
        }
        .device-name {
          color: #f5f5f5;
          font: 600 11px "Adwaita Sans";
        }
        .meta {
          color: #aeb6c8;
          font: 10px "Adwaita Sans";
        }
        .loading-warning {
          color: #f9e2af;
          font: 600 10px "Adwaita Sans";
        }
        .loading-warning-wrap {
          padding: 2px 0 4px 0;
        }
        .connected {
          color: #a6e3a1;
        }
        button {
          background: #4c566a;
          color: #f5f5f5;
          border-radius: 6px;
          border: 1px solid transparent;
          box-shadow: none;
          outline: none;
          padding: 2px 8px;
          min-height: 24px;
          font: 600 10px "Adwaita Sans";
        }
        button:hover {
          background: #5a657d;
        }
        button:focus,
        button:focus-visible,
        button:active {
          border: 1px solid transparent;
          box-shadow: none;
          outline: none;
          background-image: none;
        }
        button.connected-btn {
          background: #3f5c4a;
          color: #e8f5e9;
        }
        button.secondary {
          background: #3b4252;
          color: #cdd6f4;
        }
        scrollbar slider {
          background: #6c7086;
          border-radius: 9999px;
        }
        """
        provider = Gtk.CssProvider()
        provider.load_from_data(css)
        # popupd swaps this provider in/out on show/hide so the popups'
        # screen-global selectors (*, label, button...) never cross-style
        # each other inside one process.
        self.css_provider = provider
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def position_window(self):
        if self.args.center_bar:
            rect = get_focused_output_rect()
            if rect:
                ox, oy, ow, _oh = rect
                x = ox + (ow // 2) - (WINDOW_WIDTH // 2)
                y = oy + BAR_HEIGHT - 10
            else:
                x, y = current_pointer_position()
        else:
            x = self.args.x
            y = self.args.y
            if x is None or y is None:
                x, y = current_pointer_position()

        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.LEFT, max(x, 0))
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, max(y, 0))

    def start_bar_watch(self):
        threading.Thread(target=self._bar_watch_worker, daemon=True).start()

    def _bar_watch_worker(self):
        while not self._closing:
            if os.path.exists(ACTIVE_FILE):
                try:
                    active_popup = open(ACTIVE_FILE, "r", encoding="utf-8").read().strip()
                except OSError:
                    active_popup = POPUP_NAME
                if active_popup and active_popup != POPUP_NAME:
                    GLib.idle_add(self.close)
                    return
            if not bar_is_visible():
                GLib.idle_add(self.close)
                return
            time.sleep(0.2)

    def start_discovery_loop(self):
        if self.args.dummy:
            return
        threading.Thread(target=self._start_discovery_worker, daemon=True).start()
        self._loading_warning_timer_id = GLib.timeout_add(
            LOAD_WARNING_INTERVAL_MS,
            self._advance_loading_warning,
        )

    def _start_discovery_worker(self):
        process = subprocess.Popen(
            ["bluetoothctl"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        with self._scanner_lock:
            self._scanner_process = process
        try:
            if process.stdin is not None:
                process.stdin.write("scan on\n")
                process.stdin.flush()
        except BrokenPipeError:
            pass
        time.sleep(0.5)
        if process.poll() is not None:
            message = ""
            if process.stderr is not None:
                message = process.stderr.read().strip()
            print(
                f"bluetooth-popup: discovery start failed: {message or 'bluetoothctl exited early'}",
                flush=True,
            )

    def stop_discovery_loop(self):
        with self._scanner_lock:
            process = self._scanner_process
            self._scanner_process = None
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.write("scan off\nquit\n")
                process.stdin.flush()
        except BrokenPipeError:
            pass
        try:
            process.terminate()
        except ProcessLookupError:
            return

    def _advance_loading_warning(self):
        if self._closing:
            return GLib.SOURCE_REMOVE
        if self._bluetooth_ready:
            self._loading_warning_timer_id = None
            return GLib.SOURCE_REMOVE
        self._warning_dots = (self._warning_dots % 3) + 1
        self.populate_devices(self._last_devices)
        return GLib.SOURCE_CONTINUE

    def clear_rows(self):
        for child in list(self.list_box.get_children()):
            self.list_box.remove(child)

    def resize_to_content(self, row_count: int, include_warning: bool):
        warning_height = WARNING_HEIGHT if include_warning else 0
        visible_rows = max(1, row_count)
        rows_height = (
            visible_rows * ROW_HEIGHT
            + max(0, visible_rows - 1) * ROW_SPACING
        )
        list_height = min(MAX_LIST_HEIGHT, rows_height + warning_height)
        window_height = list_height + BODY_HEIGHT_PAD + SHOULDER_H
        self.scroller.set_min_content_height(list_height)
        self.scroller.set_max_content_height(MAX_LIST_HEIGHT)
        self.scroller.set_size_request(-1, list_height)
        self.shell.set_size_request(WINDOW_WIDTH, window_height)
        self.set_default_size(WINDOW_WIDTH, window_height)
        self.set_size_request(WINDOW_WIDTH, window_height)
        self.resize(WINDOW_WIDTH, window_height)

    def refresh_devices(self):
        if self._closing:
            return GLib.SOURCE_REMOVE
        with self._refresh_lock:
            if self._refresh_in_progress:
                self._refresh_pending = True
                return GLib.SOURCE_REMOVE
            self._refresh_in_progress = True
        threading.Thread(target=self._refresh_devices_worker, daemon=True).start()
        return GLib.SOURCE_REMOVE

    def _refresh_devices_worker(self):
        try:
            ready = True if self.args.dummy else bluetooth_is_ready()
            devices = list(DUMMY_DEVICES) if self.args.dummy else load_bluetooth_devices()
            GLib.idle_add(self._finish_device_refresh, devices, None, ready)
        except Exception as exc:
            fallback = list(DUMMY_DEVICES) if self.args.dummy else []
            GLib.idle_add(self._finish_device_refresh, fallback, str(exc), False)

    def _finish_device_refresh(self, devices, error, ready):
        with self._refresh_lock:
            self._refresh_in_progress = False
            refresh_again = self._refresh_pending
            self._refresh_pending = False
        if self._closing:
            return GLib.SOURCE_REMOVE
        self._bluetooth_ready = ready
        if error:
            print(f"bluetooth-popup: device refresh failed: {error}", flush=True)
            if self._last_devices:
                devices = self._last_devices
        elif devices:
            self._last_devices = devices
        self.populate_devices(devices)
        if refresh_again:
            self.refresh_devices()
        elif not self.args.dummy:
            GLib.timeout_add(300, self.refresh_devices)
        return GLib.SOURCE_REMOVE

    def populate_devices(self, devices):
        device_rows = len(devices) if devices else 1
        self.resize_to_content(device_rows, include_warning=not self._bluetooth_ready)
        current_keys = {device.mac for device in devices}
        discovered = current_keys - self._displayed_devices if self._displayed_devices else set()
        self._displayed_devices = current_keys
        adjustment = self.scroller.get_vadjustment()
        next_scroll = adjustment.get_lower() if discovered else adjustment.get_value()
        if discovered:
            names = ", ".join(sorted(device.name for device in devices if device.mac in discovered))
            print(f"bluetooth-popup: discovered devices: {names}", flush=True)
        self.clear_rows()

        if not self._bluetooth_ready:
            warning = Gtk.Label(
                label=f"⚠ bluetoothctl is loading{'.' * self._warning_dots}"
            )
            warning.set_xalign(0.5)
            warning.set_justify(Gtk.Justification.CENTER)
            warning.get_style_context().add_class("loading-warning")
            wrap = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
            wrap.get_style_context().add_class("loading-warning-wrap")
            wrap.set_halign(Gtk.Align.FILL)
            wrap.pack_start(warning, True, True, 0)
            self.list_box.pack_start(wrap, False, False, 0)

        if not devices:
            placeholder_text = (
                "No devices found" if self._bluetooth_ready else "Waiting for Bluetooth"
            )
            placeholder = Gtk.Label(label=placeholder_text)
            placeholder.set_xalign(0)
            placeholder.get_style_context().add_class("meta")
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.get_style_context().add_class("device-row")
            row.set_size_request(-1, ROW_HEIGHT)
            row.pack_start(placeholder, True, True, 0)
            self.list_box.pack_start(row, False, False, 0)

        for device in devices:
            self.list_box.pack_start(self.make_device_row(device), False, False, 0)

        self.list_box.show_all()
        GLib.idle_add(self._restore_scroll_position, next_scroll)
        return GLib.SOURCE_REMOVE

    def _restore_scroll_position(self, value):
        if self._closing:
            return GLib.SOURCE_REMOVE
        adjustment = self.scroller.get_vadjustment()
        maximum = max(adjustment.get_lower(), adjustment.get_upper() - adjustment.get_page_size())
        adjustment.set_value(min(value, maximum))
        return GLib.SOURCE_REMOVE

    def make_device_row(self, device: Device):
        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        outer.get_style_context().add_class("device-row")
        outer.set_size_request(-1, ROW_HEIGHT)
        outer.set_valign(Gtk.Align.CENTER)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        info.set_hexpand(True)

        name = Gtk.Label()
        name.set_xalign(0)
        name.set_text(device.name)
        name.get_style_context().add_class("device-name")
        name.set_ellipsize(Pango.EllipsizeMode.END)
        name.set_max_width_chars(20)
        name.set_hexpand(True)

        meta_parts = [signal_icon(device.rssi)]
        if device.rssi is not None:
            meta_parts.append(f"{device.rssi} dBm")
        if device.connected:
            meta_parts.append("current")
        elif device.paired:
            meta_parts.append("paired")
        else:
            meta_parts.append("discovered")
        if device.blocked:
            meta_parts.append("blocked")
        meta = Gtk.Label()
        meta.set_xalign(0)
        meta.set_text(" · ".join(meta_parts))
        meta.get_style_context().add_class("meta")
        if device.connected:
            meta.get_style_context().add_class("connected")
        meta.set_hexpand(True)

        info.pack_start(name, False, False, 0)
        info.pack_start(meta, False, False, 0)
        outer.pack_start(info, True, True, 0)

        busy_action = self._busy_devices.get(device.mac)
        if busy_action:
            btn = Gtk.Button(label=busy_action)
            btn.set_sensitive(False)
            outer.pack_end(btn, False, False, 0)
            return outer

        if not self._bluetooth_ready:
            btn = Gtk.Button(label="Loading...")
            btn.set_sensitive(False)
            outer.pack_end(btn, False, False, 0)
            return outer

        if device.connected:
            btn = Gtk.Button(label="Disconnect")
            btn.get_style_context().add_class("connected-btn")
            btn.connect("clicked", lambda *_: self.disconnect_device(device, btn))
            outer.pack_end(btn, False, False, 0)
            return outer

        if device.blocked:
            btn = Gtk.Button(label="Blocked")
            btn.set_sensitive(False)
            outer.pack_end(btn, False, False, 0)
            return outer

        if device.paired or device.trusted:
            btn = Gtk.Button(label="Reconnect")
            btn.connect("clicked", lambda *_: self.connect_device(device, btn))
            outer.pack_end(btn, False, False, 0)
            return outer

        btn = Gtk.Button(label="Pair")
        btn.get_style_context().add_class("secondary")
        btn.connect("clicked", lambda *_: self.pair_device(device, btn))
        outer.pack_end(btn, False, False, 0)
        return outer

    def connect_device(self, device: Device, button: Gtk.Button):
        self._busy_devices[device.mac] = "Connecting..."
        button.set_sensitive(False)
        button.set_label("Connecting...")
        threading.Thread(target=self._connect_worker, args=(device.mac,), daemon=True).start()

    def _connect_worker(self, mac: str):
        result = run_connect(mac)
        GLib.idle_add(self._on_action_result, mac, result, "connect")

    def disconnect_device(self, device: Device, button: Gtk.Button):
        self._busy_devices[device.mac] = "Disconnecting..."
        button.set_sensitive(False)
        button.set_label("Disconnecting...")
        threading.Thread(target=self._disconnect_worker, args=(device.mac,), daemon=True).start()

    def _disconnect_worker(self, mac: str):
        result = run_disconnect(mac)
        GLib.idle_add(self._on_action_result, mac, result, "disconnect")

    def pair_device(self, device: Device, button: Gtk.Button):
        self._busy_devices[device.mac] = "Pairing..."
        button.set_sensitive(False)
        button.set_label("Pairing...")
        threading.Thread(target=self._pair_worker, args=(device.mac,), daemon=True).start()

    def _pair_worker(self, mac: str):
        result = run_pair(mac)
        GLib.idle_add(self._on_action_result, mac, result, "pair")

    def _on_action_result(self, mac: str, result, action: str):
        self._busy_devices.pop(mac, None)
        if result.returncode != 0:
            message = result.stderr.strip() or result.stdout.strip() or "unknown error"
            print(f"bluetooth-popup: {action} {mac} failed: {message}", flush=True)
        self.refresh_devices()
        return GLib.SOURCE_REMOVE


def main():
    args = parse_args()
    win = BluetoothPopup(args)
    signal.signal(signal.SIGTERM, lambda *_: GLib.idle_add(win.close))
    signal.signal(signal.SIGINT, lambda *_: GLib.idle_add(win.close))
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
