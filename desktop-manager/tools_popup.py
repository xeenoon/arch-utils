"""Second-row tool chooser; selection replaces the toolbar's tool slot."""
import os
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
from gi.repository import Gdk, GLib, Gtk, GtkLayerShell

from popup_theme import JOIN_MASK_HEIGHT, center_popup, draw_attached_shell, themed_css

TOOLS = (("keepass", "󰌆", "KeePass"),
         ("processes", "󰓅", "Processes"),
         ("usb", "󰕓", "USB devices"))


class ToolsPopup(Gtk.Window):
    def __init__(self, args, select_tool):
        super().__init__(title="Tools")
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_app_paintable(True)
        visual = self.get_screen().get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)
        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.ON_DEMAND)
        center_popup(self)
        self.connect("key-press-event", self.on_key)
        self.connect("destroy", self.on_destroy)
        self._watch = GLib.timeout_add(150, self.watch_active)

        shell = Gtk.DrawingArea()
        shell.set_size_request(358, 68)
        shell.connect("draw", lambda widget, cr: draw_attached_shell(
            cr, widget.get_allocated_width(), widget.get_allocated_height()))
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row.set_homogeneous(True)
        row.set_margin_top(8 + JOIN_MASK_HEIGHT)
        row.set_margin_bottom(8)
        row.set_margin_start(30)
        row.set_margin_end(30)
        for name, icon, title in TOOLS:
            button = Gtk.Button()
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            glyph = Gtk.Label(label=icon)
            glyph.get_style_context().add_class("tool-icon")
            box.pack_start(glyph, False, False, 0)
            box.pack_start(Gtk.Label(label=title), False, False, 0)
            button.add(box)
            button.connect("clicked", lambda _button, selected=name: select_tool(selected))
            row.pack_start(button, True, True, 0)
        overlay = Gtk.Overlay()
        overlay.add(shell)
        overlay.add_overlay(row)
        self.add(overlay)
        provider = Gtk.CssProvider()
        provider.load_from_data(themed_css(b"""
        window { background: transparent; }
        button { background: #1e1e2e; color: #cdd6f4; border: none;
                 border-radius: 8px; padding: 5px 8px; box-shadow: none; }
        button:hover { background: #45475a; }
        button label { font-size: 11px; }
        button .tool-icon { color: #cba6f7; font: 18px "Symbols Nerd Font"; }
        """))
        self.css_provider = provider
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def on_key(self, _window, event):
        if event.keyval == Gdk.KEY_Escape:
            self.close()
            return True
        return False

    def watch_active(self):
        path = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "waybar-popup-active"
        try:
            active = path.read_text().strip()
        except OSError:
            active = ""
        if active != "tools":
            self.close()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def on_destroy(self, *_args):
        if self._watch:
            GLib.source_remove(self._watch)
            self._watch = 0
