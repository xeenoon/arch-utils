#!/usr/bin/env python3
import argparse
import json
import math
import os
import re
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
ROW_HEIGHT = 52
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
MAX_LIST_HEIGHT = VISIBLE_ROWS * ROW_HEIGHT + (VISIBLE_ROWS - 1) * ROW_SPACING
MIN_LIST_HEIGHT = ROW_HEIGHT
MIN_WINDOW_HEIGHT = MIN_LIST_HEIGHT + BODY_HEIGHT_PAD + SHOULDER_H
BAR_ID = "mainbar"
RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
ACTIVE_FILE = f"{RUNTIME_DIR}/waybar-popup-active"
POPUP_NAME = "volume"
FLASH_DEADLINE_FILE = f"{RUNTIME_DIR}/{POPUP_NAME}-popup-flash-deadline"
DAEMON_PID_FILE = f"{RUNTIME_DIR}/{POPUP_NAME}-popup-daemon.pid"
FLASH_HOLD_SECONDS = 1.0
APP_DIR = os.path.dirname(os.path.abspath(__file__))
SHELL_R, SHELL_G, SHELL_B = 0x49 / 255.0, 0x4D / 255.0, 0x64 / 255.0

# "Now playing" card that sits below the sink list. Height + the gap above it
# get added to the window whenever a media player is present.
NOWPLAYING_H = 46
NOWPLAYING_GAP = 8

# Minimum gap between volume writes while dragging. Throttle, not debounce:
# writes go out during the drag (not just on release) but no faster than this.
VOLUME_COMMIT_MS = 60

SINK_LINE = re.compile(r"^(\*?)\s*(\d+)\.\s+(.+?)\s+\[vol:\s*([0-9.]+)([^\]]*)\]$")


@dataclass
class AudioSink:
    sink_id: int
    name: str
    volume_percent: int
    active: bool
    muted: bool


@dataclass
class NowPlaying:
    player: str
    status: str
    title: str
    artist: str
    album: str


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


def wpctl(*args: str):
    return subprocess.run(
        ["wpctl", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def load_audio_sinks():
    result = wpctl("status")
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or "wpctl status failed")

    sinks = []
    in_sinks = False
    for raw in result.stdout.splitlines():
        if "├─ Sinks:" in raw:
            in_sinks = True
            continue
        if not in_sinks:
            continue
        if raw.strip().startswith("├─ Sources:") or raw.strip().startswith("├─ Filters:") or raw.strip().startswith("└─ Streams:"):
            break
        normalized = raw.replace("│", " ").strip()
        match = SINK_LINE.match(normalized)
        if not match:
            continue
        active_marker, sink_id, name, volume, state = match.groups()
        sinks.append(
            AudioSink(
                sink_id=int(sink_id),
                name=name.strip(),
                volume_percent=max(0, min(100, round(float(volume) * 100))),
                active=active_marker == "*",
                muted="MUTED" in state.split(),
            )
        )
    return sinks


def set_default_sink(sink_id: int):
    return wpctl("set-default", str(sink_id))


def set_sink_volume(sink_id: int, percent: int):
    clamped = max(0, min(100, percent))
    return wpctl("set-volume", str(sink_id), f"{clamped / 100.0:.2f}")


def set_sink_mute(sink_id: int, muted: bool):
    return wpctl("set-mute", str(sink_id), "1" if muted else "0")


def draw_mute_icon(widget, cr, muted: bool):
    """Draw a compact speaker glyph rather than relying on emoji fonts."""
    allocation = widget.get_allocation()
    width, height = allocation.width, allocation.height
    # GTK may give the drawing area more than its requested height; keep the
    # icon itself on a fixed 14px canvas so the mute slash never stretches.
    x0 = (width - 14.0) / 2.0
    y0 = (height - 14.0) / 2.0
    cr.set_line_width(1.5)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    if muted:
        cr.set_source_rgb(0.95, 0.55, 0.66)
    else:
        cr.set_source_rgb(0.80, 0.84, 0.96)

    mid = y0 + 7.0
    cr.move_to(x0 + 2.0, mid - 2.5)
    cr.line_to(x0 + 5.0, mid - 2.5)
    cr.line_to(x0 + 8.5, mid - 5.0)
    cr.line_to(x0 + 8.5, mid + 5.0)
    cr.line_to(x0 + 5.0, mid + 2.5)
    cr.line_to(x0 + 2.0, mid + 2.5)
    cr.close_path()
    cr.stroke()
    if muted:
        cr.move_to(x0 + 4.0, y0 + 4.0)
        cr.line_to(x0 + 10.0, y0 + 10.0)
    else:
        cr.arc(x0 + 8.0, mid, 3.5, -0.75, 0.75)
    cr.stroke()
    return False


# -- now playing (MPRIS) ---------------------------------------------------
# playerctl speaks MPRIS, the freedesktop media-player standard. Every player
# that exposes it -- the YouTube Music PWA, Spotify, VLC, mpv, ... -- shows up
# here with no extra code. To add a non-MPRIS source later, write another
# loader that returns a NowPlaying and merge it in below; nothing else changes.
_NP_SEP = "\x1f"  # unit separator: won't appear inside titles/artists
_NP_FORMAT = _NP_SEP.join(
    ["{{playerName}}", "{{status}}", "{{title}}", "{{artist}}", "{{album}}"]
)


def load_now_playing():
    """Return the most relevant NowPlaying, or None if nothing is loaded.

    A player that is actively Playing wins; otherwise the first paused/stopped
    player with real metadata is used so a paused track still shows.
    """
    try:
        result = subprocess.run(
            ["playerctl", "-a", "metadata", "--format", _NP_FORMAT],
            capture_output=True,
            text=True,
            check=False,
            timeout=1.5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None

    fallback = None
    for line in result.stdout.splitlines():
        parts = line.split(_NP_SEP)
        if len(parts) < 5:
            continue
        player, status, title, artist, album = (p.strip() for p in parts[:5])
        if not (title or artist):
            continue
        entry = NowPlaying(
            player=player,
            status=status,
            title=title,
            artist=artist,
            album=album,
        )
        if status == "Playing":
            return entry
        if fallback is None:
            fallback = entry
    return fallback


def player_control(player: str, command: str):
    args = ["playerctl"]
    if player:
        args += ["-p", player]
    args.append(command)
    try:
        subprocess.run(args, capture_output=True, text=True, check=False, timeout=1.5)
    except (OSError, subprocess.SubprocessError):
        pass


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


class VolumePopup(Gtk.Window):
    def __init__(self, args):
        super().__init__(title="Volume")
        self.args = args
        self._hosted = bool(args.hosted)
        self._closing = False
        self._daemon = bool(args.daemon)
        self._visible = False
        self._flash_mode = bool(args.flash)
        self._deadline_timer_running = False
        self._refresh_lock = threading.Lock()
        self._refresh_in_progress = False
        self._refresh_pending = False
        self._refresh_timer_scheduled = False
        self._busy_sinks = {}
        # _pending_volume is a *temporary* UI override: the value the user is
        # dragging toward, shown until the write lands and hardware agrees.
        # Cleared in _on_volume_result so volume keys can move the slider again.
        self._pending_volume = {}
        self._volume_inflight = {}   # sink_id -> value of the write in progress
        self._volume_timer = {}      # sink_id -> throttle/trailing commit timer
        self._last_sinks = []
        self._nowplaying_visible = False
        self._current_player = ""
        self._np_icon_name = None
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

        # Now-playing card, built once and toggled by update_now_playing().
        # Realize its children (show_all) then hide the container; no_show_all
        # keeps the window's show_all from re-revealing it while empty.
        self.now_playing = self._build_now_playing()
        self.now_playing.show_all()
        self.now_playing.set_no_show_all(True)
        self.now_playing.hide()
        content.pack_start(self.now_playing, False, False, 0)

        content.set_halign(Gtk.Align.FILL)
        content.set_valign(Gtk.Align.FILL)

        self.shell = Gtk.DrawingArea()
        self.shell.set_size_request(WINDOW_WIDTH, MIN_WINDOW_HEIGHT)
        self.shell.connect("draw", self.on_shell_draw)

        overlay = Gtk.Overlay()
        overlay.add(self.shell)
        overlay.add_overlay(content)
        overlay.set_overlay_pass_through(content, False)

        self.add(overlay)

        self.apply_css()
        self.position_window()
        self.start_bar_watch()
        self.refresh_sinks()
        if self._flash_mode and not self._daemon:
            # One-shot flash: the clock starts now, when we become visible —
            # launch lag never eats into the display window. main() maps the
            # window right after this constructor returns.
            self._visible = True
            bump_flash_deadline()
            self._start_deadline_timer()

    # -- daemon visibility -------------------------------------------------
    # USR1 = flash-show (a key was pressed): show if hidden, restart the
    #        1s visible-time deadline, refresh the sliders.
    # RTMIN = toggle persistent (waybar button click): no deadline.
    # USR2 = hide because another popup is taking over — leave the bar up.

    def flash_signal(self):
        if self._visible:
            if self._flash_mode:
                bump_flash_deadline()
            self.refresh_sinks()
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
        self.refresh_sinks()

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

    def on_destroy(self, *_args):
        self._closing = True
        for timeout_id in list(self._volume_timer.values()):
            GLib.source_remove(timeout_id)
        self._volume_timer.clear()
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
        window, .popup-shell, .volume-popup, .popup-scroller,
        .popup-scroller viewport {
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
        .mute-button {
          background: transparent;
          border: none;
          min-width: 16px;
          min-height: 18px;
          padding: 0;
        }
        .mute-button:hover {
          background: #3b4053;
        }
        .mute-button-muted {
          color: #f38ba8;
        }
        .now-playing-card {
          background: #232634;
          border-radius: 8px;
          padding: 4px 10px;
        }
        .np-glyph {
          color: #89b4fa;
          font: 15px "Adwaita Sans";
        }
        .np-title {
          color: #f5f5f5;
          font: 600 11px "Adwaita Sans";
        }
        .np-meta {
          color: #aeb6c8;
          font: 10px "Adwaita Sans";
        }
        .np-control {
          padding: 0 2px;
          min-width: 24px;
          min-height: 22px;
        }
        .np-control-icon {
          font: 11px "DejaVu Sans";
        }
        button {
          background: #4c566a;
          color: #f5f5f5;
          border-radius: 6px;
          border: 1px solid transparent;
          box-shadow: none;
          outline: none;
          padding: 0 8px;
          min-height: 18px;
          font: 600 10px "Adwaita Sans";
        }
        button:hover {
          background: #5a657d;
        }
        button.active-btn {
          background: #3f5c4a;
          color: #e8f5e9;
        }
        scale trough {
          background: #181825;
          border-radius: 9999px;
          min-height: 4px;
        }
        scale highlight {
          background: #89b4fa;
          border-radius: 9999px;
        }
        scale slider {
          background: #cdd6f4;
          border: none;
          min-width: 10px;
          min-height: 10px;
          border-radius: 9999px;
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

    def clear_rows(self):
        for child in list(self.list_box.get_children()):
            self.list_box.remove(child)

    def resize_to_list_height(self, list_height: int):
        list_height = min(MAX_LIST_HEIGHT, max(MIN_LIST_HEIGHT, list_height))
        extra = (NOWPLAYING_GAP + NOWPLAYING_H) if self._nowplaying_visible else 0
        window_height = list_height + BODY_HEIGHT_PAD + SHOULDER_H + extra
        self.scroller.set_min_content_height(list_height)
        self.scroller.set_max_content_height(MAX_LIST_HEIGHT)
        self.scroller.set_size_request(-1, list_height)
        self.shell.set_size_request(WINDOW_WIDTH, window_height)
        self.set_default_size(WINDOW_WIDTH, window_height)
        self.set_size_request(WINDOW_WIDTH, window_height)
        self.resize(WINDOW_WIDTH, window_height)

    def refresh_sinks(self):
        if self._closing:
            return GLib.SOURCE_REMOVE
        with self._refresh_lock:
            if self._refresh_in_progress:
                self._refresh_pending = True
                return GLib.SOURCE_REMOVE
            self._refresh_in_progress = True
        threading.Thread(target=self._refresh_sinks_worker, daemon=True).start()
        return GLib.SOURCE_REMOVE

    def _refresh_sinks_worker(self):
        try:
            sinks = load_audio_sinks()
            error = None
        except Exception as exc:
            sinks = self._last_sinks
            error = str(exc)
        now_playing = load_now_playing()  # never raises; None when no player
        GLib.idle_add(self._finish_refresh, sinks, error, now_playing)

    def _finish_refresh(self, sinks, error, now_playing):
        with self._refresh_lock:
            self._refresh_in_progress = False
            refresh_again = self._refresh_pending
            self._refresh_pending = False
        if self._closing:
            return GLib.SOURCE_REMOVE
        if error:
            print(f"volume-popup: sink refresh failed: {error}", flush=True)
        else:
            self._last_sinks = sinks
        # Set now-playing visibility before populate_sinks(): the resize it
        # triggers reads self._nowplaying_visible to size the window.
        self.update_now_playing(now_playing)
        self.populate_sinks(sinks)
        if refresh_again:
            self.refresh_sinks()
        elif (not self._daemon or self._visible) and not self._refresh_timer_scheduled:
            # Guard: every entry point (slider commits, USR1 signals) funnels
            # here — without the flag each one would stack another 1s chain.
            # A hidden daemon stops polling; show_popup() restarts the chain.
            self._refresh_timer_scheduled = True
            GLib.timeout_add(1000, self._scheduled_refresh)
        return GLib.SOURCE_REMOVE

    def _scheduled_refresh(self):
        self._refresh_timer_scheduled = False
        return self.refresh_sinks()

    def populate_sinks(self, sinks):
        adjustment = self.scroller.get_vadjustment()
        current_scroll = adjustment.get_value()
        self.clear_rows()

        if not sinks:
            placeholder = Gtk.Label(label="No audio devices found")
            placeholder.set_xalign(0)
            placeholder.get_style_context().add_class("volume-value")
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.get_style_context().add_class("sink-row")
            row.set_size_request(-1, ROW_HEIGHT)
            row.pack_start(placeholder, True, True, 0)
            self.list_box.pack_start(row, False, False, 0)

        for sink in sinks:
            self.list_box.pack_start(self.make_sink_row(sink), False, False, 0)

        self.list_box.show_all()
        _minimum, natural = self.list_box.get_preferred_height()
        self.resize_to_list_height(natural)
        GLib.idle_add(self._restore_scroll_position, current_scroll)
        return GLib.SOURCE_REMOVE

    def _restore_scroll_position(self, value):
        if self._closing:
            return GLib.SOURCE_REMOVE
        adjustment = self.scroller.get_vadjustment()
        maximum = max(adjustment.get_lower(), adjustment.get_upper() - adjustment.get_page_size())
        adjustment.set_value(min(value, maximum))
        return GLib.SOURCE_REMOVE

    def make_sink_row(self, sink: AudioSink):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        outer.get_style_context().add_class("sink-row")
        outer.set_size_request(-1, ROW_HEIGHT)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        info.set_hexpand(True)

        name = Gtk.Label()
        name.set_xalign(0)
        name.set_text(sink.name)
        name.get_style_context().add_class("sink-name")
        name.set_ellipsize(Pango.EllipsizeMode.END)
        name.set_max_width_chars(22)
        name.set_hexpand(True)

        info.pack_start(name, False, False, 0)
        top.pack_start(info, True, True, 0)

        busy_action = self._busy_sinks.get(sink.sink_id)
        if busy_action:
            btn = Gtk.Button(label=busy_action)
            btn.set_sensitive(False)
        elif sink.active:
            btn = Gtk.Button(label="Active")
            btn.set_sensitive(False)
            btn.get_style_context().add_class("active-btn")
        else:
            btn = Gtk.Button(label="Use")
            btn.connect("clicked", lambda *_: self.activate_sink(sink, btn))
        btn.set_size_request(64, 18)
        btn.set_valign(Gtk.Align.CENTER)
        top.pack_end(btn, False, False, 0)

        slider_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        slider = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        slider.set_draw_value(False)
        slider.set_hexpand(True)
        slider.set_round_digits(0)
        slider.set_size_request(-1, 10)
        slider.set_value(self._pending_volume.get(sink.sink_id, sink.volume_percent))
        # change-value fires only for USER interaction; value-changed (used
        # for the label below) also fires on programmatic set_value and row
        # teardown during refresh, and must never write back to the sink.
        slider.connect(
            "change-value",
            lambda _scale, _scroll, value, sink_id=sink.sink_id: self.on_slider_user_change(sink_id, value),
        )
        slider_box.pack_start(slider, True, True, 0)

        percent = Gtk.Label(label=f"{self._pending_volume.get(sink.sink_id, sink.volume_percent)}")
        percent.set_width_chars(3)
        percent.set_xalign(0.0)
        percent.get_style_context().add_class("volume-value")
        slider.connect("value-changed", lambda scale, label=percent: label.set_text(str(int(round(scale.get_value())))))
        slider_box.pack_end(percent, False, False, 0)

        mute_button = Gtk.Button()
        mute_button.set_tooltip_text("Unmute output" if sink.muted else "Mute output")
        mute_button.set_size_request(16, 18)
        mute_button.get_style_context().add_class("mute-button")
        if sink.muted:
            mute_button.get_style_context().add_class("mute-button-muted")
        icon = Gtk.DrawingArea()
        icon.set_size_request(14, 14)
        icon.connect("draw", lambda widget, cr: draw_mute_icon(widget, cr, sink.muted))
        mute_button.add(icon)
        mute_button.connect("clicked", lambda *_: self.toggle_sink_mute(sink))
        slider_box.pack_end(mute_button, False, False, 0)

        info.pack_start(slider_box, False, False, 0)
        outer.pack_start(top, False, False, 0)
        return outer

    def on_slider_user_change(self, sink_id: int, value):
        value = int(round(max(0.0, min(100.0, value))))
        if self._flash_mode and self._visible:
            # Keep the popup up while the user is dragging.
            bump_flash_deadline()
        # Record the latest target immediately; the throttle timer (below) and
        # the in-flight completion handler both read from here, so every commit
        # sends the newest value the user has reached.
        self._pending_volume[sink_id] = value
        self._arm_commit(sink_id)
        return False

    def _arm_commit(self, sink_id: int):
        # One throttle timer per sink. Not cancelled on each movement, so it
        # keeps a steady write cadence instead of firing only when the drag
        # stops. If a write is already in flight, its completion re-arms us.
        if sink_id in self._volume_timer or sink_id in self._volume_inflight:
            return
        self._volume_timer[sink_id] = GLib.timeout_add(
            VOLUME_COMMIT_MS, self._commit_volume_change, sink_id
        )

    def _commit_volume_change(self, sink_id: int):
        self._volume_timer.pop(sink_id, None)
        value = self._pending_volume.get(sink_id)
        if value is None:
            return GLib.SOURCE_REMOVE
        if sink_id in self._volume_inflight:
            # A write is running; wait for it, then commit the newest value.
            self._arm_commit(sink_id)
            return GLib.SOURCE_REMOVE
        self._volume_inflight[sink_id] = value
        threading.Thread(
            target=self._set_volume_worker,
            args=(sink_id, value),
            daemon=True,
        ).start()
        return GLib.SOURCE_REMOVE

    def _set_volume_worker(self, sink_id: int, value: int):
        result = set_sink_volume(sink_id, value)
        GLib.idle_add(self._on_volume_result, sink_id, value, result)

    def _on_volume_result(self, sink_id: int, value: int, result):
        self._volume_inflight.pop(sink_id, None)
        pending = self._pending_volume.get(sink_id)
        if result.returncode != 0:
            print(
                f"volume-popup: set volume for sink {sink_id} failed: "
                f"{result.stderr.strip() or result.stdout.strip() or 'unknown error'}",
                flush=True,
            )
        elif pending == value:
            # The write landed and no newer drag arrived: drop the UI override
            # so the next refresh renders the real wpctl value. This is what
            # lets hardware volume keys move the slider again.
            self._pending_volume.pop(sink_id, None)
        # A newer value showed up mid-write (pending != value): leave it in
        # place and commit it. The stale `value` never clobbers the newer one.
        if self._pending_volume.get(sink_id) is not None:
            self._arm_commit(sink_id)
        self.refresh_sinks()
        return GLib.SOURCE_REMOVE

    def toggle_sink_mute(self, sink: AudioSink):
        if self._flash_mode and self._visible:
            bump_flash_deadline()
        threading.Thread(
            target=self._set_mute_worker,
            args=(sink.sink_id, not sink.muted),
            daemon=True,
        ).start()

    def _set_mute_worker(self, sink_id: int, muted: bool):
        result = set_sink_mute(sink_id, muted)
        GLib.idle_add(self._on_mute_result, sink_id, result)

    def _on_mute_result(self, sink_id: int, result):
        if result.returncode != 0:
            print(
                f"volume-popup: set mute for sink {sink_id} failed: "
                f"{result.stderr.strip() or result.stdout.strip() or 'unknown error'}",
                flush=True,
            )
        self.refresh_sinks()
        return GLib.SOURCE_REMOVE

    def activate_sink(self, sink: AudioSink, button: Gtk.Button):
        self._busy_sinks[sink.sink_id] = "Switching..."
        button.set_sensitive(False)
        button.set_label("Switching...")
        threading.Thread(target=self._activate_sink_worker, args=(sink.sink_id,), daemon=True).start()

    def _activate_sink_worker(self, sink_id: int):
        result = set_default_sink(sink_id)
        GLib.idle_add(self._on_activate_result, sink_id, result)

    def _on_activate_result(self, sink_id: int, result):
        self._busy_sinks.pop(sink_id, None)
        if result.returncode != 0:
            print(
                f"volume-popup: set default sink {sink_id} failed: "
                f"{result.stderr.strip() or result.stdout.strip() or 'unknown error'}",
                flush=True,
            )
        self.refresh_sinks()
        return GLib.SOURCE_REMOVE

    # -- now playing -------------------------------------------------------
    def _build_now_playing(self):
        card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        card.get_style_context().add_class("now-playing-card")
        card.set_size_request(-1, NOWPLAYING_H)
        card.set_margin_top(NOWPLAYING_GAP)

        glyph = Gtk.Label(label="♪")  # ♪
        glyph.get_style_context().add_class("np-glyph")
        glyph.set_valign(Gtk.Align.CENTER)
        card.pack_start(glyph, False, False, 0)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        info.set_hexpand(True)
        info.set_valign(Gtk.Align.CENTER)

        self.np_title = Gtk.Label()
        self.np_title.set_xalign(0)
        self.np_title.get_style_context().add_class("np-title")
        self.np_title.set_ellipsize(Pango.EllipsizeMode.END)
        self.np_title.set_max_width_chars(24)

        self.np_meta = Gtk.Label()
        self.np_meta.set_xalign(0)
        self.np_meta.get_style_context().add_class("np-meta")
        self.np_meta.set_ellipsize(Pango.EllipsizeMode.END)
        self.np_meta.set_max_width_chars(28)

        info.pack_start(self.np_title, False, False, 0)
        info.pack_start(self.np_meta, False, False, 0)
        card.pack_start(info, True, True, 0)

        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        controls.set_valign(Gtk.Align.CENTER)
        controls.pack_start(
            self._control_button("⏮", "previous"),
            False, False, 0,
        )
        self.np_playpause = self._control_button(
            "▶", "play-pause"
        )
        controls.pack_start(self.np_playpause, False, False, 0)
        controls.pack_start(
            self._control_button("⏭", "next"),
            False, False, 0,
        )
        card.pack_end(controls, False, False, 0)
        return card

    def _control_button(self, icon_text, command):
        btn = Gtk.Button()
        icon = Gtk.Label(label=icon_text)
        icon.get_style_context().add_class("np-control-icon")
        btn.add(icon)
        btn.get_style_context().add_class("np-control")
        btn.set_size_request(28, 22)
        btn.set_valign(Gtk.Align.CENTER)
        btn.connect("clicked", lambda *_: self.player_command(command))
        return btn

    def update_now_playing(self, now_playing):
        if now_playing is None:
            self._current_player = ""
            if self._nowplaying_visible:
                self._nowplaying_visible = False
                self.now_playing.hide()
            return

        self._current_player = now_playing.player
        self.np_title.set_text(now_playing.title or "Unknown title")
        meta = [part for part in (now_playing.artist, now_playing.album) if part]
        self.np_meta.set_text("  ·  ".join(meta))
        self.np_meta.set_visible(bool(meta))

        icon = "⏸" if now_playing.status == "Playing" else "▶"
        if icon != self._np_icon_name:
            self._np_icon_name = icon
            child = self.np_playpause.get_child()
            if child is not None:
                child.set_text(icon)

        if not self._nowplaying_visible:
            self._nowplaying_visible = True
            self.now_playing.show()

    def player_command(self, command):
        if self._flash_mode and self._visible:
            # Don't let the popup time out mid-interaction.
            bump_flash_deadline()
        player = self._current_player
        threading.Thread(
            target=self._player_command_worker,
            args=(player, command),
            daemon=True,
        ).start()

    def _player_command_worker(self, player, command):
        player_control(player, command)
        GLib.idle_add(self.refresh_sinks)


def main():
    args = parse_args()
    win = VolumePopup(args)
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
