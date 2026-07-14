#!/usr/bin/env python3
import gi
gi.require_version('Gtk', '4.0')

from gi.repository import Gtk, GLib
import sys

def on_activate(app):
    """Create and show the main window."""
    window = Gtk.ApplicationWindow(application=app)
    window.set_title("Simple GTK Example")
    window.set_default_size(400, 300)

    # Create a box to hold widgets
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    box.set_margin_top(20)
    box.set_margin_bottom(20)
    box.set_margin_start(20)
    box.set_margin_end(20)

    # Add a label
    label = Gtk.Label(label="Hello from GTK on Wayland!")
    label.set_wrap(True)
    box.append(label)

    # Add a button
    button = Gtk.Button(label="Click Me")
    button.connect("clicked", lambda b: on_button_clicked(label))
    box.append(button)

    # Add a text view
    text_view = Gtk.TextView()
    text_view.set_wrap_mode(Gtk.WrapMode.WORD)
    text_buffer = text_view.get_buffer()
    text_buffer.set_text("This is a simple GTK 4 application running on Wayland.\nTry clicking the button above!")
    box.append(text_view)

    window.set_child(box)
    window.present()

def on_button_clicked(label):
    """Handle button click."""
    label.set_text("Button was clicked!")

def main():
    app = Gtk.Application(application_id="com.example.GtkApp")
    app.connect("activate", on_activate)
    return app.run(sys.argv)

if __name__ == "__main__":
    sys.exit(main())
