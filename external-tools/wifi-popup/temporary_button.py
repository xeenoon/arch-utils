#!/usr/bin/env python3
"""Temporary plain-text control for testing popup launches without Waybar."""

import subprocess
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")

from gi.repository import Gtk


TOGGLE_SCRIPT = Path(__file__).resolve().with_name("toggle.sh")


class PopupTestButton(Gtk.Window):
    def __init__(self):
        super().__init__(title="Wi-Fi popup test")
        self.set_border_width(16)
        self.set_default_size(240, 80)
        self.set_resizable(False)
        self.connect("destroy", Gtk.main_quit)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        button = Gtk.Button(label="Open Wi-Fi popup")
        button.set_tooltip_text("Launch the popup without using the Waybar icon")
        button.connect("clicked", self.open_popup)
        box.pack_start(button, True, True, 0)

        self.status = Gtk.Label(label="Click to test the popup launcher")
        box.pack_start(self.status, False, False, 0)
        self.add(box)

    def open_popup(self, _button):
        result = subprocess.run(
            [str(TOGGLE_SCRIPT), "open"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            self.status.set_text("Popup launch requested")
            return

        error = result.stderr.strip() or f"launcher exited {result.returncode}"
        self.status.set_text(error)


def main():
    window = PopupTestButton()
    window.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
