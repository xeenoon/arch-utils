#!/usr/bin/env python3
"""Battery popup: live draw stats + the battery saver switchboard.

Transient popup (built by popupd on open, destroyed on close) in the
same visual shell as the volume/brightness popups. Shows capacity,
watts and time-remaining straight from sysfs (2s refresh while open),
one checkbox per battery-saver lever for surgical control, a target-Hz
field for the refresh lever, and a master button that forces every
lever on (or reverts them all).
"""
import argparse
import math
import os
import shutil
import signal
import subprocess
import threading

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GtkLayerShell", "0.1")

from gi.repository import Gdk, GLib, Gtk, GtkLayerShell  # noqa: E402

import battery_saver  # noqa: E402

BODY_WIDTH = 310
SIDE_INSET = 24
SHOULDER_H = 22
OUTER_R = 15
BOTTOM_R = OUTER_R / 2
FILLET_R = 10
BAR_HEIGHT = 30
WINDOW_WIDTH = BODY_WIDTH + SIDE_INSET * 2
REFRESH_MS = 2000
SHELL_R, SHELL_G, SHELL_B = 0x49 / 255.0, 0x4D / 255.0, 0x64 / 255.0


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--x", type=int)
    parser.add_argument("--y", type=int)
    parser.add_argument("--center-bar", action="store_true")
    parser.add_argument("--hosted", action="store_true",
                        help="Window is hosted by popupd; never quit the GTK main loop.")
    return parser.parse_args()


def battery_device() -> str:
    base = "/sys/class/power_supply"
    try:
        entries = sorted(os.listdir(base))
    except OSError:
        return ""
    for entry in entries:
        try:
            with open(f"{base}/{entry}/type", encoding="ascii") as fh:
                if fh.read().strip() == "Battery":
                    return f"{base}/{entry}"
        except OSError:
            continue
    return ""


def read_int(path: str) -> int:
    try:
        with open(path, encoding="ascii") as fh:
            return int(fh.read().strip())
    except (OSError, ValueError):
        return -1


def read_battery() -> dict:
    """One concrete reading: status, capacity %, watts, hours left."""
    device = battery_device()
    reading = {"status": "Unknown", "capacity": -1, "watts": -1.0,
               "hours": -1.0}
    if not device:
        return reading
    try:
        with open(f"{device}/status", encoding="ascii") as fh:
            reading["status"] = fh.read().strip()
    except OSError:
        pass
    reading["capacity"] = read_int(f"{device}/capacity")
    current_ua = read_int(f"{device}/current_now")
    voltage_uv = read_int(f"{device}/voltage_now")
    charge_uah = read_int(f"{device}/charge_now")
    if current_ua > 0 and voltage_uv > 0:
        reading["watts"] = current_ua * voltage_uv / 1e12
        if charge_uah > 0 and reading["status"] == "Discharging":
            reading["hours"] = charge_uah / current_ua
    return reading


def get_focused_output_rect():
    result = subprocess.run(["swaymsg", "-t", "get_outputs", "-r"],
                            capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return None
    try:
        import json
        outputs = json.loads(result.stdout)
    except ValueError:
        return None
    for output in outputs:
        if output.get("focused"):
            rect = output.get("rect") or {}
            return (rect.get("x", 0), rect.get("y", 0),
                    rect.get("width", 0), rect.get("height", 0))
    return None


class BatteryPopup(Gtk.Window):
    def __init__(self, args):
        super().__init__(title="Battery")
        self.args = args
        self._hosted = bool(args.hosted)
        self._closing = False
        self._refresh_timer_id = 0
        self._syncing = False  # guards checkbox handlers during UI sync
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_app_paintable(True)
        self.set_size_request(WINDOW_WIDTH, -1)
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
        name.set_text("Battery")
        name.get_style_context().add_class("sink-name")
        name.set_hexpand(True)

        self.stats_label = Gtk.Label(label="reading...")
        self.stats_label.set_xalign(0)
        self.stats_label.get_style_context().add_class("volume-value")

        # one checkbox per saver lever; refresh and screen_timeout get
        # value fields. Fields have NO key/commit handlers by design:
        # values are read when a lever is applied and persisted when
        # the popup closes.
        self.lever_checks = {}
        levers_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        for lever in battery_saver.LEVER_NAMES:
            check = Gtk.CheckButton(label=battery_saver.LEVER_LABELS[lever])
            check.get_style_context().add_class("lever-check")
            check.connect("toggled", self.on_lever_toggled, lever)
            self.lever_checks[lever] = check
            if lever == "refresh":
                self.hz_entry = self.make_value_entry(
                    str(battery_saver.get_target_hz()), 3)
                levers_box.pack_start(
                    self.value_row(check, self.hz_entry, "Hz"),
                    False, False, 0)
            elif lever == "screen_timeout":
                self.timeout_entry = self.make_value_entry(
                    str(battery_saver.get_timeout_seconds()), 4)
                # the field only makes sense while the lever is on
                self.timeout_entry.set_sensitive(False)
                self.have_swayidle = bool(shutil.which("swayidle"))
                if not self.have_swayidle:
                    # without swayidle the lever can never engage;
                    # grey the whole row out instead of letting the
                    # checkbox bounce back off
                    check.set_label(battery_saver.LEVER_LABELS[lever]
                                    + " (install swayidle)")
                    check.set_sensitive(False)
                levers_box.pack_start(
                    self.value_row(check, self.timeout_entry, "s"),
                    False, False, 0)
            else:
                levers_box.pack_start(check, False, False, 0)

        self.saver_button = Gtk.Button(label="Enable battery saver")
        self.saver_button.get_style_context().add_class("saver-button")
        self.saver_button.connect("clicked", self.on_saver_clicked)

        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        row.get_style_context().add_class("sink-row")
        row.pack_start(name, False, False, 0)
        row.pack_start(self.stats_label, False, False, 0)
        row.pack_start(levers_box, False, False, 0)
        row.pack_start(self.saver_button, False, False, 0)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        content.set_margin_top(SHOULDER_H + 6)
        content.set_margin_bottom(6)
        content.set_margin_start(SIDE_INSET + 6)
        content.set_margin_end(SIDE_INSET + 6)
        content.pack_start(row, False, False, 0)

        self.shell = Gtk.DrawingArea()
        self.shell.connect("draw", self.on_shell_draw)

        overlay = Gtk.Overlay()
        overlay.add(self.shell)
        overlay.add_overlay(content)
        overlay.set_overlay_pass_through(content, False)
        self.add(overlay)

        self.apply_css()

        # Gtk.Overlay sizes itself from its main child only — overlaid
        # content would be clipped. Size the shell to the content's
        # natural height so the window wraps it exactly and the gap
        # under the button equals the side gaps. GTK3 counts only
        # visible widgets in preferred-size (so show the subtree first)
        # and the CSS must already be installed or the default theme's
        # larger fonts inflate the measurement.
        content.show_all()
        _min_h, natural_h = content.get_preferred_height_for_width(
            WINDOW_WIDTH)
        self.shell.set_size_request(WINDOW_WIDTH, natural_h)

        self.position_window()
        self.refresh()
        self._refresh_timer_id = GLib.timeout_add(REFRESH_MS, self.refresh)

    def make_value_entry(self, text: str, max_length: int) -> Gtk.Entry:
        entry = Gtk.Entry()
        entry.set_width_chars(max_length + 1)
        entry.set_max_length(max_length)
        entry.set_text(text)
        entry.get_style_context().add_class("hz-entry")
        return entry

    def value_row(self, check, entry, unit: str) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        box.pack_start(check, False, False, 0)
        box.pack_start(entry, False, False, 0)
        unit_label = Gtk.Label(label=unit)
        unit_label.get_style_context().add_class("volume-value")
        box.pack_start(unit_label, False, False, 0)
        return box

    # -- data ----------------------------------------------------------------

    def refresh(self) -> bool:
        if self._closing:
            self._refresh_timer_id = 0
            return GLib.SOURCE_REMOVE
        reading = read_battery()
        parts = []
        if reading["capacity"] >= 0:
            parts.append(f"{reading['capacity']}% · {reading['status']}")
        if reading["watts"] >= 0:
            parts.append(f"{reading['watts']:.1f} W draw")
        if reading["hours"] >= 0:
            hours = int(reading["hours"])
            minutes = int((reading["hours"] - hours) * 60)
            parts.append(f"~{hours}h {minutes:02d}m left")
        self.stats_label.set_text(" · ".join(parts) if parts
                                  else "no battery found")
        self.sync_lever_ui()
        return GLib.SOURCE_CONTINUE

    def sync_lever_ui(self) -> None:
        self._syncing = True
        for lever, check in self.lever_checks.items():
            check.set_active(battery_saver.lever_is_active(lever))
        self.timeout_entry.set_sensitive(
            self.lever_checks["screen_timeout"].get_active())
        if battery_saver.all_active():
            self.saver_button.set_label("Disable battery saver")
        else:
            self.saver_button.set_label("Enable battery saver")
        self._syncing = False

    # -- saver interactions ----------------------------------------------------

    def on_lever_toggled(self, check, lever: str) -> None:
        if self._syncing:
            return
        turn_on = check.get_active()
        if lever == "screen_timeout":
            self.timeout_entry.set_sensitive(turn_on)
        if turn_on:
            # read the value fields at apply time (not via key events)
            self.commit_pref_values()
        self.run_saver_job(lambda: [battery_saver.apply_lever(lever)
                                    if turn_on else
                                    battery_saver.revert_lever(lever)])

    def on_saver_clicked(self, _button) -> None:
        if battery_saver.all_active():
            self.run_saver_job(battery_saver.disable)
        else:
            self.commit_pref_values()
            self.run_saver_job(battery_saver.enable)

    def run_saver_job(self, job) -> None:
        self.saver_button.set_sensitive(False)

        def worker():
            actions = job()
            GLib.idle_add(self.on_saver_done, actions)

        threading.Thread(target=worker, daemon=True).start()

    def on_saver_done(self, actions) -> bool:
        for line in actions:
            print(f"battery-saver: {line}", flush=True)
        self.saver_button.set_sensitive(True)
        self.refresh()
        return GLib.SOURCE_REMOVE

    def commit_pref_values(self) -> None:
        """Persist both value fields (clamped; invalid text reverts)."""
        text = self.hz_entry.get_text().strip()
        try:
            hz = max(10, min(240, int(text)))
            battery_saver.set_target_hz(hz)
            self.hz_entry.set_text(str(hz))
        except ValueError:
            self.hz_entry.set_text(str(battery_saver.get_target_hz()))
        text = self.timeout_entry.get_text().strip()
        try:
            seconds = max(5, min(7200, int(text)))
            battery_saver.set_timeout_seconds(seconds)
            self.timeout_entry.set_text(str(seconds))
        except ValueError:
            self.timeout_entry.set_text(
                str(battery_saver.get_timeout_seconds()))

    def reconcile_running_levers(self) -> None:
        """Called on close: if a lever is running with an older value
        than the freshly committed prefs, restart it with the new one."""
        levers = battery_saver.read_state()["levers"]
        jobs = []
        refresh_saved = levers.get("refresh")
        if refresh_saved is not None and \
                refresh_saved.get("target") != battery_saver.get_target_hz():
            jobs.append("refresh")
        timeout_saved = levers.get("screen_timeout")
        if timeout_saved is not None and \
                battery_saver.lever_is_active("screen_timeout") and \
                timeout_saved.get("seconds") != \
                battery_saver.get_timeout_seconds():
            jobs.append("screen_timeout")
        if not jobs:
            return

        def worker():
            for lever in jobs:
                battery_saver.revert_lever(lever)
                message = battery_saver.apply_lever(lever)
                print(f"battery-saver: reapplied {lever}: {message}",
                      flush=True)

        threading.Thread(target=worker, daemon=True).start()

    # -- window plumbing (same shell as the other popups) -----------------------

    def on_destroy(self, *_args):
        self._closing = True
        if self._refresh_timer_id != 0:
            GLib.source_remove(self._refresh_timer_id)
            self._refresh_timer_id = 0
        # values commit on close, never via key listeners
        self.commit_pref_values()
        self.reconcile_running_levers()
        if not self._hosted:
            Gtk.main_quit()

    def position_window(self):
        if self.args.center_bar:
            rect = get_focused_output_rect()
            if rect:
                ox, oy, ow, _oh = rect
                x = ox + (ow // 2) - (WINDOW_WIDTH // 2)
                y = oy + BAR_HEIGHT - 10
            else:
                x, y = 0, BAR_HEIGHT
        else:
            x = self.args.x if self.args.x is not None else 0
            y = self.args.y if self.args.y is not None else BAR_HEIGHT
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.LEFT, max(x, 0))
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, max(y, 0))

    def on_shell_draw(self, _widget, cr):
        alloc = _widget.get_allocation()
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
          /* bottom padding 8 + content margin 6 = 14px under the
             button, matching the 8 + 6 side gaps */
          padding: 5px 8px 8px 8px;
        }
        .sink-name {
          color: #f5f5f5;
          font: 600 11px "Adwaita Sans";
        }
        .volume-value {
          color: #aeb6c8;
          font: 10px "Adwaita Sans";
        }
        .lever-check label {
          color: #cdd6f4;
          font: 10px "Adwaita Sans";
        }
        .lever-check check {
          min-width: 12px;
          min-height: 12px;
          /* no fade/scale animation: state flips instantly */
          transition: none;
        }
        .lever-check {
          transition: none;
        }
        .hz-entry {
          background: #181825;
          color: #f5f5f5;
          border: 1px solid #45475a;
          border-radius: 4px;
          font: 10px "Adwaita Sans";
          min-height: 18px;
          padding: 0 4px;
        }
        .hz-entry:disabled {
          /* obviously not editable: dark grey text on a lighter box */
          background: #2b2d40;
          color: #6c7086;
          border-color: #3a3c50;
        }
        .saver-button {
          background: #a83232;
          color: #ffffff;
          border-radius: 6px;
          border: none;
          box-shadow: none;
          font: 600 10px "Adwaita Sans";
          min-height: 22px;
          padding: 2px 8px;
        }
        .saver-button:hover {
          background: #bd3e3e;
        }
        .saver-button:disabled {
          background: #6e3a3a;
          color: #cdb5b5;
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


def main():
    args = parse_args()
    win = BatteryPopup(args)
    signal.signal(signal.SIGTERM, lambda *_: GLib.idle_add(win.close))
    signal.signal(signal.SIGINT, lambda *_: GLib.idle_add(win.close))
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
