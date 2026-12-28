"""Desktop and input preferences."""

from .settings import Interface, Settings
from .ui import Gtk, box, button, label, scroll


class Preferences:
    def __init__(self, window, model=Settings):
        self.model = model
        self.window = window
        self.controls = {}
        self.widget = box(True, 14)
        rows = box(True, 8)
        self.widget.add(scroll(rows))
        if model is Interface:
            self.interface(rows)
        else:
            self.general(rows)
        actions = box(spacing=8)
        if model is Interface:
            actions.add(button("Minimal", lambda: self.load(Interface.minimal())))
        actions.add(button("Defaults", lambda: self.load(model())))
        actions.pack_end(button("Apply settings", self.apply, style="primary"), False, False, 0)
        actions.pack_end(button("Undo edits", lambda: self.load(model.load())), False, False, 0)
        self.widget.add(actions)
        self.load(model.load())

    def general(self, rows):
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

    def interface(self, rows):
        rows.add(label("OVERVIEW   ·   SUPER + TAB", "section"))
        self.switch(rows, "close_button", "Close button on window previews")
        self.switch(rows, "manage_button", "Workspace and desktop menu button")
        self.switch(rows, "hints", "Navigation hints")
        rows.add(label("TOP BAR", "section"))
        for pair in (
            (("gallery", "App gallery"), ("quick", "Quick apps")),
            (("phone", "Phone"), ("tablet", "Tablet")),
        ):
            line = box(spacing=8)
            line.set_homogeneous(True)
            for key, title in pair:
                self.switch(line, key, title)
            rows.add(line)
        self.switch(rows, "settings", "Settings gear")
        note = label(
            "Minimal turns off only these switches. Keyboard shortcuts, favourites "
            "and other settings stay the same. Apply to save.",
            "muted",
        )
        note.set_line_wrap(True)
        note.set_max_width_chars(60)
        rows.add(note)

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
        self.model(**values).save()
        self.window.message("Settings saved")
