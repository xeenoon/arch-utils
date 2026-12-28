#!/usr/bin/env python3
"""Desktop picker: one row per desktop, its tabs laid out across it.

The picker is a bar popup like every other one, not a strip of text in
the bar itself. Desktops stack vertically because that is what they are
-- rows of the sphere -- and because ten of them side by side in a 36px
bar is unreadable at a glance. Tab chips line up in columns across the
rows, so "the third tab" is the same place on every desktop and the
digit to press is the one under your eye.

It never takes the keyboard. The layer surface is created with
KeyboardMode.NONE, so sway keeps keyboard focus wherever it already was
and every ordinary binding ($mod+Return, $mod+c, ...) keeps working
while the picker is on screen. Selection arrives from sway's own
Ctrl+$mod+N bindings by way of popupd, or from a click on a row;
nothing here can trap a keystroke, which is the whole point after the
grab-everything sway mode this replaces.
"""
from __future__ import annotations

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
from gi.repository import Gdk, Gtk, GtkLayerShell  # noqa: E402

from control_center.settings import Interface
from desktops import BAND
from popup_theme import JOIN_MASK_HEIGHT, center_popup, draw_attached_shell, themed_css

# The shell's contour tucks in by draw_attached_shell's 24px inset below
# the shoulder, so content any closer to the edge than that hangs off it.
SIDE_INSET = 26
MIN_WIDTH = 300
ROW_HEIGHT = 40          # tallest cell (a 22px chip, 7px margins) plus border
ROW_SPACING = 4
TOP_PAD = 10 + JOIN_MASK_HEIGHT
BOTTOM_PAD = 10
EMPTY_SLOT = "·"

CSS = b"""
window { background: transparent; }
.desk-row { background: #1e1e2e; border: 1px solid #1e1e2e; border-radius: 9px; }
.desk-row.here { border-color: #45475a; }
.desk-row.selected { background: #313244; border-color: #cba6f7; }
.desk-row.dimmed { background: #181825; border-color: #181825; }
.desk-badge {
  background: #313244; color: #cdd6f4; border: none; box-shadow: none;
  border-radius: 7px; font-weight: 700; font-size: 12px;
  padding: 0; margin: 5px; min-width: 24px; min-height: 24px;
}
.desk-row.here .desk-badge { color: #cba6f7; }
.desk-row.selected .desk-badge { background: #cba6f7; color: #181825; }
.desk-row.dimmed .desk-badge { background: #1e1e2e; color: #585b70; }
.desk-badge:hover { background: #45475a; }
.desk-row.selected .desk-badge:hover { background: #b4befe; }
.chip {
  background: #313244; color: #a6adc8; border: 1px solid #313244;
  box-shadow: none; border-radius: 6px; padding: 0; margin: 7px 0;
  min-width: 24px; min-height: 22px; font-size: 11px;
}
.chip:hover { background: #45475a; color: #cdd6f4; }
.chip.focused { background: #45475a; color: #cdd6f4; border-color: #6c7086; }
.chip.empty { background: transparent; border-color: transparent; color: #45475a; }
.chip.empty:hover { background: #313244; color: #a6adc8; }
.desk-row.selected .chip { background: #45475a; color: #cdd6f4; }
.desk-row.selected .chip.focused { border-color: #cba6f7; color: #cba6f7; }
.desk-row.selected .chip.empty { background: transparent; color: #6c7086; }
.desk-row.dimmed .chip { background: #1e1e2e; color: #585b70; border-color: #1e1e2e; }
.desk-row.dimmed .chip.empty { background: transparent; color: #313244; }
"""


def row_count_height(rows: int) -> int:
    """Shell height for a row count, from the fixed cell metrics.

    update() measures the real widgets instead — this is the estimate the
    window opens at, before it has any rows to measure.
    """
    rows = max(1, rows)
    body = rows * ROW_HEIGHT + (rows - 1) * ROW_SPACING
    return TOP_PAD + body + BOTTOM_PAD


def column_count(groups) -> int:
    """How many tab columns to draw: as many as the busiest desktop has.

    Every row gets that many cells, so a tab number is one column
    wherever you look, and the gaps are the slots that do not exist yet.
    """
    highest = max((max(locals_here) for _desktop, locals_here in groups
                   if locals_here), default=1)
    return max(1, min(BAND, highest))


class DesktopPopup(Gtk.Window):
    def __init__(self, args, on_pick, on_manage=None):
        super().__init__(title="Desktops")
        self._on_pick = on_pick
        self._on_manage = on_manage
        self._state = ([], 0, 0, 0)
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_app_paintable(True)
        visual = self.get_screen().get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)
        GtkLayerShell.init_for_window(self)
        # Never steal the keyboard: sway's own bindings drive this popup.
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.NONE)
        center_popup(self)

        self.shell = Gtk.DrawingArea()
        self.shell.set_size_request(MIN_WIDTH, row_count_height(1))
        self.shell.connect("draw", lambda widget, cr: draw_attached_shell(
            cr, widget.get_allocated_width(), widget.get_allocated_height()))

        self.rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                            spacing=ROW_SPACING)
        self.body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.body.set_margin_top(TOP_PAD)
        self.body.set_margin_bottom(BOTTOM_PAD)
        self.body.set_margin_start(SIDE_INSET)
        self.body.set_margin_end(SIDE_INSET)
        self.body.pack_start(self.rows, False, False, 0)

        overlay = Gtk.Overlay()
        overlay.add(self.shell)
        overlay.add_overlay(self.body)
        self.add(overlay)

        provider = Gtk.CssProvider()
        provider.load_from_data(themed_css(CSS))
        self.css_provider = provider
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    # -- rendering ---------------------------------------------------------

    def update(self, groups, focused_desktop=0, focused_local=0, selected=0):
        """Redraw the list. `groups` is desktops.desktop_groups() output."""
        self.options = Interface.load()
        groups = list(groups)
        self._state = (groups, focused_desktop, focused_local, selected)
        for child in self.rows.get_children():
            child.destroy()
        columns = column_count(groups)
        for desktop, locals_here in groups:
            self.rows.pack_start(
                self._build_row(desktop, locals_here, columns,
                                focused_desktop, focused_local, selected),
                False, False, 0)
        self.rows.show_all()
        # The shell is drawn, not laid out, so it has no idea how big the
        # list it sits behind is. Measure the list itself rather than
        # predicting it from row counts and hoping the theme agrees. The
        # list is measured, not its padded parent: whether a widget's own
        # margins land inside its preferred size is exactly the kind of
        # detail that leaves a popup a row short of its content.
        _minimum, rows_size = self.rows.get_preferred_size()
        self.shell.set_size_request(max(MIN_WIDTH, rows_size.width + SIDE_INSET * 2),
                                    TOP_PAD + rows_size.height + BOTTOM_PAD)

    def reopen(self):
        self.update(*self._state)

    def _target(self, button, desktop, local=None, removable=True):
        name = f"Desktop {desktop}"
        if local is not None:
            name += f" · Workspace {local}"
        button.get_accessible().set_name(name)
        button.connect("clicked", lambda _: self._on_pick(desktop, local))
        if removable and self._on_manage:
            def press(_, event):
                if event.button != 3:
                    return False
                self._on_manage(desktop, local)
                return True

            button.connect("button-press-event", press)
            if self.options.hints:
                name += "\nRight-click to review removal"
        button.set_tooltip_text(name)

    def _build_row(self, desktop, locals_here, columns, focused_desktop,
                   focused_local, selected):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        style = row.get_style_context()
        style.add_class("desk-row")
        if desktop == selected:
            style.add_class("selected")
        elif selected:
            style.add_class("dimmed")
        elif desktop == focused_desktop:
            style.add_class("here")

        badge = Gtk.Button(label=str(desktop))
        badge.get_style_context().add_class("desk-badge")
        self._target(badge, desktop, removable=desktop != 1)
        row.pack_start(badge, False, False, 0)

        here = set(locals_here)
        for local in range(1, columns + 1):
            # A slot that does not exist yet is still a destination — the
            # same as $mod+N on the desktop you are standing on, where sway
            # makes the workspace when you arrive. Drawn as a dot so it
            # reads as room to grow rather than as somewhere you have been.
            chip = Gtk.Button(label=str(local) if local in here else EMPTY_SLOT)
            chip_style = chip.get_style_context()
            chip_style.add_class("chip")
            if local not in here:
                chip_style.add_class("empty")
            elif desktop == focused_desktop and local == focused_local:
                chip_style.add_class("focused")
            self._target(chip, desktop, local, removable=local in here)
            row.pack_start(chip, False, False, 0)
        return row
