#!/usr/bin/env python3
"""Sandbox manager popup: the codex-sway-sandbox instances, one row each.

Hangs under the waybar like every other popup. Each row shows an
instance's state (running/stopped, attached, VNC port) with:

  Attach   put that sandbox's desktop fullscreen on this monitor as a
           native window (`sandbox attach`); any other attached sandbox
           is detached first, so exactly one is ever on screen
  Detach   release the monitor, sandbox keeps running
  VNC      toggle the sandbox's browser/VNC view (sandbox-view inside);
           the button shows the VNC port while it is listening
  󰆴        kill the sandbox: container + instance directory

State comes straight from the sandbox project's own on-disk layout
(instances/<name>/meta/instance.env, attach.state, attach-watch.pid)
plus TCP probes of the per-instance ports; actions shell out to the
project's `sandbox` launcher so this popup can never disagree with the
CLI about semantics. Point SANDBOX_MANAGER_DIR elsewhere to override
the default checkout location.
"""

import argparse
import json
import math
import os
import signal
import socket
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
BODY_WIDTH = 360
BODY_HEIGHT_PAD = 12
SIDE_INSET = 24
SHOULDER_H = 22
OUTER_R = 15
BOTTOM_R = OUTER_R / 2
FILLET_R = 10
BAR_HEIGHT = 30
WINDOW_WIDTH = BODY_WIDTH + SIDE_INSET * 2
MIN_WINDOW_HEIGHT = ROW_HEIGHT + BODY_HEIGHT_PAD + SHOULDER_H
MAX_LIST_HEIGHT = VISIBLE_ROWS * ROW_HEIGHT + (VISIBLE_ROWS - 1) * ROW_SPACING
BAR_ID = "mainbar"
ACTIVE_FILE = f"{os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')}/waybar-popup-active"
POPUP_NAME = "sandbox"
SHELL_R, SHELL_G, SHELL_B = 0x49 / 255.0, 0x4D / 255.0, 0x64 / 255.0
REFRESH_INTERVAL_MS = 1500
KILL_ICON = "󰆴"

SANDBOX_DIR = os.environ.get(
    "SANDBOX_MANAGER_DIR",
    os.path.expanduser("~/repos/codex-sway-sandbox"),
)


@dataclass
class Instance:
    name: str
    web_port: int | None
    vnc_port: int | None
    ssh_port: int | None
    running: bool
    attached: bool
    vnc_on: bool


DUMMY_INSTANCES = [
    Instance("codex-sway-sandbox-8484", 6080, 5900, 2223, True, True, False),
    Instance("gtk-proof", 6081, 5901, 2224, True, False, True),
    Instance("scratch", 6082, 5902, 2225, False, False, False),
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


def instances_root() -> str:
    return os.path.join(SANDBOX_DIR, "instances")


def instance_dir(name: str) -> str:
    return os.path.join(instances_root(), name)


def sandbox_cli(*args: str):
    return subprocess.run(
        [os.path.join(SANDBOX_DIR, "sandbox"), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def sandbox_ssh(inst: Instance, command: str):
    base = instance_dir(inst.name)
    return subprocess.run(
        [
            "ssh",
            "-i", os.path.join(base, "ssh", "client_ed25519"),
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=3",
            "-o", "IdentitiesOnly=yes",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", f"UserKnownHostsFile={os.path.join(base, 'meta', 'known_hosts')}",
            "-p", str(inst.ssh_port),
            "sandbox@127.0.0.1",
            command,
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def port_open(port: int | None) -> bool:
    if not port:
        return False
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.25):
            return True
    except OSError:
        return False


def parse_instance_env(path: str) -> dict:
    values = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if "=" in line and not line.startswith("#"):
                    key, value = line.split("=", 1)
                    values[key] = value
    except OSError:
        pass
    return values


def pid_alive(pid_path: str) -> bool:
    try:
        with open(pid_path, encoding="ascii") as fh:
            pid = int(fh.read().strip())
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def known_instance_names() -> list:
    try:
        return sorted(os.listdir(instances_root()))
    except OSError:
        return []


def instance_attached(name: str) -> bool:
    # Mirrors scripts/attach's own bookkeeping: a live watch process plus its
    # state file mean an attach session is active.
    meta = os.path.join(instance_dir(name), "meta")
    return (
        os.path.exists(os.path.join(meta, "attach.state"))
        and pid_alive(os.path.join(meta, "attach-watch.pid"))
    )


def load_instances() -> list:
    instances = []
    for name in known_instance_names():
        env_path = os.path.join(instance_dir(name), "meta", "instance.env")
        if not os.path.isfile(env_path):
            continue
        env = parse_instance_env(env_path)

        def port_of(key):
            try:
                return int(env[key])
            except (KeyError, ValueError):
                return None

        ssh_port = port_of("SSH_PORT")
        vnc_port = port_of("VNC_PORT")
        instances.append(Instance(
            name=name,
            web_port=port_of("WEB_PORT"),
            vnc_port=vnc_port,
            ssh_port=ssh_port,
            # sshd is the sandbox's always-on service: its port answering is
            # what makes attach/VNC actions possible from out here.
            running=port_open(ssh_port),
            attached=instance_attached(name),
            vnc_on=port_open(vnc_port),
        ))
    return instances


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


class SandboxPopup(Gtk.Window):
    def __init__(self, args):
        super().__init__(title="Sandboxes")
        self.args = args
        self._hosted = bool(args.hosted)
        self._closing = False
        self._refresh_lock = threading.Lock()
        self._refresh_in_progress = False
        self._refresh_pending = False
        self._busy_instances = {}
        self._last_instances = []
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
        # TOP like the other popups, so the shell's shoulder tucks under the
        # waybar (overlay would stack on top of the bar and paint over it).
        # Except while a sandbox is attached: that is a fullscreen window,
        # which covers the TOP layer -- and switching or detaching is exactly
        # what this popup is for then. Transients are rebuilt on every open,
        # so the choice is re-made each time; when on overlay the window sits
        # fully below the bar instead of tucking under it (see
        # position_window), since nothing hides the shoulder up there.
        self._overlay = any(instance_attached(name) for name in known_instance_names())
        GtkLayerShell.set_layer(
            self,
            GtkLayerShell.Layer.OVERLAY if self._overlay else GtkLayerShell.Layer.TOP,
        )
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
        content.set_margin_top(6 if self._overlay else SHOULDER_H + 6)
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
        self.refresh_instances()

    def on_destroy(self, *_args):
        self._closing = True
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
        # Overlay mode (some sandbox attached): the window renders ABOVE the
        # waybar, so the wide shoulder that normally hides behind the bar
        # would sit on top of it. Draw only the body -- a plain rounded rect
        # at the same x-inset -- and position_window aligns it so the
        # content lands at the same height as every other popup's.
        if self._overlay:
            f_r = float(FILLET_R)
            btm_r = float(BOTTOM_R)
            left = float(SIDE_INSET)
            right = w - float(SIDE_INSET)
            cr.new_path()
            cr.move_to(left + f_r, 0.0)
            cr.line_to(right - f_r, 0.0)
            cr.arc(right - f_r, f_r, f_r, -math.pi / 2, 0.0)
            cr.line_to(right, h - btm_r)
            cr.arc(right - btm_r, h - btm_r, btm_r, 0.0, math.pi / 2)
            cr.line_to(left + btm_r, h)
            cr.arc(left + btm_r, h - btm_r, btm_r, math.pi / 2, math.pi)
            cr.line_to(left, f_r)
            cr.arc(left + f_r, f_r, f_r, math.pi, 3 * math.pi / 2)
            cr.close_path()
            return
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
        window, .popup-shell, .sandbox-popup, .popup-scroller,
        .popup-scroller viewport {
          background: transparent;
          background-image: none;
        }
        label {
          color: #cdd6f4;
        }
        .instance-row {
          background: #232634;
          border-radius: 8px;
          padding: 4px 8px;
        }
        .instance-name {
          color: #f5f5f5;
          font: 600 11px "Adwaita Sans";
        }
        .meta {
          color: #aeb6c8;
          font: 10px "Adwaita Sans";
        }
        .attached {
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
        button.attached-btn {
          background: #3f5c4a;
          color: #e8f5e9;
        }
        button.secondary {
          background: #3b4252;
          color: #cdd6f4;
        }
        button.kill-btn {
          background: #5c3f45;
          color: #f5e0e4;
          font: 600 12px "Symbols Nerd Font";
          padding: 2px 6px;
        }
        button.kill-btn:hover {
          background: #74424d;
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
                # On TOP the window starts 10px behind the bar so its wide
                # shoulder tucks underneath, putting the body top at
                # BAR_HEIGHT + SHOULDER_H - 10. Overlay mode draws the body
                # only, so start the window right at that same line -- the
                # rows land at exactly the height they have everywhere else.
                y = oy + BAR_HEIGHT - 10 + (SHOULDER_H if self._overlay else 0)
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
        # popupd issues its async `bar show` right before building this
        # window; give it a beat to land before the first visibility check
        # can conclude the bar is hidden and close a popup that just opened.
        time.sleep(0.4)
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

    def clear_rows(self):
        for child in list(self.list_box.get_children()):
            self.list_box.remove(child)

    def resize_to_content(self, row_count: int):
        visible_rows = max(1, row_count)
        rows_height = (
            visible_rows * ROW_HEIGHT
            + max(0, visible_rows - 1) * ROW_SPACING
        )
        list_height = min(MAX_LIST_HEIGHT, rows_height)
        window_height = list_height + BODY_HEIGHT_PAD + (0 if self._overlay else SHOULDER_H)
        self.scroller.set_min_content_height(list_height)
        self.scroller.set_max_content_height(MAX_LIST_HEIGHT)
        self.scroller.set_size_request(-1, list_height)
        self.shell.set_size_request(WINDOW_WIDTH, window_height)
        self.set_default_size(WINDOW_WIDTH, window_height)
        self.set_size_request(WINDOW_WIDTH, window_height)
        self.resize(WINDOW_WIDTH, window_height)

    def refresh_instances(self):
        if self._closing:
            return GLib.SOURCE_REMOVE
        with self._refresh_lock:
            if self._refresh_in_progress:
                self._refresh_pending = True
                return GLib.SOURCE_REMOVE
            self._refresh_in_progress = True
        threading.Thread(target=self._refresh_worker, daemon=True).start()
        return GLib.SOURCE_REMOVE

    def _refresh_worker(self):
        try:
            instances = list(DUMMY_INSTANCES) if self.args.dummy else load_instances()
            GLib.idle_add(self._finish_refresh, instances, None)
        except Exception as exc:
            GLib.idle_add(self._finish_refresh, [], str(exc))

    def _finish_refresh(self, instances, error):
        with self._refresh_lock:
            self._refresh_in_progress = False
            refresh_again = self._refresh_pending
            self._refresh_pending = False
        if self._closing:
            return GLib.SOURCE_REMOVE
        if error:
            print(f"sandbox-popup: refresh failed: {error}", flush=True)
            instances = self._last_instances
        self._last_instances = instances
        self.populate_instances(instances)
        if refresh_again:
            self.refresh_instances()
        elif not self.args.dummy:
            GLib.timeout_add(REFRESH_INTERVAL_MS, self.refresh_instances)
        return GLib.SOURCE_REMOVE

    def populate_instances(self, instances):
        self.resize_to_content(len(instances) if instances else 1)
        adjustment = self.scroller.get_vadjustment()
        scroll_position = adjustment.get_value()
        self.clear_rows()

        if not instances:
            placeholder = Gtk.Label(label="No sandboxes")
            placeholder.set_xalign(0)
            placeholder.get_style_context().add_class("meta")
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.get_style_context().add_class("instance-row")
            row.set_size_request(-1, ROW_HEIGHT)
            row.pack_start(placeholder, True, True, 0)
            self.list_box.pack_start(row, False, False, 0)

        for inst in instances:
            self.list_box.pack_start(self.make_instance_row(inst), False, False, 0)

        self.list_box.show_all()
        GLib.idle_add(self._restore_scroll_position, scroll_position)
        return GLib.SOURCE_REMOVE

    def _restore_scroll_position(self, value):
        if self._closing:
            return GLib.SOURCE_REMOVE
        adjustment = self.scroller.get_vadjustment()
        maximum = max(adjustment.get_lower(), adjustment.get_upper() - adjustment.get_page_size())
        adjustment.set_value(min(value, maximum))
        return GLib.SOURCE_REMOVE

    def make_instance_row(self, inst: Instance):
        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        outer.get_style_context().add_class("instance-row")
        outer.set_size_request(-1, ROW_HEIGHT)
        outer.set_valign(Gtk.Align.CENTER)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        info.set_hexpand(True)

        name = Gtk.Label()
        name.set_xalign(0)
        name.set_text(inst.name)
        name.get_style_context().add_class("instance-name")
        name.set_ellipsize(Pango.EllipsizeMode.END)
        name.set_max_width_chars(16)
        name.set_hexpand(True)

        meta_parts = []
        if inst.attached:
            meta_parts.append("attached")
        elif inst.running:
            meta_parts.append("running")
        else:
            meta_parts.append("stopped")
        if inst.vnc_on and inst.vnc_port:
            meta_parts.append(f"vnc :{inst.vnc_port}")
        meta = Gtk.Label()
        meta.set_xalign(0)
        meta.set_text(" · ".join(meta_parts))
        meta.get_style_context().add_class("meta")
        if inst.attached:
            meta.get_style_context().add_class("attached")
        meta.set_hexpand(True)

        info.pack_start(name, False, False, 0)
        info.pack_start(meta, False, False, 0)
        outer.pack_start(info, True, True, 0)

        busy_action = self._busy_instances.get(inst.name)
        if busy_action:
            btn = Gtk.Button(label=busy_action)
            btn.set_sensitive(False)
            outer.pack_end(btn, False, False, 0)
            return outer

        kill_btn = Gtk.Button(label=KILL_ICON)
        kill_btn.get_style_context().add_class("kill-btn")
        kill_btn.set_tooltip_text("Kill sandbox")
        kill_btn.connect("clicked", lambda *_: self.run_action(inst, "Killing...", self._kill_worker))
        outer.pack_end(kill_btn, False, False, 0)

        if inst.running:
            vnc_label = f"VNC :{inst.vnc_port}" if inst.vnc_on else "VNC off"
            vnc_btn = Gtk.Button(label=vnc_label)
            vnc_btn.get_style_context().add_class("secondary")
            vnc_btn.set_tooltip_text("Toggle the browser/VNC view")
            vnc_btn.connect("clicked", lambda *_: self.run_action(
                inst, "VNC...", self._vnc_toggle_worker))
            outer.pack_end(vnc_btn, False, False, 0)

            if inst.attached:
                btn = Gtk.Button(label="Detach")
                btn.get_style_context().add_class("attached-btn")
                btn.connect("clicked", lambda *_: self.run_action(
                    inst, "Detaching...", self._detach_worker))
            else:
                btn = Gtk.Button(label="Attach")
                btn.connect("clicked", lambda *_: self.run_action(
                    inst, "Attaching...", self._attach_worker))
            outer.pack_end(btn, False, False, 0)

        return outer

    def run_action(self, inst: Instance, busy_label: str, worker):
        if self.args.dummy:
            return
        self._busy_instances[inst.name] = busy_label
        self.populate_instances(self._last_instances)
        threading.Thread(target=worker, args=(inst,), daemon=True).start()

    def _attach_worker(self, inst: Instance):
        # One sandbox on the monitor at a time: detach the rest first.
        for other in self._last_instances:
            if other.name != inst.name and other.attached:
                sandbox_cli("detach", other.name)
        result = sandbox_cli("attach", inst.name)
        GLib.idle_add(self._on_action_result, inst.name, result, "attach")

    def _detach_worker(self, inst: Instance):
        result = sandbox_cli("detach", inst.name)
        GLib.idle_add(self._on_action_result, inst.name, result, "detach")

    def _kill_worker(self, inst: Instance):
        result = sandbox_cli("kill", inst.name)
        GLib.idle_add(self._on_action_result, inst.name, result, "kill")

    def _vnc_toggle_worker(self, inst: Instance):
        command = "sandbox-view stop" if inst.vnc_on else "sandbox-view start"
        result = sandbox_ssh(inst, command)
        GLib.idle_add(self._on_action_result, inst.name, result, command)

    def _on_action_result(self, name: str, result, action: str):
        self._busy_instances.pop(name, None)
        if result.returncode != 0:
            message = result.stderr.strip() or result.stdout.strip() or "unknown error"
            print(f"sandbox-popup: {action} {name} failed: {message}", flush=True)
        elif action == "attach":
            # The sandbox is now fullscreen on this output; get out of its
            # way. Hide the bar too: opening this popup set hidden_state
            # "show", and a self-closing popup is the one path where nothing
            # else puts it back -- the bar would stay pinned over the
            # attached sandbox no matter what the modifier key does.
            subprocess.Popen(
                ["swaymsg", f"bar {BAR_ID} hidden_state hide"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            GLib.idle_add(self.close)
            return GLib.SOURCE_REMOVE
        self.refresh_instances()
        return GLib.SOURCE_REMOVE


def main():
    args = parse_args()
    win = SandboxPopup(args)
    signal.signal(signal.SIGTERM, lambda *_: GLib.idle_add(win.close))
    signal.signal(signal.SIGINT, lambda *_: GLib.idle_add(win.close))
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
