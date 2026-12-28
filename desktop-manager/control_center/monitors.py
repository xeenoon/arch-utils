"""Display overview, interactive layout editing and timed confirmation."""

import json
import math
import sys
from pathlib import Path

import cairo
from gi.repository import Gio, GLib

from . import display_layout as layout
from . import displays
from .ui import Gdk, Gtk, box, button, label, scroll


def draw_layout(canvas, cr, outputs, editor=None):
    active = [(index, item["rect"]) for index, item in enumerate(outputs, 1) if item["active"]]
    if not active:
        return
    left = min(rect["x"] for _, rect in active)
    top = min(rect["y"] for _, rect in active)
    width = max(rect["x"] + rect["width"] for _, rect in active) - left
    height = max(rect["y"] + rect["height"] for _, rect in active) - top
    w, h = canvas.get_allocated_width(), canvas.get_allocated_height()
    scale = min((w - 32) / width, (h - 36) / height)
    origin = ((w - scale * width) / 2 - left * scale, (h - scale * height) / 2 - top * scale)
    if editor:
        if editor.drag:
            scale, origin = editor.projection
        else:
            editor.projection = scale, origin
        editor.bounds = {}
        active.sort(key=lambda pair: pair[0] == editor.index + 1)
    cr.translate(*origin)
    for index, rect in active:
        x, y = scale * rect["x"], scale * rect["y"]
        rw, rh = scale * rect["width"], scale * rect["height"]
        selected = editor and index == editor.index + 1
        if editor:
            editor.bounds[index - 1] = (x + origin[0], y + origin[1], rw, rh)
        if min(rw, rh) <= 8:
            continue
        radius = min(9, (rw - 6) / 2, (rh - 6) / 2)
        inset = 3 + radius
        corners = (
            (x + rw - inset, y + inset),
            (x + rw - inset, y + rh - inset),
            (x + inset, y + rh - inset),
            (x + inset, y + inset),
        )
        cr.new_sub_path()
        for i, (cx, cy) in enumerate(corners):
            cr.arc(cx, cy, radius, (i - 1) * math.pi / 2, i * math.pi / 2)
        cr.close_path()
        gradient = cairo.LinearGradient(x, y, x + rw, y + rh)
        gradient.add_color_stop_rgb(0, *((0.30, 0.40, 0.47) if selected else (0.24, 0.25, 0.26)))
        gradient.add_color_stop_rgb(1, *((0.12, 0.19, 0.24) if selected else (0.10, 0.11, 0.12)))
        cr.set_source(gradient)
        cr.fill_preserve()
        cr.set_source_rgb(*((0.65, 0.86, 1) if selected else (0.48, 0.50, 0.51)))
        cr.set_line_width(2 if selected else 1)
        cr.stroke()
        cr.set_source_rgb(0.94, 0.96, 1.0)
        cr.set_font_size(min(32, rh / 2, rw / 2))
        text = str(index)
        extents = cr.text_extents(text)
        cr.move_to(x + (rw - extents.width) / 2, y + (rh + extents.height) / 2)
        cr.show_text(text)


class DisplayPreview:
    """Keep GTK responsive while a short-lived helper handles Sway and rollback."""

    def __init__(self, window, page, arguments, title):
        self.window = window
        self.return_to = "arrange" if arguments[0] == "--layout" else "displays"
        self.page = page
        self.timer = None
        self.remaining = displays.PREVIEW_SECONDS
        launcher = Gio.SubprocessLauncher.new(
            Gio.SubprocessFlags.STDIN_PIPE | Gio.SubprocessFlags.STDOUT_PIPE
        )
        launcher.set_cwd(str(Path(__file__).resolve().parents[1]))
        self.process = launcher.spawnv(
            [sys.executable, "-m", "control_center.displays", *arguments]
        )
        self.pipe = self.process.get_stdin_pipe()
        self.status = Gio.DataInputStream.new(self.process.get_stdout_pipe())
        window.display_preview = self
        page.connect("unmap", self.cancel)
        for child in page.get_children():
            child.hide()
        self.panel = box(True, 16, "scale-preview")
        self.panel.set_valign(Gtk.Align.CENTER)
        self.panel.set_vexpand(True)
        self.panel.add(label(title, "scale-title"))
        self.info = label("Applying preview…", "muted")
        self.panel.add(self.info)
        actions = box(spacing=10)
        self.revert = button("Revert", self.cancel)
        actions.add(self.revert)
        self.keep = button("Keep changes", self.confirm, style="primary")
        self.keep.set_sensitive(False)
        actions.add(self.keep)
        self.panel.add(actions)
        page.add(self.panel)
        self.panel.show_all()
        self.revert.grab_focus()
        self.status.read_line_async(GLib.PRIORITY_DEFAULT, None, self.progress)

    def progress(self, stream, result):
        line, _ = stream.read_line_finish_utf8(result)
        if line == "ready":
            if not self.pipe.is_closed():
                self.keep.set_sensitive(True)
                self.countdown()
                self.timer = GLib.timeout_add_seconds(1, self.countdown)
            stream.read_line_async(GLib.PRIORITY_DEFAULT, None, self.progress)
            return
        self.cancel()
        if self.window.display_preview is self:
            self.window.display_preview = None
        if self.page.get_mapped():
            self.window.show_page(self.return_to)
            if line == "kept":
                self.window.message("Display settings saved")
            elif line != "reverted":
                self.window.message(line or "Display preview stopped unexpectedly.", error=True)

    def countdown(self):
        self.info.set_text(f"Restoring your previous settings in {self.remaining} seconds.")
        self.remaining = max(0, self.remaining - 1)
        return True

    def confirm(self):
        try:
            self.pipe.write(b"k")
        finally:
            self.cancel()

    def cancel(self, *_):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None
        self.panel.set_sensitive(False)
        self.pipe.close()


def display_page(window):
    outputs = displays.connected()
    page = box(True, 14)
    page.connect("parent-set", lambda widget, old: widget.destroy() if old else None)
    rows = box(True, 12)
    page.add(scroll(rows))
    canvas = Gtk.DrawingArea(height_request=158)
    canvas.get_style_context().add_class("layout")
    canvas.connect("draw", draw_layout, outputs)
    rows.add(canvas)
    for index, item in enumerate(outputs, 1):
        card = box(True, 14, "display-card")
        header = box(spacing=12)
        header.add(label(str(index), "number"))
        details = box(True, 3)
        name = item["name"]
        model = "Built-in display" if name.startswith("eDP") else item.get("model") or "Display"
        if model == "Unknown":
            model = f"Display {index}"
        details.add(label(model, "scale-title", expand=True))
        mode = item["current_mode"]
        text = "Disabled"
        if item["active"] and mode:
            rate = f"{mode['refresh'] / 1000:.2f}".rstrip("0").rstrip(".")
            text = f"{mode['width']} × {mode['height']}"
            if mode["refresh"]:
                text += f"   ·   {rate} Hz"
        details.add(label(f"{name}   ·   {text}", "muted", expand=True))
        header.add(details)
        card.add(header)
        if item["active"]:
            scale = item["scale"] * 100
            header.add(label(f"Scale  {scale:.0f}%", "value"))
            options = box(spacing=6)
            options.set_homogeneous(True)
            for percent in displays.SCALES:
                choice = button(
                    f"{percent}%",
                    lambda n=name, p=percent: DisplayPreview(
                        window, page, [n, str(p)], f"Keep {p}% scale?"
                    ),
                    style="scale-choice",
                )
                choice.get_accessible().set_name(f"Preview {percent}% scale on display {index}")
                choice.get_child().set_halign(Gtk.Align.CENTER)
                if percent == scale:
                    choice.get_style_context().add_class("current-scale")
                    choice.get_accessible().set_name(f"Display {index}, current scale {percent}%")
                    choice.set_sensitive(False)
                options.add(choice)
            card.add(options)
        rows.add(card)
    actions = box(spacing=8)
    actions.add(button("Refresh", lambda: window.show_page("displays"), "view-refresh-symbolic"))
    actions.pack_end(
        button(
            "Arrange displays",
            lambda: window.show_page("arrange"),
            "video-display-symbolic",
            "primary",
        ),
        False,
        False,
        0,
    )
    page.add(actions)
    return page


def combo(title, choices, selected, callback):
    widget = Gtk.ComboBoxText()
    widget.get_accessible().set_name(title)
    for text in choices:
        widget.append_text(text)
    widget.set_active(selected)
    widget.connect("changed", lambda control: callback(control.get_active()))
    return widget


class Arrangement:
    """Edit an in-memory copy. Only Preview sends changes to the compositor."""

    def __init__(self, window):
        self.window = window
        self.outputs = displays.connected()
        if not self.outputs:
            raise RuntimeError("No connected displays.")
        self.before = layout.state(self.outputs)
        self.screens = layout.state(self.outputs)
        self.names = list(self.screens)
        self.index = next((i for i, o in enumerate(self.outputs) if o.get("focused")), 0)
        self.drag = None
        self.bounds = {}
        self.widget = box(True, 12)
        self.widget.connect("parent-set", lambda widget, old: widget.destroy() if old else None)
        content = box(True, 12)
        self.widget.add(scroll(content))
        self.canvas = Gtk.DrawingArea(height_request=158)
        self.canvas.get_style_context().add_class("layout")
        self.canvas.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.BUTTON1_MOTION_MASK
        )
        self.canvas.connect("draw", self.draw)
        self.canvas.connect("button-press-event", self.press)
        self.canvas.connect("motion-notify-event", self.motion)
        self.canvas.connect("button-release-event", self.release)
        content.add(self.canvas)
        self.panel = box(True, 14, "display-card")
        content.add(self.panel)
        actions = box(spacing=8)
        actions.add(
            button("Displays", lambda: window.show_page("displays"), "go-previous-symbolic")
        )
        self.preview = button("Preview changes", self.apply, style="primary")
        actions.pack_end(self.preview, False, False, 0)
        actions.pack_end(button("Reset", lambda: window.show_page("arrange")), False, False, 0)
        self.widget.add(actions)
        self.populate()

    @property
    def screen(self):
        return self.screens[self.names[self.index]]

    def draw(self, canvas, cr):
        outputs = [
            {"active": s["active"], "rect": layout.rectangle(s)} for s in self.screens.values()
        ]
        draw_layout(canvas, cr, outputs, self)

    def press(self, _, event):
        if event.button != 1:
            return
        for i, (x, y, w, h) in reversed(self.bounds.items()):
            if x <= event.x < x + w and y <= event.y < y + h:
                self.select(i)
                self.drag = event.x, event.y, self.screen["x"], self.screen["y"]
                return True

    def motion(self, _, event):
        if self.drag:
            x, y, left, top = self.drag
            scale, _ = self.projection
            self.screen.update(
                x=left + round((event.x - x) / scale), y=top + round((event.y - y) / scale)
            )
            self.canvas.queue_draw()

    def release(self, _, event):
        if self.drag and event.button == 1:
            x, y, left, top = self.drag
            self.drag = None
            if abs(event.x - x) + abs(event.y - y) > 3:
                self.realign()
            else:
                self.screen.update(x=left, y=top)
                self.populate()

    def realign(self):
        neighbours = [
            layout.rectangle(s)
            for s in self.screens.values()
            if s is not self.screen and s["active"]
        ]
        if neighbours:
            self.screen["x"], self.screen["y"] = layout.snap(
                layout.rectangle(self.screen), neighbours
            )
        self.populate()

    def select(self, index):
        self.index = index
        self.populate()

    def enable(self, control, _):
        self.screen["active"] = control.get_active()
        if self.screen["active"]:
            available = layout.modes(self.outputs[self.index])
            if not self.screen["mode"] and available:
                self.screen["mode"] = available[0]
            self.realign()
        else:
            self.populate()

    def set_mode(self, mode):
        resized = self.screen["mode"] is None or self.screen["mode"][:2] != mode[:2]
        self.screen["mode"] = mode
        if resized:
            self.realign()
        else:
            self.update()

    def orient(self, index):
        self.screen["transform"] = list(layout.TRANSFORMS)[index]
        self.realign()

    def number(self, key, low, high, step=1):
        control = Gtk.SpinButton.new_with_range(low, high, step)
        control.set_numeric(True)
        control.set_width_chars(6)
        control.set_value(self.screen[key] * (100 if key == "scale" else 1))

        def changed(widget):
            value = widget.get_value_as_int()
            self.screen[key] = value / 100 if key == "scale" else value
            self.update()

        control.connect("value-changed", changed)
        return control

    def populate(self):
        focus = self.window.get_focus()
        previous = (
            focus.get_accessible().get_name() if focus and focus.is_ancestor(self.panel) else None
        )
        self.controls = {}
        for child in self.panel.get_children():
            child.destroy()
        header = box(spacing=12)
        titles = []
        for i, name in enumerate(self.names, 1):
            suffix = "" if self.screens[name]["active"] else "  ·  Off"
            titles.append(f"{i}    {name}{suffix}")
        self.controls["Display"] = combo("Display", titles, self.index, self.select)
        header.add(self.controls["Display"])
        enabled = label("Enabled", "muted", expand=True)
        enabled.set_xalign(1)
        header.add(enabled)
        switch = Gtk.Switch(active=self.screen["active"], valign=Gtk.Align.CENTER)
        self.controls["Enable display"] = switch
        switch.get_accessible().set_name("Enable display")
        switch.set_sensitive(
            not self.screen["active"] or sum(s["active"] for s in self.screens.values()) > 1
        )
        switch.connect("notify::active", self.enable)
        header.add(switch)
        self.panel.add(header)
        if self.screen["active"]:
            self.fields()
        else:
            self.panel.add(label("Enable this display to configure it.", "muted"))
        self.panel.show_all()
        if previous:
            self.controls.get(previous, self.controls["Display"]).grab_focus()
        self.update()

    def fields(self):
        grid = Gtk.Grid(column_homogeneous=True, column_spacing=12, row_spacing=12)
        self.panel.add(grid)

        def field(index, title, control):
            self.controls[title] = control
            cell = box(True, 5)
            cell.add(label(title, "muted"))
            control.get_accessible().set_name(title)
            cell.add(control)
            grid.attach(cell, index % 3, index // 3, 1, 1)

        mode = self.screen["mode"]
        available = layout.modes(self.outputs[self.index])
        sizes = list(dict.fromkeys(tuple(m[:2]) for m in available))
        rates = [m for m in available if m[:2] == mode[:2]] if mode else []

        def resolution(index):
            self.set_mode(next(m for m in available if tuple(m[:2]) == sizes[index]))

        field(
            0,
            "Resolution",
            combo(
                "Resolution",
                [f"{w} × {h}" for w, h in sizes] or ["Automatic"],
                sizes.index(tuple(mode[:2])) if mode else 0,
                resolution,
            ),
        )
        field(
            1,
            "Refresh rate",
            combo(
                "Refresh rate",
                [f"{m[2] / 1000:g} Hz" if m[2] else "Automatic" for m in rates] or ["Automatic"],
                rates.index(mode) if mode else 0,
                lambda i: self.set_mode(rates[i]),
            ),
        )
        field(
            2,
            "Orientation",
            combo(
                "Orientation",
                layout.TRANSFORMS.values(),
                list(layout.TRANSFORMS).index(self.screen["transform"]),
                self.orient,
            ),
        )
        field(3, "Scale (%)", self.number("scale", 50, 400, 5))
        field(4, "X position", self.number("x", -layout.LIMIT, layout.LIMIT))
        field(5, "Y position", self.number("y", -layout.LIMIT, layout.LIMIT))

    def update(self):
        self.canvas.queue_draw()
        self.preview.set_sensitive(self.screens != self.before)

    def apply(self):
        layout.validate(self.outputs, self.screens)
        payload = json.dumps([self.before, self.screens])
        DisplayPreview(self.window, self.widget, ["--layout", payload], "Keep this display layout?")
