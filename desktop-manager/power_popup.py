#!/usr/bin/env python3
"""Power menu popup for the host or an isolated sandbox session.

Unlike volume/brightness/launcher this one does not use the centred
bar area: it drops straight down from wherever the power button was
clicked (the pointer position at open time). Same shell design as the
other popups, a fixed vertical list of actions instead of a live list.

Suspend/hibernate preserve the running kernel userspace; restart/power-off
"reconstruct" actions commit the browser/tmux/Sway snapshot first.  Exact
disk resume is guarded by hibernate_setup.py, so an unsafe or unconfigured
host never receives a blind ``systemctl hibernate`` request.
"""
import argparse
import json
import math
import os
import signal
import subprocess
import sys
import threading
import time

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GtkLayerShell", "0.1")

from gi.repository import Gdk, GLib, Gtk, GtkLayerShell, Pango


ROW_HEIGHT = 28
ROW_SPACING = 2
BODY_WIDTH = 306
BODY_HEIGHT_PAD = 10
SIDE_INSET = 20
SHOULDER_H = 22
OUTER_R = 15
BOTTOM_R = OUTER_R / 2
FILLET_R = 10
BAR_HEIGHT = 30

APP_DIR = os.path.dirname(os.path.abspath(__file__))
SESSION_SCRIPT = os.path.join(APP_DIR, "sway_session.py")
HIBERNATE_SETUP_SCRIPT = os.path.join(APP_DIR, "hibernate_setup.py")

# The session-restore stack is opt-in at deploy time (./deploy.sh
# --session-restore writes this sentinel). When it is absent the reconstruct and
# exact-resume actions are still shown but refuse to run, so a clean desktop
# never captures or replays a session.
_STATE_ROOT = os.path.join(
    os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"),
    "desktop-manager",
)
SESSION_RESTORE_FLAG = os.path.join(_STATE_ROOT, "session-restore.enabled")
SESSION_RESTORE_DISABLED_MESSAGE = (
    "Session restore is disabled — redeploy with ./deploy.sh --session-restore"
)


def session_restore_enabled():
    return os.path.exists(SESSION_RESTORE_FLAG)
SHELL_R, SHELL_G, SHELL_B = 0x49 / 255.0, 0x4D / 255.0, 0x64 / 255.0

RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
ACTIVE_FILE = f"{RUNTIME_DIR}/waybar-popup-active"
POPUP_NAME = "power"
BAR_ID = "mainbar"

# id, label, symbolic icon, mode (direct/reconstruct/exact), whether it is a
# "destructive" (red-on-hover) action, and the command to run.
HOST_POWER_ACTIONS = [
    ("suspend", "Suspend (RAM; instant wake)", "weather-clear-night-symbolic", "direct", False,
     ["systemctl", "suspend"]),
    ("hybrid-sleep", "Hybrid sleep — exact + fallback", "document-save-symbolic", "exact", False,
     ["systemctl", "hybrid-sleep"]),
    ("hibernate", "Hibernate — resume exactly", "document-save-symbolic", "exact", False,
     ["systemctl", "hibernate"]),
    ("restart", "Restart (clean)", "system-reboot-symbolic", "direct", False,
     ["systemctl", "reboot"]),
    ("shutdown", "Power off (clean)", "system-shutdown-symbolic", "direct", True,
     ["systemctl", "poweroff"]),
    ("restart-reconstruct", "Restart — reconstruct session", "system-reboot-symbolic",
     "reconstruct", False, ["systemctl", "reboot"]),
    ("shutdown-reconstruct", "Power off — reconstruct session", "system-shutdown-symbolic",
     "reconstruct", True, ["systemctl", "poweroff"]),
]

SANDBOX_POWER_ACTIONS = [
    ("pause-session", "Pause session", "text:󰏤",
     "direct", False, ["sandbox", "session", "pause"]),
    ("close-session", "Close session", "text:󰅖",
     "direct", True, ["sandbox", "session", "close"]),
]


def power_actions(sandbox_session=None):
    if sandbox_session is None:
        sandbox_session = os.environ.get("SANDBOX_SESSION", "").lower() in {
            "1", "true", "yes", "on",
        }
    return SANDBOX_POWER_ACTIONS if sandbox_session else HOST_POWER_ACTIONS


POWER_ACTIONS = power_actions()

LIST_HEIGHT = len(POWER_ACTIONS) * ROW_HEIGHT + (len(POWER_ACTIONS) - 1) * ROW_SPACING
WINDOW_WIDTH = BODY_WIDTH + SIDE_INSET * 2
STATUS_HEIGHT = 26
WINDOW_HEIGHT = LIST_HEIGHT + BODY_HEIGHT_PAD + SHOULDER_H


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--hosted", action="store_true")
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument("--start-hidden", action="store_true")
    parser.add_argument("--center-bar", action="store_true")
    parser.add_argument("--flash", action="store_true")
    parser.add_argument("--x", type=int)
    parser.add_argument("--y", type=int)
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


def get_focused_output_rect():
    result = subprocess.run(
        ["swaymsg", "-t", "get_outputs"],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        return None
    import json
    try:
        outputs = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    for output in outputs:
        if output.get("focused"):
            rect = output.get("rect") or {}
            return rect.get("x", 0), rect.get("y", 0), rect.get("width", 0), rect.get("height", 0)
    return None


def sway_bar(state: str):
    subprocess.run(
        ["swaymsg", f"bar {BAR_ID} hidden_state {state}"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
    )


def bar_is_visible():
    if subprocess.run(["pgrep", "-x", "waybar"],
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                      check=False).returncode != 0:
        return False
    result = subprocess.run(
        ["swaymsg", "-t", "get_bar_config", BAR_ID],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        return True
    import json
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return True
    return payload.get("hidden_state") == "show" or payload.get("mode") == "dock"


def clear_active_if_matches():
    try:
        with open(ACTIVE_FILE, "r", encoding="utf-8") as handle:
            if handle.read().strip() == POPUP_NAME:
                os.remove(ACTIVE_FILE)
    except OSError:
        pass


def exact_resume_preflight(runner=subprocess.run):
    """Return (ready, user-facing detail, report) without changing the host."""
    try:
        result = runner(
            [sys.executable, HIBERNATE_SETUP_SCRIPT, "check", "--json"],
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"Exact resume check failed: {exc}", {}
    try:
        report = json.loads(result.stdout)
    except (json.JSONDecodeError, TypeError):
        report = {}
    if result.returncode == 0 and report.get("exact_resume_ready") is True:
        return True, "Exact resume is ready", report
    blockers = report.get("blockers") or []
    if blockers:
        detail = "; ".join(str(value) for value in blockers)
    else:
        detail = result.stderr.strip() or "hibernate is not configured safely"
    return False, f"Exact resume unavailable: {detail}", report


def guarded_exact_power_action(command, *, runner=subprocess.run, popen=subprocess.Popen):
    """Preflight and launch an exact sleep transition; testable without GTK."""
    ready, detail, report = exact_resume_preflight(runner=runner)
    if not ready:
        return False, detail, report
    action = command[-1] if command else ""
    capability_name = {
        "hibernate": "hibernate",
        "hybrid-sleep": "hybrid_sleep",
    }.get(action)
    capability = (report.get("login1") or {}).get(capability_name) if capability_name else None
    if capability is not None and capability not in {"yes", "challenge"}:
        return (
            False,
            f"Exact resume unavailable: logind reports {action} capability {capability!r}",
            report,
        )
    popen(command, start_new_session=True)
    return True, detail, report


def perform_power_action(mode: str, action_id: str, command, *, popen=subprocess.Popen):
    """Launch a direct transition or the transactional snapshot wrapper."""
    if mode == "reconstruct":
        return popen(
            [
                sys.executable,
                SESSION_SCRIPT,
                "save",
                "--reason",
                action_id,
                "--then",
                *command,
            ],
            start_new_session=True,
        )
    return popen(command, start_new_session=True)


class PowerPopup(Gtk.Window):
    def __init__(self, args):
        super().__init__(title="Power")
        self.args = args
        self._hosted = bool(args.hosted)
        self._daemon = bool(args.daemon)
        self._closing = False
        self._visible = False
        self._action_busy = False
        self.action_buttons = []

        self.set_decorated(False)
        self.set_resizable(False)
        self.set_app_paintable(True)
        self.set_default_size(WINDOW_WIDTH, WINDOW_HEIGHT)
        self.set_size_request(WINDOW_WIDTH, WINDOW_HEIGHT)
        self.set_type_hint(Gdk.WindowTypeHint.POPUP_MENU)
        self.connect("destroy", self.on_destroy)
        self.connect("key-press-event", self.on_key_press)

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)

        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.TOP)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.ON_DEMAND)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.TOP, True)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.LEFT, True)

        list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=ROW_SPACING)
        for action in POWER_ACTIONS:
            list_box.pack_start(self.make_action_row(action), False, False, 0)

        self.status_label = Gtk.Label(label="")
        self.status_label.set_xalign(0)
        self.status_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.status_label.set_tooltip_text("")
        self.status_label.get_style_context().add_class("power-status")
        self.status_label.set_size_request(-1, STATUS_HEIGHT)
        self.status_label.set_no_show_all(True)
        self.status_label.hide()

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        content.set_margin_top(SHOULDER_H + 6)
        content.set_margin_bottom(6)
        content.set_margin_start(SIDE_INSET + 6)
        content.set_margin_end(SIDE_INSET + 6)
        content.pack_start(list_box, True, True, 0)
        content.pack_start(self.status_label, False, False, 0)

        self.shell = Gtk.DrawingArea()
        self.shell.set_size_request(WINDOW_WIDTH, WINDOW_HEIGHT)
        self.shell.connect("draw", self.on_shell_draw)

        overlay = Gtk.Overlay()
        overlay.add(self.shell)
        overlay.add_overlay(content)
        overlay.set_overlay_pass_through(content, False)
        self.add(overlay)

        self.apply_css()
        self.position_window()
        self.start_bar_watch()

    # -- action rows -------------------------------------------------------
    def make_action_row(self, action):
        _id, label_text, icon_name, mode, danger, _cmd = action
        btn = Gtk.Button()
        ctx = btn.get_style_context()
        ctx.add_class("power-row")
        if danger:
            ctx.add_class("danger")
        btn.set_size_request(-1, ROW_HEIGHT)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.set_margin_start(8)
        row.set_margin_end(8)

        if icon_name.startswith("text:"):
            icon = Gtk.Label(label=icon_name.removeprefix("text:"))
        else:
            icon = Gtk.Image.new_from_icon_name(icon_name, Gtk.IconSize.MENU)
        icon.get_style_context().add_class("power-icon")
        row.pack_start(icon, False, False, 0)

        label = Gtk.Label(label=label_text)
        label.set_xalign(0)
        label.get_style_context().add_class("power-label")
        row.pack_start(label, True, True, 0)

        if mode in ("reconstruct", "exact"):
            badge = Gtk.Image.new_from_icon_name("document-save-symbolic",
                                                 Gtk.IconSize.MENU)
            badge.get_style_context().add_class("power-badge")
            row.pack_end(badge, False, False, 0)

        btn.add(row)
        btn.connect("clicked", lambda *_: self.run_action(action))
        self.action_buttons.append(btn)
        return btn

    def run_action(self, action):
        action_id, _label, _icon, mode, _danger, command = action
        if self._action_busy:
            return
        if mode in ("reconstruct", "exact") and not session_restore_enabled():
            # Buttons ship in every build; only a --session-restore deploy makes
            # them functional. Surface the actionable reason instead of running.
            self._set_action_busy(False, SESSION_RESTORE_DISABLED_MESSAGE)
            return
        if mode == "exact":
            self._set_action_busy(True, "Checking encrypted hibernation readiness…")
            threading.Thread(
                target=self._exact_action_worker,
                args=(command,),
                daemon=True,
            ).start()
            return
        if mode == "reconstruct":
            self._set_action_busy(True, "Saving browser, terminals, and Sway state…")
            # The early overlay adapter must capture the desktop itself, not
            # this menu. A failed save calls _show_action_failure and brings
            # the popup back with the actionable error still visible.
            self.hide_popup(hide_bar=True)
            threading.Thread(
                target=self._reconstruct_action_worker,
                args=(action_id, command),
                daemon=True,
            ).start()
            return
        self.hide_popup(hide_bar=True)
        perform_power_action(mode, action_id, command)

    def _set_action_busy(self, busy, message=""):
        self._action_busy = bool(busy)
        for button in self.action_buttons:
            button.set_sensitive(not busy)
        self.status_label.set_text(message)
        self.status_label.set_tooltip_text(message)
        show_status = bool(message)
        self.status_label.set_no_show_all(not show_status)
        self.status_label.set_visible(show_status)
        height = WINDOW_HEIGHT + (STATUS_HEIGHT if show_status else 0)
        self.shell.set_size_request(WINDOW_WIDTH, height)
        self.set_default_size(WINDOW_WIDTH, height)
        self.set_size_request(WINDOW_WIDTH, height)
        self.resize(WINDOW_WIDTH, height)

    def _show_action_failure(self, message):
        self._set_action_busy(False, message)
        self.show_popup()
        return False

    def _launch_transition(self, command):
        self._set_action_busy(False, "")
        self.hide_popup(hide_bar=True)
        subprocess.Popen(command, start_new_session=True)
        return False

    def _exact_action_worker(self, command):
        def schedule_transition(argv, **_kwargs):
            GLib.idle_add(self._launch_transition, argv)

        ready, detail, _report = guarded_exact_power_action(
            command, popen=schedule_transition
        )
        if not ready:
            GLib.idle_add(self._show_action_failure, detail)

    def _reconstruct_action_worker(self, action_id, command):
        try:
            result = subprocess.run(
                [
                    sys.executable,
                    SESSION_SCRIPT,
                    "save",
                    "--reason",
                    action_id,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as exc:
            GLib.idle_add(self._show_action_failure, f"Session save failed: {exc}")
            return
        if result.returncode != 0:
            detail = result.stderr.strip()
            try:
                payload = json.loads(result.stdout.splitlines()[-1])
                detail = "; ".join(payload.get("errors") or []) or detail
            except (json.JSONDecodeError, IndexError, AttributeError):
                pass
            GLib.idle_add(
                self._show_action_failure,
                f"Session save failed: {detail or 'see session status report'}",
            )
            return
        GLib.idle_add(self._launch_transition, command)

    # -- shell drawing (shared design with the other popups) ---------------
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
        window, .popup-shell, .power-popup { background: transparent; background-image: none; }
        label { color: #cdd6f4; }
        .power-row {
          background: transparent;
          border: none;
          border-radius: 6px;
          box-shadow: none;
          outline: none;
          padding: 0;
          min-height: 0;
        }
        .power-row:hover { background: #3a3f52; }
        .power-row.danger:hover { background: #4a2f38; }
        .power-row.danger:hover .power-label { color: #f5c9d1; }
        .power-label { color: #dfe3f0; font: 11px "Adwaita Sans"; }
        .power-icon { color: #cdd6f4; }
        .power-badge { color: #838a9e; }
        .power-status {
          color: #f5c2c7;
          font: 10px "Adwaita Sans";
          padding: 4px 8px 0 8px;
        }
        """
        provider = Gtk.CssProvider()
        provider.load_from_data(css)
        # popupd swaps this provider in/out on show/hide so the popups'
        # screen-global selectors never cross-style each other.
        self.css_provider = provider
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def position_window(self):
        # Centred under the bar, same as the volume/brightness/launcher popups.
        rect = get_focused_output_rect()
        if rect:
            ox, oy, ow, _oh = rect
            x = ox + (ow // 2) - (WINDOW_WIDTH // 2)
            y = oy + BAR_HEIGHT - 10
        else:
            x, y = current_pointer_position()
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.LEFT, max(x, 0))
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, max(y, 0))

    # -- daemon visibility contract (same shape popupd drives) -------------
    def flash_signal(self):
        # Power menu has no auto-close; a flash just means show.
        if not self._visible:
            self.show_popup()
        return False

    def toggle_signal(self):
        if self._visible:
            self.hide_popup(hide_bar=True)
        else:
            self.show_popup()
        return False

    def hide_signal(self):
        self.hide_popup(hide_bar=False)
        return False

    def show_popup(self):
        self.position_window()
        sway_bar("show")
        self.show_all()
        self._visible = True

    def hide_popup(self, hide_bar=True):
        if not self._visible:
            return
        self.hide()
        self._visible = False
        clear_active_if_matches()
        if hide_bar:
            sway_bar("hide")

    def on_key_press(self, _widget, event):
        if event.keyval == Gdk.KEY_Escape:
            if self._hosted:
                self.hide_popup(hide_bar=True)
            else:
                self.close()
            return True
        return False

    def on_destroy(self, *_args):
        self._closing = True
        if not self._hosted:
            Gtk.main_quit()

    def start_bar_watch(self):
        threading.Thread(target=self._bar_watch_worker, daemon=True).start()

    def _bar_watch_worker(self):
        # Vanish if another popup takes the bar, or the bar goes away.
        while not self._closing:
            if self._daemon and not self._visible:
                time.sleep(0.2)
                continue
            should_vanish = False
            if os.path.exists(ACTIVE_FILE):
                try:
                    active = open(ACTIVE_FILE, "r", encoding="utf-8").read().strip()
                except OSError:
                    active = POPUP_NAME
                if active and active != POPUP_NAME:
                    should_vanish = True
            if not should_vanish and not bar_is_visible():
                should_vanish = True
            if should_vanish:
                if self._daemon:
                    GLib.idle_add(self.hide_popup, False)
                else:
                    GLib.idle_add(self.close)
                    return
            time.sleep(0.2)


def main():
    args = parse_args()
    win = PowerPopup(args)
    signal.signal(signal.SIGTERM, lambda *_: GLib.idle_add(win.close))
    signal.signal(signal.SIGINT, lambda *_: GLib.idle_add(win.close))
    if args.daemon:
        signal.signal(signal.SIGUSR1, lambda *_: GLib.idle_add(win.flash_signal))
        signal.signal(signal.SIGRTMIN, lambda *_: GLib.idle_add(win.toggle_signal))
        signal.signal(signal.SIGUSR2, lambda *_: GLib.idle_add(win.hide_signal))
        if not args.start_hidden:
            GLib.idle_add(win.toggle_signal)
        Gtk.main()
    else:
        win.show_popup()
        Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
