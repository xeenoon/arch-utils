#!/usr/bin/env python3
"""Sandbox manager popup: the codex-sway-sandbox instances, one row each.

Hangs under the waybar like every other popup. Each row shows an
instance's state (running/paused/stopped, attached, VNC port) with:

  Attach   put that sandbox's desktop fullscreen on this monitor as a
           native window (`sandbox attach`); any other attached sandbox
           is detached first, so exactly one is ever on screen
  Detach   release the monitor, sandbox keeps running
  VNC      the port under the instance name is green while the browser/VNC
           view is listening and grey while attach has it switched off
  State    pause a running sandbox, resume a paused one, or restart a
           sandbox that stopped unsafely
  󰆴        kill the sandbox: container + instance directory

State comes straight from the sandbox project's own on-disk layout
(instances/<name>/meta/instance.json, legacy instance.env, attach.state,
attach-watch.pid) plus TCP probes of the per-instance ports; actions shell out to the
project's `sandbox` launcher so this popup can never disagree with the
CLI about semantics. Point SANDBOX_MANAGER_DIR elsewhere to override
the default checkout location.
"""

import argparse
import fcntl
import json
import math
import os
import shutil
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
PAUSE_ICON = "󰏤"
PLAY_ICON = "󰐊"

PODMAN_BOOT_ERROR = "current system boot ID differs from cached boot ID"
BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"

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
    state: str
    attached: bool
    vnc_on: bool

    @property
    def running(self) -> bool:
        return self.state == "running"

    @property
    def paused(self) -> bool:
        return self.state == "paused"

    @property
    def stopped(self) -> bool:
        return self.state == "stopped"


DUMMY_INSTANCES = [
    Instance("codex-sway-sandbox-8484", 6080, 5900, 2223, "running", True, False),
    Instance("gtk-proof", 6081, 5901, 2224, "paused", False, False),
    Instance("scratch", 6082, 5902, 2225, "stopped", False, False),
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


def prepare_restart_after_reboot() -> bool:
    """Clear only stale, boot-scoped Podman state before retrying restart.

    This is deliberately called only after the stopped-sandbox restart command
    reports Podman's boot-ID error. The image/container store and instance
    directories are outside both cleanup targets and remain untouched.
    """
    podman_dir = os.path.join(SANDBOX_DIR, ".local", "podman")
    runroot = os.path.join(podman_dir, "runroot")
    runtime_tmp = os.path.join(podman_dir, "xdg-runtime", "libpod", "tmp")
    alive_file = os.path.join(runtime_tmp, "alive")
    lock_path = os.path.join(podman_dir, "boot-recovery.lock")

    try:
        with open(BOOT_ID_PATH, encoding="ascii") as fh:
            current_boot = fh.read().strip()
    except OSError:
        return False
    if not current_boot:
        return False

    os.makedirs(podman_dir, exist_ok=True)
    with open(lock_path, "a", encoding="ascii") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            try:
                with open(alive_file, encoding="ascii") as fh:
                    cached_boot = fh.read().strip()
            except FileNotFoundError:
                # Another restart worker already cleared it.
                return True

            if cached_boot == current_boot:
                # Another restart worker already recovered and retried.
                return True
            if not cached_boot:
                return False

            for path in (runroot, runtime_tmp):
                try:
                    shutil.rmtree(path)
                except FileNotFoundError:
                    pass
            return True
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)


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


def parse_instance_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, dict):
        return {}
    return payload


def load_instance_config(name: str) -> dict:
    meta = os.path.join(instance_dir(name), "meta")
    data = parse_instance_json(os.path.join(meta, "instance.json"))
    if data:
        return data
    return parse_instance_env(os.path.join(meta, "instance.env"))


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


def instance_state(name: str) -> str:
    result = sandbox_cli("state", name)
    state = result.stdout.strip()
    return state if result.returncode == 0 and state in {"running", "paused", "stopped"} else "stopped"


def sandbox_states() -> dict[str, str]:
    """Read all container states with one Podman query via the launcher."""
    result = sandbox_cli("states")
    if result.returncode != 0:
        message = result.stderr.strip() or result.stdout.strip() or "sandbox status query failed"
        print(f"sandbox-popup: status query failed: {message}", flush=True)
        # Keep the filesystem-backed rows available for recovery actions. A
        # failed status query must not make a stuck sandbox impossible to kill.
        return {}
    states = {}
    for line in result.stdout.splitlines():
        name, separator, state = line.partition("\t")
        if separator and state in {"running", "paused", "stopped", "created", "exited", "dead"}:
            states[name] = "paused" if state == "paused" else (
                "running" if state == "running" else "stopped"
            )
    return states


def load_instances() -> list:
    instances = []
    states = sandbox_states()
    for name in known_instance_names():
        config = load_instance_config(name)

        def port_of(key):
            try:
                return int(config[key])
            except (KeyError, TypeError, ValueError):
                return None

        ssh_port = port_of("SSH_PORT")
        vnc_port = port_of("VNC_PORT")
        attached = instance_attached(name)
        state = "running" if attached else states.get(name, "stopped")
        instances.append(Instance(
            name=name,
            web_port=port_of("WEB_PORT"),
            vnc_port=vnc_port,
            ssh_port=ssh_port,
            # A paused process can leave its listen socket connectable from the
            # kernel backlog, so ports cannot distinguish paused from running.
            # The sandbox CLI reads Podman's lifecycle state and probes stale
            # "running" records left behind by unsafe exits.
            state=state,
            attached=attached,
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
        self._action_errors = {}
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
        self.action_warning = Gtk.Label()
        self.action_warning.set_xalign(0)
        self.action_warning.set_line_wrap(True)
        self.action_warning.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.action_warning.set_selectable(True)
        self.action_warning.set_no_show_all(True)
        self.action_warning.get_style_context().add_class("action-warning")
        content.pack_start(self.action_warning, False, False, 0)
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
        .vnc-on {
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
        button.kill-btn {
          background: #5c3f45;
          color: #f5e0e4;
          font: 600 12px "Symbols Nerd Font";
          padding: 2px 6px;
        }
        button.kill-btn:hover {
          background: #74424d;
        }
        button.state-btn {
          background: #3b5261;
          color: #d8eef5;
          font: 600 12px "Symbols Nerd Font";
          padding: 2px 6px;
        }
        button.state-btn:hover {
          background: #476779;
        }
        label.crashed {
          color: #f38ba8;
          font: 10px "Adwaita Sans";
        }
        .action-warning {
          color: #f9e2af;
          font: 600 10px "Adwaita Sans";
          padding: 2px 0 4px 0;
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

    def resize_to_content(self, row_count: int, warning_height: int = 0):
        visible_rows = max(1, row_count)
        rows_height = (
            visible_rows * ROW_HEIGHT
            + max(0, visible_rows - 1) * ROW_SPACING
        )
        list_height = min(MAX_LIST_HEIGHT, rows_height)
        window_height = list_height + warning_height + BODY_HEIGHT_PAD + SHOULDER_H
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
        known_names = {inst.name for inst in instances}
        messages = [
            f"⚠ Kill failed for {name}: {message}"
            for name, message in self._action_errors.items()
            if name in known_names
        ]
        if messages:
            self.action_warning.set_text("\n".join(messages))
            self.action_warning.show()
            _minimum, natural = self.action_warning.get_preferred_height_for_width(BODY_WIDTH - 12)
            warning_height = natural
        else:
            self.action_warning.hide()
            warning_height = 0
        self.resize_to_content(len(instances) if instances else 1, warning_height)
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

        meta = Gtk.Label()
        meta.set_xalign(0)
        meta.set_text(f"VNC :{inst.vnc_port}" if inst.vnc_port else "VNC unavailable")
        meta.get_style_context().add_class("meta")
        if inst.vnc_on:
            meta.get_style_context().add_class("vnc-on")

        meta_line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        meta_line.pack_start(meta, False, False, 0)
        if inst.stopped:
            crashed = Gtk.Label(label="crashed")
            crashed.get_style_context().add_class("crashed")
            meta_line.pack_start(crashed, False, False, 0)

        info.pack_start(name, False, False, 0)
        info.pack_start(meta_line, False, False, 0)
        outer.pack_start(info, True, True, 0)

        busy_action = self._busy_instances.get(inst.name)
        if busy_action:
            btn = Gtk.Button(label=busy_action)
            btn.set_sensitive(False)
            outer.pack_end(btn, False, False, 0)
            return outer

        kill_btn = Gtk.Button(label=KILL_ICON)
        kill_btn.get_style_context().add_class("kill-btn")
        kill_btn.connect("clicked", lambda *_: self.run_action(inst, "Killing...", self._kill_worker))
        outer.pack_end(kill_btn, False, False, 0)

        if inst.running:
            state_btn = Gtk.Button(label=PAUSE_ICON)
            state_btn.connect("clicked", lambda *_: self.run_action(
                inst, "Pausing...", self._pause_worker))
        elif inst.paused:
            state_btn = Gtk.Button(label=PLAY_ICON)
            state_btn.connect("clicked", lambda *_: self.run_action(
                inst, "Resuming...", self._resume_worker))
        else:
            state_btn = Gtk.Button(label=PLAY_ICON)
            state_btn.connect("clicked", lambda *_: self.run_action(
                inst, "Restarting...", self._restart_worker))
        state_btn.get_style_context().add_class("state-btn")
        outer.pack_end(state_btn, False, False, 0)

        if inst.running:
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
        self._action_errors.pop(inst.name, None)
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

    def _pause_worker(self, inst: Instance):
        result = sandbox_cli("pause", inst.name)
        GLib.idle_add(self._on_action_result, inst.name, result, "pause")

    def _resume_worker(self, inst: Instance):
        result = sandbox_cli("resume", inst.name)
        GLib.idle_add(self._on_action_result, inst.name, result, "resume")

    def _restart_worker(self, inst: Instance):
        # The create/reuse form recovers stale containers and retains the
        # instance's persistent home and workspace. --no-ssh keeps this popup
        # worker noninteractive once the recovered desktop is ready.
        result = sandbox_cli("--no-ssh", inst.name)
        error_text = f"{result.stdout}\n{result.stderr}"
        if result.returncode != 0 and PODMAN_BOOT_ERROR in error_text:
            try:
                retry_ready = prepare_restart_after_reboot()
            except OSError as exc:
                detail = result.stderr.rstrip()
                result = subprocess.CompletedProcess(
                    args=["sandbox", "--no-ssh", inst.name],
                    returncode=1,
                    stdout=result.stdout,
                    stderr=f"{detail}\nrestart cache cleanup failed: {exc}",
                )
            else:
                if retry_ready:
                    result = sandbox_cli("--no-ssh", inst.name)
        GLib.idle_add(self._on_action_result, inst.name, result, "restart")

    def _on_action_result(self, name: str, result, action: str):
        self._busy_instances.pop(name, None)
        if result.returncode != 0:
            message = result.stderr.strip() or result.stdout.strip() or "unknown error"
            if action == "kill":
                self._action_errors[name] = message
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
