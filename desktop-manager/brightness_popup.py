#!/usr/bin/env python3
import argparse
import json
import math
import os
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


ROW_HEIGHT = 52
BODY_WIDTH = 310
BODY_HEIGHT_PAD = 12
SIDE_INSET = 24
SHOULDER_H = 22
OUTER_R = 15
BOTTOM_R = OUTER_R / 2
FILLET_R = 10
BAR_HEIGHT = 30
WINDOW_WIDTH = BODY_WIDTH + SIDE_INSET * 2
WINDOW_HEIGHT = ROW_HEIGHT + BODY_HEIGHT_PAD + SHOULDER_H
BAR_ID = "mainbar"
RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
ACTIVE_FILE = f"{RUNTIME_DIR}/waybar-popup-active"
POPUP_NAME = "brightness"
FLASH_DEADLINE_FILE = f"{RUNTIME_DIR}/{POPUP_NAME}-popup-flash-deadline"
DAEMON_PID_FILE = f"{RUNTIME_DIR}/{POPUP_NAME}-popup-daemon.pid"
FLASH_HOLD_SECONDS = 1.0
APP_DIR = os.path.dirname(os.path.abspath(__file__))
SHELL_R, SHELL_G, SHELL_B = 0x49 / 255.0, 0x4D / 255.0, 0x64 / 255.0


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--x", type=int)
    parser.add_argument("--y", type=int)
    parser.add_argument("--center-bar", action="store_true")
    parser.add_argument("--hosted", action="store_true",
                        help="Window is hosted by popupd; never quit the GTK main loop.")
    parser.add_argument("--flash", action="store_true",
                        help="Auto-close once the flash deadline file expires.")
    parser.add_argument("--daemon", action="store_true",
                        help="Stay resident; signals control visibility: "
                             "USR1 flash-show/refresh, RTMIN toggle, USR2 hide.")
    parser.add_argument("--start-hidden", action="store_true",
                        help="With --daemon: don't show the window on start.")
    return parser.parse_args()


def sway_bar_show():
    subprocess.run(
        ["swaymsg", f"bar {BAR_ID} hidden_state show"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


def sway_bar_hide():
    subprocess.run(
        ["swaymsg", f"bar {BAR_ID} hidden_state hide"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


def clear_active_if_matches():
    try:
        with open(ACTIVE_FILE, "r", encoding="utf-8") as handle:
            if handle.read().strip() == POPUP_NAME:
                os.remove(ACTIVE_FILE)
    except OSError:
        pass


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


def get_brightness_percent():
    # brightnessctl -m: device,class,current,percent,max — derive the percent
    # from the raw values so slider math round-trips exactly.
    result = subprocess.run(
        ["brightnessctl", "-m"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "brightnessctl failed")
    fields = result.stdout.strip().split(",")
    current, maximum = int(fields[2]), int(fields[4])
    if maximum <= 0:
        raise RuntimeError("backlight reports zero max brightness")
    return max(0, min(100, round(current * 100 / maximum)))


def set_brightness_percent(percent: int):
    clamped = max(0, min(100, percent))
    return subprocess.run(
        ["brightnessctl", "set", f"{clamped}%"],
        capture_output=True,
        text=True,
        check=False,
    )


def bump_flash_deadline():
    try:
        with open(FLASH_DEADLINE_FILE, "w", encoding="utf-8") as handle:
            handle.write(f"{time.time() + FLASH_HOLD_SECONDS}\n")
    except OSError:
        pass


def read_flash_deadline():
    try:
        with open(FLASH_DEADLINE_FILE, "r", encoding="utf-8") as handle:
            return float(handle.read().strip())
    except (OSError, ValueError):
        return 0.0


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


class BrightnessPopup(Gtk.Window):
    def __init__(self, args):
        super().__init__(title="Brightness")
        self.args = args
        self._hosted = bool(args.hosted)
        self._closing = False
        self._daemon = bool(args.daemon)
        self._visible = False
        self._flash_mode = bool(args.flash)
        self._deadline_timer_running = False
        self._pending_percent = None
        self._commit_timeout_id = None
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_app_paintable(True)
        self.set_default_size(WINDOW_WIDTH, WINDOW_HEIGHT)
        self.set_size_request(WINDOW_WIDTH, WINDOW_HEIGHT)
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

        name = Gtk.Label()
        name.set_xalign(0)
        name.set_text("Display Brightness")
        name.get_style_context().add_class("sink-name")
        name.set_hexpand(True)

        self.slider = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.slider.set_draw_value(False)
        self.slider.set_hexpand(True)
        self.slider.set_round_digits(0)
        self.slider.set_size_request(-1, 10)
        # Nudge the trough+handle down/right within the row — the row has
        # slack below the info box, so this doesn't grow the popup.
        self.slider.set_margin_top(10)
        self.slider.set_margin_start(5)
        # change-value fires only for USER interaction (drag/click/keys);
        # value-changed also fires on programmatic set_value during refresh,
        # which must never write back to the backlight — a refresh racing a
        # map once committed a phantom 0%.
        self.slider.connect("change-value", self.on_slider_user_change)
        self.slider.connect("value-changed", self.on_slider_value_changed)

        self.percent_label = Gtk.Label(label="0")
        self.percent_label.set_width_chars(3)
        self.percent_label.set_xalign(1.0)
        self.percent_label.get_style_context().add_class("volume-value")
        # Match the slider's own margin_top so the value text sits at the
        # same vertical center as the trough/handle instead of the row's
        # original (pre-nudge) center.
        self.percent_label.set_margin_top(10)

        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        row.get_style_context().add_class("sink-row")
        row.set_size_request(-1, ROW_HEIGHT)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        info.set_hexpand(True)

        slider_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        slider_box.pack_start(self.slider, True, True, 0)
        slider_box.pack_end(self.percent_label, False, False, 0)

        info.pack_start(name, False, False, 0)
        info.pack_start(slider_box, False, False, 0)
        top.pack_start(info, True, True, 0)
        row.pack_start(top, False, False, 0)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        content.set_margin_top(SHOULDER_H + 6)
        content.set_margin_bottom(6)
        content.set_margin_start(SIDE_INSET + 6)
        content.set_margin_end(SIDE_INSET + 6)
        content.pack_start(row, False, False, 0)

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
        self.refresh_brightness()
        if self._flash_mode and not self._daemon:
            # One-shot flash: the clock starts now, when we become visible —
            # launch lag never eats into the display window. main() maps the
            # window right after this constructor returns.
            self._visible = True
            bump_flash_deadline()
            self._start_deadline_timer()

    def on_destroy(self, *_args):
        self._closing = True
        if self._commit_timeout_id is not None:
            GLib.source_remove(self._commit_timeout_id)
            self._commit_timeout_id = None
        if not self._hosted:
            Gtk.main_quit()

    # -- daemon visibility -------------------------------------------------
    # USR1 = flash-show (a key was pressed): show if hidden, restart the
    #        1s visible-time deadline, refresh the slider.
    # RTMIN = toggle persistent (waybar button click): no deadline.
    # USR2 = hide because another popup is taking over — leave the bar up.

    def flash_signal(self):
        if self._visible:
            if self._flash_mode:
                bump_flash_deadline()
            self.refresh_brightness()
            return False
        self._flash_mode = True
        self.show_popup()
        bump_flash_deadline()
        self._start_deadline_timer()
        return False

    def toggle_signal(self):
        if self._visible:
            self.hide_popup(hide_bar=True)
        else:
            self._flash_mode = False
            self.show_popup()
        return False

    def hide_signal(self):
        self.hide_popup(hide_bar=False)
        return False

    def show_popup(self):
        self.position_window()
        sway_bar_show()
        self.show_all()
        self._visible = True
        self.refresh_brightness()

    def hide_popup(self, hide_bar=True):
        if not self._visible:
            return
        self.hide()
        self._visible = False
        clear_active_if_matches()
        if hide_bar:
            sway_bar_hide()

    def _start_deadline_timer(self):
        if not self._deadline_timer_running:
            self._deadline_timer_running = True
            GLib.timeout_add(100, self.check_flash_deadline)

    def check_flash_deadline(self):
        if self._closing or not self._visible or not self._flash_mode:
            self._deadline_timer_running = False
            return GLib.SOURCE_REMOVE
        if time.time() > read_flash_deadline():
            self._deadline_timer_running = False
            if self._daemon:
                self.hide_popup(hide_bar=True)
            else:
                # One-shot: popupctl close owns the full teardown.
                subprocess.Popen(
                    [os.path.join(APP_DIR, "popupctl"), "close", POPUP_NAME],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def refresh_brightness(self):
        if self._closing:
            return GLib.SOURCE_REMOVE

        def worker():
            try:
                percent = get_brightness_percent()
            except Exception as exc:
                print(f"brightness-popup: read failed: {exc}", flush=True)
                return
            GLib.idle_add(self.apply_percent, percent)

        threading.Thread(target=worker, daemon=True).start()
        return GLib.SOURCE_REMOVE

    def apply_percent(self, percent: int):
        if self._closing or self._pending_percent is not None:
            return GLib.SOURCE_REMOVE
        self.slider.set_value(percent)
        self.percent_label.set_text(str(percent))
        return GLib.SOURCE_REMOVE

    def on_slider_value_changed(self, scale: Gtk.Scale):
        # Display only — commits happen exclusively via change-value.
        self.percent_label.set_text(str(int(round(scale.get_value()))))

    def on_slider_user_change(self, _scale, _scroll, value):
        value = int(round(max(0.0, min(100.0, value))))
        if self._flash_mode and self._visible:
            # Keep the popup up while the user is dragging.
            bump_flash_deadline()
        self._pending_percent = value
        if self._commit_timeout_id is not None:
            GLib.source_remove(self._commit_timeout_id)
        self._commit_timeout_id = GLib.timeout_add(150, self.commit_brightness)
        return False

    def commit_brightness(self):
        self._commit_timeout_id = None
        value, self._pending_percent = self._pending_percent, None
        if value is None:
            return GLib.SOURCE_REMOVE

        def worker():
            result = set_brightness_percent(value)
            if result.returncode != 0:
                print(
                    f"brightness-popup: set failed: "
                    f"{result.stderr.strip() or result.stdout.strip() or 'unknown error'}",
                    flush=True,
                )

        threading.Thread(target=worker, daemon=True).start()
        return GLib.SOURCE_REMOVE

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
        window, .popup-shell {
          background: transparent;
          background-image: none;
        }
        label {
          color: #cdd6f4;
        }
        .sink-row {
          background: #232634;
          border-radius: 8px;
          padding: 5px 8px;
        }
        .sink-name {
          color: #f5f5f5;
          font: 600 11px "Adwaita Sans";
        }
        .volume-value {
          color: #aeb6c8;
          font: 10px "Adwaita Sans";
        }
        scale {
          /* Theme default demands ~34px vertical; that overflows the fixed
             86px shell and erases the bottom gap around the panel. */
          min-height: 12px;
          padding: 0;
        }
        scale trough {
          background: #181825;
          border-radius: 9999px;
          min-height: 4px;
        }
        scale highlight {
          background: #f9e2af;
          border-radius: 9999px;
        }
        scale slider {
          background: #cdd6f4;
          border: none;
          min-width: 10px;
          min-height: 10px;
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
            if self._daemon and not self._visible:
                time.sleep(0.2)
                continue
            should_vanish = False
            if os.path.exists(ACTIVE_FILE):
                try:
                    active_popup = open(ACTIVE_FILE, "r", encoding="utf-8").read().strip()
                except OSError:
                    active_popup = POPUP_NAME
                if active_popup and active_popup != POPUP_NAME:
                    should_vanish = True
            if not should_vanish and not bar_is_visible():
                should_vanish = True
            if should_vanish:
                if self._daemon:
                    # Bar already gone or another popup owns it — just unmap.
                    GLib.idle_add(self.hide_popup, False)
                else:
                    GLib.idle_add(self.close)
                    return
            time.sleep(0.2)


def main():
    args = parse_args()
    win = BrightnessPopup(args)
    signal.signal(signal.SIGTERM, lambda *_: GLib.idle_add(win.close))
    signal.signal(signal.SIGINT, lambda *_: GLib.idle_add(win.close))
    if args.daemon:
        # nohup starts us with SIGHUP ignored, so use USR1/RTMIN/USR2.
        signal.signal(signal.SIGUSR1, lambda *_: GLib.idle_add(win.flash_signal))
        signal.signal(signal.SIGRTMIN, lambda *_: GLib.idle_add(win.toggle_signal))
        signal.signal(signal.SIGUSR2, lambda *_: GLib.idle_add(win.hide_signal))
        try:
            with open(DAEMON_PID_FILE, "w", encoding="utf-8") as fh:
                fh.write(f"{os.getpid()}\n")
        except OSError:
            pass
        if not args.start_hidden:
            GLib.idle_add(win.toggle_signal)
        try:
            Gtk.main()
        finally:
            try:
                if os.path.exists(DAEMON_PID_FILE):
                    with open(DAEMON_PID_FILE, "r", encoding="utf-8") as fh:
                        if fh.read().strip() == str(os.getpid()):
                            os.remove(DAEMON_PID_FILE)
            except OSError:
                pass
    else:
        win.show_all()
        Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
