#!/usr/bin/env python3
"""Region screen recorder.

Bound to $mod+Shift+s: `slurp` grabs a dragged region selection, then a small
layer-shell popup lets you pick a duration and hit Record. `wf-recorder`
captures exactly that region for that many seconds (stopped with SIGINT so
the mp4 gets a proper moov atom/trailer) and the result is saved straight to
~/recordings/<timestamp>_<seconds>s.mp4.
"""
import argparse
import json
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GtkLayerShell", "0.1")

from gi.repository import Gdk, GLib, Gtk, GtkLayerShell  # noqa: E402

DEFAULT_SECONDS = 10
MIN_SECONDS = 1
MAX_SECONDS = 300
RECORD_FRAMERATE = 30
RECORDINGS_DIR = Path.home() / "recordings"
LOG_PATH = RECORDINGS_DIR / ".wf-recorder.log"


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
    result = subprocess.run(["swaymsg", "-t", "get_outputs", "-r"],
                             capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return None
    try:
        outputs = json.loads(result.stdout)
    except ValueError:
        return None
    for output in outputs:
        if output.get("focused"):
            rect = output.get("rect") or {}
            return (rect.get("x", 0), rect.get("y", 0),
                     rect.get("width", 0), rect.get("height", 0))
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
        self.remaining = 0
        self.output_path = None

        self.set_decorated(False)
        self.set_resizable(False)
        self.set_app_paintable(True)
        self.connect("destroy", lambda *_: Gtk.main_quit())
        self.connect("key-press-event", self.on_key_press)

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)

        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_namespace(self, "screen-recorder")
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.EXCLUSIVE)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.TOP, True)
        self._position_below_selection()

        self.add(self._build())
        self._install_css()

    def _position_below_selection(self):
        _, y, _, h = parse_geometry(self.geometry)
        margin_top = y + h + 8
        rect = focused_output_rect()
        if rect:
            _, oy, _, oheight = rect
            margin_top = min(margin_top, oy + oheight - 150)
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, max(margin_top, 8))

    def _build(self):
        _, _, w, h = parse_geometry(self.geometry)

        size_label = Gtk.Label(label=f"{w} × {h} px selected")
        size_label.get_style_context().add_class("size-label")
        size_label.set_xalign(0)

        duration_label = Gtk.Label(label="Duration (s)")
        duration_label.set_xalign(0)
        adjustment = Gtk.Adjustment(value=DEFAULT_SECONDS, lower=MIN_SECONDS,
                                     upper=MAX_SECONDS, step_increment=1, page_increment=5)
        self.spin = Gtk.SpinButton()
        self.spin.set_adjustment(adjustment)
        self.spin.set_numeric(True)
        duration_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        duration_row.pack_start(duration_label, False, False, 0)
        duration_row.pack_end(self.spin, False, False, 0)

        self.status_label = Gtk.Label(label="")
        self.status_label.get_style_context().add_class("status-label")
        self.status_label.set_xalign(0)
        self.status_label.set_no_show_all(True)

        self.cancel_button = Gtk.Button(label="Cancel")
        self.cancel_button.connect("clicked", lambda *_: self.destroy())
        self.record_button = Gtk.Button(label="Record")
        self.record_button.get_style_context().add_class("record-button")
        self.record_button.connect("clicked", self.on_record_clicked)

        button_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        button_row.set_halign(Gtk.Align.END)
        button_row.pack_start(self.cancel_button, False, False, 0)
        button_row.pack_start(self.record_button, False, False, 0)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        content.get_style_context().add_class("window-shell")
        content.pack_start(size_label, False, False, 0)
        content.pack_start(duration_row, False, False, 0)
        content.pack_start(self.status_label, False, False, 0)
        content.pack_start(button_row, False, False, 0)
        return content

    def _install_css(self):
        css = b"""
        window { background: transparent; }
        .window-shell {
            background: #171717;
            border: 1px solid #343434;
            border-radius: 8px;
            padding: 12px;
            min-width: 220px;
        }
        .window-shell label { color: #e6e6e6; }
        .size-label { color: #9a9a9a; font-size: 0.9em; }
        .status-label { color: #7fc8ff; }
        .record-button {
            background: #c0392b;
            color: #ffffff;
        }
        """
        provider = Gtk.CssProvider()
        provider.load_from_data(css)
        Gtk.StyleContext.add_provider_for_screen(
            self.get_screen(), provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def on_key_press(self, _widget, event):
        if event.keyval == Gdk.KEY_Escape and self.proc is None:
            self.destroy()
        return False

    def on_record_clicked(self, *_args):
        if not shutil.which("wf-recorder"):
            notify("Screen recorder", "wf-recorder is not installed", "critical")
            self.destroy()
            return

        seconds = self.spin.get_value_as_int()
        RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        timestamp = time.strftime("%Y%m%d-%H%M%S")
        self.output_path = RECORDINGS_DIR / f"{timestamp}_{seconds}s.mp4"

        self.spin.set_sensitive(False)
        self.cancel_button.set_sensitive(False)
        self.record_button.set_sensitive(False)
        self.remaining = seconds
        self.status_label.set_text(f"Recording... {self.remaining}s left")
        self.status_label.show()

        self.log_file = open(LOG_PATH, "a")
        self.proc = subprocess.Popen(
            ["wf-recorder", "-g", self.geometry, "-f", str(self.output_path),
             "-y", "-D", "-r", str(RECORD_FRAMERATE)],
            stdout=self.log_file, stderr=self.log_file,
        )
        GLib.timeout_add_seconds(1, self._tick)

    def _tick(self):
        self.remaining -= 1
        if self.remaining <= 0:
            self.status_label.set_text("Saving...")
            self._stop_recording()
            return False
        self.status_label.set_text(f"Recording... {self.remaining}s left")
        return True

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
        self.log_file.close()
        if self.output_path.exists() and self.output_path.stat().st_size > 0:
            notify("Screen recording saved", str(self.output_path))
            self.status_label.set_text(f"Saved {self.output_path.name}")
        else:
            notify("Screen recording failed", f"See {LOG_PATH}", "critical")
            self.status_label.set_text("Recording failed")
        GLib.timeout_add_seconds(2, self._close)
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
    args = parse_args()
    geometry = args.geometry or select_region()
    if not geometry:
        return 0

    win = RecordPopup(geometry)
    win.show_all()
    win.status_label.hide()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
