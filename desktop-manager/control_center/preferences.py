"""Desktop and input preferences."""

from .settings import Settings
from .ui import Gtk, box, button, label, scroll


class Preferences:
    def __init__(self, window):
        self.window = window
        self.controls = {}
        self.widget = box(True, 14)
        rows = box(True, 8)
        self.widget.add(scroll(rows))
        rows.add(label("WAYBAR", "section"))
        self.switch(rows, "top", "Always show the top bar")
        self.switch(rows, "bottom", "Always show the bottom bar")
        rows.add(label("WINDOW SPACING", "section"))
        self.slider(rows, "inner", "Between windows", 0, 40, 1, " px")
        self.slider(rows, "outer", "At screen edges", 0, 40, 1, " px")
        rows.add(label("TOUCHPAD", "section"))
        self.switch(rows, "tap", "Tap to click")
        self.switch(rows, "natural", "Natural scrolling")
        self.slider(rows, "scroll", "Scroll speed", 10, 200, 5, "%")
        actions = box(spacing=8)
        actions.add(button("Defaults", lambda: self.load(Settings())))
        actions.pack_end(button("Apply settings", self.apply, style="primary"), False, False, 0)
        actions.pack_end(button("Undo edits", lambda: self.load(Settings.load())), False, False, 0)
        self.widget.add(actions)
        self.load(Settings.load())

    def row(self, rows, key, title, control):
        row = box(spacing=8, name="row")
        row.add(label(title, expand=True))
        control.get_accessible().set_name(title)
        control.set_valign(Gtk.Align.CENTER)
        row.add(control)
        rows.add(row)
        self.controls[key] = control
        return row

    def switch(self, rows, key, title):
        self.row(rows, key, title, Gtk.Switch())

    def slider(self, rows, key, title, low, high, step, unit):
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, low, high, step)
        scale.set_draw_value(False)
        scale.set_size_request(165, -1)
        value = label("", "value")
        value.set_width_chars(7)
        value.set_xalign(1)
        self.row(rows, key, title, scale).add(value)

        def update(*_):
            value.set_text(f"{round(scale.get_value())}{unit}")

        scale.connect("value-changed", update)
        update()

    def load(self, settings):
        for key, control in self.controls.items():
            value = getattr(settings, key)
            if isinstance(control, Gtk.Switch):
                control.set_active(value)
            else:
                control.set_value(value)

    def apply(self):
        values = {
            key: control.get_active()
            if isinstance(control, Gtk.Switch)
            else round(control.get_value())
            for key, control in self.controls.items()
        }
        Settings(**values).save()
        self.window.message("Settings saved")
