#!/usr/bin/env python3
"""Layer-shell inventory and controls for attached devices."""

from __future__ import annotations

import argparse
import dataclasses
import math
import os
from pathlib import Path
import re
import shutil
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

from usb_devices import Device, discover_all


BAR_HEIGHT = 30
BAR_ID = "mainbar"
POPUP_NAME = "usb"
ACTIVE_FILE = f"{os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')}/waybar-popup-active"
ROW_HEIGHT = 34
ROW_SPACING = 3
BODY_WIDTH = 510
SIDE_INSET = 24
SHOULDER_H = 22
WINDOW_WIDTH = BODY_WIDTH + SIDE_INSET * 2
CONTENT_MARGIN_TOP = SHOULDER_H + 6
CONTENT_MARGIN_BOTTOM = 7
CONTENT_SPACING = 5
CONTENT_SIDE_MARGIN = SIDE_INSET + 7
CONTENT_WIDTH = WINDOW_WIDTH - CONTENT_SIDE_MARGIN * 2
REPO_DIR = Path(__file__).resolve().parent

KIND_ICON = {"serial": "󰆍", "storage": "󰋊", "display": "󰍹", "usb": "󰕓"}
USER_OWNED_FILESYSTEMS = {"exfat", "vfat", "fat", "msdos", "ntfs", "ntfs3", "fuseblk"}

DUMMY_DEVICES = [
    Device("serial:ttyACM0", "serial", "Espressif ESP32-S3", "/dev/ttyACM0 · 115200 baud · 8N1, no flow · RX 12.4 kB/s", "/dev/ttyACM0", baud=115200, framing="8N1, no flow"),
    Device("serial:ttyUSB0", "serial", "SEGGER J-Link debug probe", "/dev/ttyUSB0 · 115200 baud · 8N1, no flow · RX idle", "/dev/ttyUSB0", baud=115200, framing="8N1, no flow"),
    Device("storage:/dev/sdb1", "storage", "FIELD_LOGS", "/dev/sdb1 · 29.8G · exfat · not mounted", "/dev/sdb1", mountable=True),
    Device("display:DP-1", "display", "Display DP-1", "Connected · 2560x1440"),
    Device("usb:2-1", "usb", "Logitech USB Receiver", "USB 046d:c548"),
]


def popup_geometry(device_count: int, output_height: int,
                   message_height: int = 0) -> tuple[int, int]:
    """Return the list viewport and total height for the current content."""
    rows = max(1, device_count)
    desired_list_height = rows * ROW_HEIGHT + max(0, rows - 1) * ROW_SPACING
    message_gap = CONTENT_SPACING if message_height else 0
    fixed_height = CONTENT_MARGIN_TOP + CONTENT_MARGIN_BOTTOM + message_height + message_gap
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


def mount_options(device: Device) -> str:
    options = ["rw"]
    if device.fstype.lower() in USER_OWNED_FILESYSTEMS:
        options.extend((f"uid={os.getuid()}", f"gid={os.getgid()}", "umask=0022"))
    return ",".join(options)


def udisksctl_command(device: Device, action: str) -> list[str]:
    command = ["udisksctl", action, "--block-device", device.devnode, "--no-user-interaction"]
    if action == "mount":
        command.extend(("--options", mount_options(device)))
    return command


def focused_output_rect():
    result = subprocess.run(["swaymsg", "-t", "get_outputs"], capture_output=True, text=True, check=False)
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
    result = subprocess.run(["swaymsg", "-t", "get_bar_config", BAR_ID, "-r"], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return True
    import json
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return True
    return payload.get("hidden_state") == "show" or payload.get("mode") == "dock"


def launch_serial_monitor(device: Device) -> tuple[bool, str]:
    if not device.devnode.startswith("/dev/tty") and not device.devnode.startswith("/dev/rfcomm"):
        return (False, "Refusing an invalid serial device path")
    if not shutil.which("tmux") or not shutil.which("foot"):
        return (False, "tmux and foot are required")
    session = "serial-" + re.sub(r"[^A-Za-z0-9_-]", "-", Path(device.devnode).name)
    exists = subprocess.run(["tmux", "has-session", "-t", session], capture_output=True, check=False).returncode == 0
    dead = False
    if exists:
        pane = subprocess.run(
            ["tmux", "display-message", "-p", "-t", session, "#{pane_dead}"],
            capture_output=True,
            text=True,
            check=False,
        )
        dead = pane.returncode != 0 or pane.stdout.strip() == "1"
    monitor_command = ["python3", str(REPO_DIR / "serial_monitor.py"), device.devnode]
    if not exists:
        command = ["tmux", "new-session", "-d", "-s", session, "-n", "read-only", *monitor_command]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        if result.returncode != 0:
            return (False, result.stderr.strip() or "Could not create serial tmux session")
        subprocess.run(["tmux", "set-option", "-t", session, "remain-on-exit", "on"], check=False)
    elif dead:
        result = subprocess.run(["tmux", "respawn-pane", "-k", "-t", session, *monitor_command], capture_output=True, text=True, check=False)
        if result.returncode != 0:
            return (False, result.stderr.strip() or "Could not restart serial tmux session")
    subprocess.Popen(["foot", "-a", "serial-monitor", "-T", f"Read-only serial · {device.name}", "tmux", "attach-session", "-t", session], start_new_session=True)
    return (True, f"Attached to {session}")


class UsbPopup(Gtk.Window):
    def __init__(self, args):
        super().__init__(title="Attached devices")
        self.args = args
        self._hosted = bool(args.hosted)
        self._closing = False
        self._refreshing = False
        self._busy: dict[str, str] = {}
        self._message = ""
        self._devices = list(DUMMY_DEVICES) if args.dummy else []
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_app_paintable(True)
        self.set_type_hint(Gdk.WindowTypeHint.POPUP_MENU)
        self.connect("destroy", self.on_destroy)
        visual = self.get_screen().get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)

        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.TOP)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.ON_DEMAND)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.TOP, True)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.LEFT, True)

        self.list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=ROW_SPACING)
        self.scroller = Gtk.ScrolledWindow()
        self.scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        # Keep the scrollbar in the layout while it is needed. GTK's overlay
        # scrollbar fades away and makes a long inventory look cut off.
        self.scroller.set_overlay_scrolling(False)
        self.scroller.add(self.list_box)
        self.scroller.get_style_context().add_class("popup-scroller")

        self.message = Gtk.Label()
        self.message.set_xalign(0)
        self.message.set_halign(Gtk.Align.FILL)
        self.message.set_hexpand(True)
        self.message.set_line_wrap(True)
        self.message.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.message.set_lines(3)
        self.message.set_ellipsize(Pango.EllipsizeMode.END)
        self.message.set_size_request(CONTENT_WIDTH, -1)
        self.message.get_style_context().add_class("message")
        self.message.set_no_show_all(True)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=CONTENT_SPACING)
        content.set_margin_top(CONTENT_MARGIN_TOP)
        content.set_margin_bottom(CONTENT_MARGIN_BOTTOM)
        content.set_margin_start(CONTENT_SIDE_MARGIN)
        content.set_margin_end(CONTENT_SIDE_MARGIN)
        content.pack_start(self.message, False, False, 0)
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
        self.populate(self._devices)
        if not args.dummy:
            self.refresh()
        GLib.timeout_add(1000, self.periodic_refresh)
        if not args.dummy:
            threading.Thread(target=self.watch_bar, daemon=True).start()

    def on_destroy(self, *_args):
        self._closing = True
        if not self._hosted:
            Gtk.main_quit()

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
        .device-row { background: #232634; border-radius: 7px; padding: 0 6px; }
        .kind { color: #96cdfb; font: 15px "Symbols Nerd Font"; min-width: 22px; }
        .device-name { color: #f5f5f5; font: 600 10px "Adwaita Sans"; }
        .meta { color: #aeb6c8; font: 9px "Adwaita Sans"; }
        .message { color: #f9e2af; font: 600 10px "Adwaita Sans"; padding: 0 3px 2px; }
        button { background: #4c566a; color: #f5f5f5; border-radius: 5px; border: 1px solid transparent; box-shadow: none; padding: 1px 10px; min-height: 18px; font: 600 10px "Adwaita Sans"; }
        button:hover { background: #5a657d; }
        button:focus, button:active { border-color: transparent; box-shadow: none; outline: none; background-image: none; }
        button.mounted { background: #3f5c4a; color: #e8f5e9; }
        button.monitor { background: #3b5268; color: #d8e9f7; }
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
            devices, error = discover_all(), ""
        except Exception as exc:
            devices, error = self._devices, str(exc)
        GLib.idle_add(self._finish_refresh, devices, error)

    def _finish_refresh(self, devices, error):
        self._refreshing = False
        if not self._closing:
            self._devices = devices
            if error:
                self.set_message(error)
            self.populate(devices)
        return GLib.SOURCE_REMOVE

    def set_message(self, message: str):
        self._message = message
        self.message.set_text(message)
        self.message.set_tooltip_text(message)
        self.message.set_visible(bool(message))
        self.update_geometry(len(self._devices))

    def output_height(self) -> int:
        rect = focused_output_rect()
        if rect:
            return rect[3]
        screen = self.get_screen()
        return screen.get_height() if screen is not None else 1080

    def message_height(self) -> int:
        if not self._message:
            return 0
        _minimum, natural = self.message.get_preferred_height_for_width(CONTENT_WIDTH)
        return natural

    def update_geometry(self, device_count: int):
        # The whole popup, including its shoulder and any wrapped error, is
        # capped at half the focused output. Extra rows scroll inside it.
        list_height, window_height = popup_geometry(
            device_count, self.output_height(), self.message_height())
        # Reset both constraints first: GTK rejects raising the minimum above
        # the previous maximum (and lowering the maximum below the previous
        # minimum) while the popup changes size.
        self.scroller.set_min_content_height(-1)
        self.scroller.set_max_content_height(-1)
        self.scroller.set_min_content_height(list_height)
        self.scroller.set_max_content_height(list_height)
        self.scroller.set_size_request(-1, list_height)
        self.shell.set_size_request(WINDOW_WIDTH, window_height)
        self.set_default_size(WINDOW_WIDTH, window_height)
        self.set_size_request(WINDOW_WIDTH, window_height)
        self.resize(WINDOW_WIDTH, window_height)

    def populate(self, devices):
        scroll = self.scroller.get_vadjustment().get_value()
        for child in list(self.list_box.get_children()):
            self.list_box.remove(child)
        if not devices:
            devices = [Device("empty", "usb", "No external devices found", "Serial, USB, storage, and displays will appear here")]
        for device in devices:
            self.list_box.pack_start(self.make_row(device), False, False, 0)
        self.update_geometry(len(devices))
        self.list_box.show_all()
        GLib.idle_add(lambda: self.scroller.get_vadjustment().set_value(scroll) or GLib.SOURCE_REMOVE)

    def make_row(self, device: Device):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.get_style_context().add_class("device-row")
        row.set_size_request(-1, ROW_HEIGHT)
        icon = Gtk.Label(label=KIND_ICON.get(device.kind, "󰋼"))
        icon.get_style_context().add_class("kind")
        row.pack_start(icon, False, False, 0)
        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        info.set_hexpand(True)
        info.set_valign(Gtk.Align.CENTER)
        name = Gtk.Label(label=device.name); name.set_xalign(0); name.set_ellipsize(Pango.EllipsizeMode.END); name.get_style_context().add_class("device-name")
        meta = Gtk.Label(label=device.detail); meta.set_xalign(0); meta.set_ellipsize(Pango.EllipsizeMode.END); meta.get_style_context().add_class("meta")
        info.pack_start(name, False, False, 0); info.pack_start(meta, False, False, 0); row.pack_start(info, True, True, 0)
        busy = self._busy.get(device.key)
        if busy:
            button = Gtk.Button(label=busy); button.set_sensitive(False); button.set_valign(Gtk.Align.CENTER); row.pack_end(button, False, False, 0)
        elif device.kind == "serial":
            button = Gtk.Button(label="Monitor"); button.get_style_context().add_class("monitor")
            button.set_valign(Gtk.Align.CENTER)
            button.connect("clicked", lambda *_: self.monitor_device(device)); row.pack_end(button, False, False, 0)
        elif device.kind == "storage" and device.mountable:
            button = Gtk.Button(label="Unmount" if device.mounted else "Mount")
            if device.mounted: button.get_style_context().add_class("mounted")
            button.set_valign(Gtk.Align.CENTER)
            button.connect("clicked", lambda *_: self.toggle_mount(device)); row.pack_end(button, False, False, 0)
        return row

    def monitor_device(self, device):
        if self.args.dummy:
            self.set_message(f"Read-only tmux monitor for {device.devnode}")
            return
        ok, message = launch_serial_monitor(device)
        self.set_message(message)
        if ok:
            GLib.timeout_add(1500, lambda: self.set_message("") or GLib.SOURCE_REMOVE)

    def toggle_mount(self, device):
        if self.args.dummy:
            mounted = not device.mounted
            mountpoint = "/run/media/FIELD_LOGS" if mounted else ""
            mount_detail = f"{mountpoint} (read/write)" if mounted else "not mounted"
            detail = device.detail.rsplit(" · ", 1)[0] + f" · {mount_detail}"
            updated = dataclasses.replace(device, mounted=mounted, mountpoint=mountpoint, detail=detail)
            self._devices = [updated if item.key == device.key else item for item in self._devices]
            self.set_message("Mounted FIELD_LOGS" if updated.mounted else "Unmounted FIELD_LOGS")
            self.populate(self._devices)
            return
        if not shutil.which("udisksctl"):
            self.set_message("udisksctl is missing; install the udisks2 package")
            return
        action = "unmount" if device.mounted else "mount"
        self._busy[device.key] = "Unmounting…" if device.mounted else "Mounting…"
        self.populate(self._devices)
        threading.Thread(target=self._mount_worker, args=(device, action), daemon=True).start()

    def _mount_worker(self, device, action):
        result = subprocess.run(udisksctl_command(device, action), capture_output=True, text=True, check=False)
        GLib.idle_add(self._mount_finished, device.key, result)

    def _mount_finished(self, key, result):
        self._busy.pop(key, None)
        message = result.stdout.strip() if result.returncode == 0 else (result.stderr.strip() or "Device action failed")
        self.set_message(message)
        self.refresh()
        return GLib.SOURCE_REMOVE


def main():
    args = parse_args()
    # Standalone invocations default to the centered tray position.
    if args.x is None and args.y is None:
        args.center_bar = True
    win = UsbPopup(args)
    signal.signal(signal.SIGTERM, lambda *_: GLib.idle_add(win.close))
    signal.signal(signal.SIGINT, lambda *_: GLib.idle_add(win.close))
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
