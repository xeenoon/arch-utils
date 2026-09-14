#!/usr/bin/env python3
"""Persistent region screenshot and recording controls.

Bound to $mod+Shift+s: `slurp` grabs a region, then an outlined layer-shell
surface keeps that selection visible. Its toolbar can save a still image or
start/stop an open-ended `wf-recorder` capture of exactly that region.

The frame stays out of your way while it is up: only the toolbar band and a
thin resize border accept input, so clicks and keystrokes inside the selection
land on whatever you are actually recording. Drag the toolbar band to move the
selection, drag its border to resize.
"""
import argparse
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GtkLayerShell", "0.1")

from gi.repository import Gdk, GLib, Gtk, GtkLayerShell  # noqa: E402

RECORD_FRAMERATE = 30
TOOLBAR_BAND_HEIGHT = 54
EDGE_HIT_PX = 12
MIN_SELECTION_WIDTH = 120
MIN_SELECTION_HEIGHT = 80
RECORDINGS_DIR = Path.home() / "recordings"
SCREENSHOTS_DIR = Path.home() / "screenshots"
LOG_PATH = RECORDINGS_DIR / ".wf-recorder.log"
RUNTIME_DIR = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
INSTANCE_LOCK_PATH = RUNTIME_DIR / "screen-recorder.lock"


def select_region():
    """Run slurp to let the user drag a region. None if slurp is missing or cancelled."""
    if not shutil.which("slurp"):
        return None
    result = subprocess.run(["slurp"], capture_output=True, text=True, check=False)
    geometry = result.stdout.strip()
    if result.returncode != 0 or not geometry:
        return None
    return geometry


def parse_geometry(geometry):
    try:
        pos, size = geometry.split(" ", 1)
        x, y = (int(v) for v in pos.split(","))
        w, h = (int(v) for v in size.split("x"))
        return x, y, w, h
    except ValueError:
        return 0, 0, 0, 0


def focused_output_rect():
    result = subprocess.run(
        ["swaymsg", "-t", "get_outputs", "-r"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    try:
        outputs = json.loads(result.stdout)
    except ValueError:
        return None
    for output in outputs:
        if output.get("focused"):
            rect = output.get("rect") or {}
            return (
                rect.get("x", 0),
                rect.get("y", 0),
                rect.get("width", 0),
                rect.get("height", 0),
            )
    return None


def notify(summary, body="", urgency="normal"):
    if shutil.which("notify-send"):
        subprocess.run(["notify-send", "-u", urgency, "-a", "Screen Recorder", summary, body],
                        check=False)


class RecordPopup(Gtk.Window):
    def __init__(self, geometry):
        super().__init__(title="Record")
        self.geometry = geometry
        self.proc = None
        self.output_path = None
        self.log_file = None
        self.drag_state = None
        self.output_rect = focused_output_rect()

        self.set_decorated(False)
        self.set_resizable(False)
        self.set_app_paintable(True)
        self.connect("destroy", self.on_destroy)
        self.connect("key-press-event", self.on_key_press)
        self.connect_after("size-allocate", self._on_size_allocate)

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)

        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_namespace(self, "screen-recorder")
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.ON_DEMAND)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.TOP, True)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.LEFT, True)
        self._position_over_selection()

        self.add(self._build())
        self._install_css()

    def _position_over_selection(self):
        x, y, w, h = parse_geometry(self.geometry)
        output = self.output_rect
        if output is None:
            local_x, local_y = x, y
            output_height = y + h + TOOLBAR_BAND_HEIGHT
        else:
            output_x, output_y, _, output_height = output
            local_x, local_y = x - output_x, y - output_y
        room_above = local_y >= TOOLBAR_BAND_HEIGHT
        room_below = output_height - (local_y + h) >= TOOLBAR_BAND_HEIGHT
        self.toolbar_above = room_above or not room_below
        window_y = max(local_y - TOOLBAR_BAND_HEIGHT, 0) if self.toolbar_above else local_y
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.LEFT, max(local_x, 0))
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, max(window_y, 0))
        self.set_size_request(max(w, 1), max(h + TOOLBAR_BAND_HEIGHT, 1))

    def _apply_geometry(self, x, y, w, h):
        output = self.output_rect
        if output is None:
            output_x, output_y = 0, 0
        else:
            output_x, output_y, _, _ = output
        local_x, local_y = x - output_x, y - output_y
        window_y = local_y - TOOLBAR_BAND_HEIGHT if self.toolbar_above else local_y
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.LEFT, max(local_x, 0))
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, max(window_y, 0))
        self.set_size_request(max(w, 1), max(h + TOOLBAR_BAND_HEIGHT, 1))
        self.selection_widget.set_size_request(max(w, 1), max(h, 1))
        self.geometry = f"{x},{y} {w}x{h}"

    def _on_size_allocate(self, _widget, allocation):
        self._update_input_region(allocation.width, allocation.height)

    def _update_input_region(self, width, height):
        """Accept input only on the toolbar band and the selection border.

        The surface covers the whole recorded region, so without this the
        overlay swallows every click meant for the window underneath.
        """
        gdk_window = self.get_window()
        if gdk_window is None:
            return
        selection_height = max(height - TOOLBAR_BAND_HEIGHT, 0)
        band_y = 0 if self.toolbar_above else selection_height
        selection_y = TOOLBAR_BAND_HEIGHT if self.toolbar_above else 0
        edge = min(EDGE_HIT_PX, max(width // 2, 1), max(selection_height // 2, 1))

        region = cairo.Region(cairo.RectangleInt(0, band_y, width, TOOLBAR_BAND_HEIGHT))
        for rect in (
            (0, selection_y, width, edge),
            (0, selection_y + selection_height - edge, width, edge),
            (0, selection_y, edge, selection_height),
            (width - edge, selection_y, edge, selection_height),
        ):
            region.union(cairo.RectangleInt(*rect))
        gdk_window.input_shape_combine_region(region, 0, 0)

    def _selection_bounds(self):
        output = self.output_rect
        if output is None:
            x, y, w, h = parse_geometry(self.geometry)
            return 0, 0, max(x + w, w), max(y + h, h)
        output_x, output_y, output_w, output_h = output
        top = output_y + (TOOLBAR_BAND_HEIGHT if self.toolbar_above else 0)
        bottom = output_y + output_h - (0 if self.toolbar_above else TOOLBAR_BAND_HEIGHT)
        return output_x, top, output_x + output_w, bottom

    def _hit_mode(self, x, y):
        _, _, width, height = parse_geometry(self.geometry)
        west = x <= EDGE_HIT_PX
        east = x >= width - EDGE_HIT_PX
        north = y <= EDGE_HIT_PX
        south = y >= height - EDGE_HIT_PX
        if north and west:
            return "nw"
        if north and east:
            return "ne"
        if south and west:
            return "sw"
        if south and east:
            return "se"
        if west:
            return "w"
        if east:
            return "e"
        if north:
            return "n"
        if south:
            return "s"
        return "move"

    def _set_drag_cursor(self, mode):
        cursor_names = {
            "move": "move",
            "n": "ns-resize",
            "s": "ns-resize",
            "e": "ew-resize",
            "w": "ew-resize",
            "nw": "nwse-resize",
            "se": "nwse-resize",
            "ne": "nesw-resize",
            "sw": "nesw-resize",
        }
        window = self.selection_widget.get_window()
        if window is None:
            return
        cursor = Gdk.Cursor.new_from_name(
            self.get_display(), cursor_names.get(mode, "default")
        )
        window.set_cursor(cursor)

    def on_selection_press(self, _widget, event):
        if event.button != 1:
            return False
        mode = self._hit_mode(event.x, event.y)
        self.drag_state = {
            "mode": mode,
            "pointer_x": event.x_root,
            "pointer_y": event.y_root,
            "geometry": parse_geometry(self.geometry),
        }
        self._set_drag_cursor(mode)
        return True

    def on_selection_motion(self, _widget, event):
        if self.drag_state is None:
            self._set_drag_cursor(self._hit_mode(event.x, event.y))
            return False
        return self._update_drag(event)

    def _update_drag(self, event):
        mode = self.drag_state["mode"]
        start_x, start_y, start_w, start_h = self.drag_state["geometry"]
        dx = int(round(event.x_root - self.drag_state["pointer_x"]))
        dy = int(round(event.y_root - self.drag_state["pointer_y"]))
        left_bound, top_bound, right_bound, bottom_bound = self._selection_bounds()

        if mode == "move":
            x = min(max(start_x + dx, left_bound), right_bound - start_w)
            y = min(max(start_y + dy, top_bound), bottom_bound - start_h)
            self._apply_geometry(x, y, start_w, start_h)
            return True

        x, y, width, height = start_x, start_y, start_w, start_h
        if "w" in mode:
            new_x = min(max(start_x + dx, left_bound), start_x + start_w - MIN_SELECTION_WIDTH)
            width = start_x + start_w - new_x
            x = new_x
        if "e" in mode:
            width = min(max(start_w + dx, MIN_SELECTION_WIDTH), right_bound - start_x)
        if "n" in mode:
            new_y = min(max(start_y + dy, top_bound), start_y + start_h - MIN_SELECTION_HEIGHT)
            height = start_y + start_h - new_y
            y = new_y
        if "s" in mode:
            height = min(max(start_h + dy, MIN_SELECTION_HEIGHT), bottom_bound - start_y)
        self._apply_geometry(x, y, width, height)
        return True

    def on_selection_release(self, _widget, event):
        if event.button != 1 or self.drag_state is None:
            return False
        self.drag_state = None
        self._set_drag_cursor(self._hit_mode(event.x, event.y))
        return True

    def on_band_press(self, _widget, event):
        if event.button != 1:
            return False
        self.drag_state = {
            "mode": "move",
            "pointer_x": event.x_root,
            "pointer_y": event.y_root,
            "geometry": parse_geometry(self.geometry),
        }
        return True

    def on_band_motion(self, _widget, event):
        if self.drag_state is None:
            return False
        return self._update_drag(event)

    def on_band_release(self, _widget, event):
        if event.button != 1 or self.drag_state is None:
            return False
        self.drag_state = None
        return True

    def on_band_realize(self, widget):
        window = widget.get_window()
        if window is not None:
            window.set_cursor(Gdk.Cursor.new_from_name(self.get_display(), "move"))

    def on_selection_leave(self, *_args):
        if self.drag_state is None:
            window = self.selection_widget.get_window()
            if window is not None:
                window.set_cursor(None)
        return False

    def _build(self):
        _, _, w, h = parse_geometry(self.geometry)
        selection = Gtk.EventBox()
        selection.set_visible_window(True)
        selection.get_style_context().add_class("selection-frame")
        selection.set_size_request(max(w, 1), max(h, 1))
        selection.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
        )
        selection.connect("button-press-event", self.on_selection_press)
        selection.connect("button-release-event", self.on_selection_release)
        selection.connect("motion-notify-event", self.on_selection_motion)
        selection.connect("leave-notify-event", self.on_selection_leave)
        self.selection_widget = selection

        self.screenshot_button = Gtk.Button()
        self.screenshot_button.set_image(
            Gtk.Image.new_from_icon_name("camera-photo", Gtk.IconSize.BUTTON)
        )
        self.screenshot_button.get_style_context().add_class("camera-button")
        self.screenshot_button.set_tooltip_text("Save screenshot and copy to clipboard")
        self.screenshot_button.connect("clicked", self.on_screenshot_clicked)
        self.record_button = Gtk.Button(label="●")
        self.record_button.get_style_context().add_class("record-button")
        self.record_button.set_tooltip_text("Start recording")
        self.record_button.connect("clicked", self.on_record_clicked)

        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        toolbar.get_style_context().add_class("capture-toolbar")
        toolbar.set_halign(Gtk.Align.CENTER)
        toolbar.set_valign(Gtk.Align.CENTER)
        toolbar.pack_start(self.record_button, False, False, 0)
        toolbar.pack_start(self.screenshot_button, False, False, 0)

        toolbar_band = Gtk.EventBox()
        toolbar_band.set_visible_window(True)
        toolbar_band.get_style_context().add_class("toolbar-band")
        toolbar_band.set_size_request(-1, TOOLBAR_BAND_HEIGHT)
        toolbar_band.set_halign(Gtk.Align.FILL)
        toolbar_band.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
        )
        toolbar_band.connect("button-press-event", self.on_band_press)
        toolbar_band.connect("button-release-event", self.on_band_release)
        toolbar_band.connect("motion-notify-event", self.on_band_motion)
        toolbar_band.connect("realize", self.on_band_realize)
        toolbar_band.add(toolbar)
        toolbar_band.set_tooltip_text("Drag to move the selection")

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        if self.toolbar_above:
            content.pack_start(toolbar_band, False, False, 0)
            content.pack_start(selection, True, True, 0)
        else:
            content.pack_start(selection, True, True, 0)
            content.pack_start(toolbar_band, False, False, 0)
        return content

    def _install_css(self):
        css = b"""
        window, .toolbar-band, .selection-frame {
            background-color: rgba(0, 0, 0, 0);
            background-image: none;
        }
        .selection-frame {
            border: 2px solid #4f8fdc;
        }
        .capture-toolbar {
            background: #171717;
            border: 1px solid #343434;
            border-radius: 8px;
            padding: 6px;
        }
        .record-button {
            background-color: #343434;
            background-image: none;
            box-shadow: none;
            color: #ff453a;
            font-size: 18px;
            min-width: 24px;
            padding: 3px 8px;
        }
        .camera-button {
            background-color: #343434;
            background-image: none;
            box-shadow: none;
            color: #e6e6e6;
        }
        """
        provider = Gtk.CssProvider()
        provider.load_from_data(css)
        Gtk.StyleContext.add_provider_for_screen(
            self.get_screen(), provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def on_key_press(self, _widget, event):
        if event.keyval != Gdk.KEY_Escape:
            return False
        if self.proc is None:
            self.destroy()
        else:
            self.on_record_clicked()
        return True

    def on_destroy(self, *_args):
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.send_signal(signal.SIGINT)
            except ProcessLookupError:
                pass
        Gtk.main_quit()

    def on_record_clicked(self, *_args):
        if self.proc is not None:
            self.record_button.set_sensitive(False)
            self._stop_recording()
            return

        if not shutil.which("wf-recorder"):
            notify("Screen recorder", "wf-recorder is not installed", "critical")
            return

        RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        timestamp = time.strftime("%Y%m%d-%H%M%S")
        self.output_path = RECORDINGS_DIR / f"{timestamp}.mp4"

        self.screenshot_button.set_sensitive(False)
        self.record_button.set_label("■")
        self.record_button.set_tooltip_text("Stop recording")

        self.log_file = open(LOG_PATH, "a")
        self.proc = subprocess.Popen(
            ["wf-recorder", "-g", self.geometry, "-f", str(self.output_path),
             "-y", "-D", "-r", str(RECORD_FRAMERATE)],
            stdout=self.log_file, stderr=self.log_file,
        )

    def on_screenshot_clicked(self, *_args):
        if not shutil.which("grim"):
            notify("Screenshot", "grim is not installed", "critical")
            return
        if not shutil.which("wl-copy"):
            notify("Screenshot", "wl-copy is not installed", "critical")
            return

        SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        timestamp = time.strftime("%Y%m%d-%H%M%S")
        self.screenshot_path = SCREENSHOTS_DIR / f"{timestamp}.png"
        self.screenshot_button.set_sensitive(False)
        self.record_button.set_sensitive(False)
        self.hide()
        GLib.timeout_add(100, self._capture_screenshot)

    def _capture_screenshot(self):
        output_path = self.screenshot_path
        result = subprocess.run(
            ["grim", "-g", self.geometry, str(output_path)], check=False
        )
        if result.returncode != 0 or not output_path.exists():
            notify("Screenshot failed", "grim could not capture the selected region", "critical")
            self.show_all()
            self.screenshot_button.set_sensitive(True)
            self.record_button.set_sensitive(True)
            return False

        with output_path.open("rb") as image:
            copied = subprocess.run(
                ["wl-copy", "--type", "image/png"], stdin=image, check=False
            )
        if copied.returncode != 0:
            notify("Screenshot saved", f"Clipboard copy failed: {output_path}", "critical")
            self.destroy()
            return False
        notify("Screenshot saved and copied", str(output_path))
        self.destroy()
        return False

    def _stop_recording(self):
        proc = self.proc

        def finish():
            if proc.poll() is None:
                try:
                    proc.send_signal(signal.SIGINT)
                except ProcessLookupError:
                    pass
            proc.wait()
            GLib.idle_add(self._on_finished)

        threading.Thread(target=finish, daemon=True).start()

    def _on_finished(self):
        if self.log_file is not None:
            self.log_file.close()
            self.log_file = None
        if self.output_path.exists() and self.output_path.stat().st_size > 0:
            notify("Screen recording saved", str(self.output_path))
        else:
            notify("Screen recording failed", f"See {LOG_PATH}", "critical")
        self.proc = None
        GLib.timeout_add(250, self._close)
        return False

    def _close(self):
        self.destroy()
        return False


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--geometry",
                         help="Skip slurp and record this region, e.g. "
                              "'100,100 400x300' (for scripting/testing)")
    return parser.parse_args()


def main():
    instance_lock = INSTANCE_LOCK_PATH.open("w")
    try:
        fcntl.flock(instance_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return 0

    args = parse_args()
    geometry = args.geometry or select_region()
    if not geometry:
        return 0

    win = RecordPopup(geometry)
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
