#!/usr/bin/env python3
"""ui-demo-form — GTK3 demo app for exercising the `ui` automation tool.

Two tabs:
  Form: entries, radio buttons, checkbox, slider, submit -> Status label
  Drag: drag the blue square into the target outline -> "Dropped!"

Every interaction is also logged to stdout so a test run leaves a verifiable
trace. The window reports its state through accessible names/labels, so
`ui inspect` shows everything an agent needs.
"""

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib, Gdk

GLib.set_prgname("ui-demo-form")

SQUARE = 44          # draggable square edge length
SQUARE_START = (30, 30)
TARGET = (300, 190)  # target outline top-left
TARGET_SIZE = 90


def log(msg):
    print(msg, flush=True)


def a11y_name(widget, name):
    widget.get_accessible().set_name(name)
    return widget


class DragCanvas(Gtk.DrawingArea):
    def __init__(self, status):
        super().__init__()
        self.status = status
        self.set_size_request(460, 320)
        self.square = list(SQUARE_START)
        self.dragging = False
        self.grab_off = (0, 0)
        self.dropped = False
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK
                        | Gdk.EventMask.BUTTON_RELEASE_MASK
                        | Gdk.EventMask.POINTER_MOTION_MASK)
        self.connect("draw", self.on_draw)
        self.connect("button-press-event", self.on_press)
        self.connect("motion-notify-event", self.on_motion)
        self.connect("button-release-event", self.on_release)
        a11y_name(self, "Canvas")

    def on_draw(self, _w, cr):
        cr.set_source_rgb(0.97, 0.97, 0.97)
        cr.paint()
        # target outline
        cr.set_source_rgb(0.85, 0.3, 0.2)
        cr.set_line_width(3)
        cr.rectangle(TARGET[0], TARGET[1], TARGET_SIZE, TARGET_SIZE)
        cr.stroke()
        # square
        cr.set_source_rgb(0.2, 0.4, 0.8)
        cr.rectangle(self.square[0], self.square[1], SQUARE, SQUARE)
        cr.fill()

    def hit(self, x, y):
        sx, sy = self.square
        return sx <= x <= sx + SQUARE and sy <= y <= sy + SQUARE

    def on_press(self, _w, ev):
        if self.hit(ev.x, ev.y):
            self.dragging = True
            self.grab_off = (ev.x - self.square[0], ev.y - self.square[1])
            log("drag: grabbed square at (%d,%d)" % (ev.x, ev.y))
        return True

    def on_motion(self, _w, ev):
        if self.dragging:
            self.square = [ev.x - self.grab_off[0], ev.y - self.grab_off[1]]
            self.queue_draw()
        return True

    def on_release(self, _w, ev):
        if not self.dragging:
            return True
        self.dragging = False
        cx = self.square[0] + SQUARE / 2
        cy = self.square[1] + SQUARE / 2
        inside = (TARGET[0] <= cx - SQUARE / 2
                  and cx + SQUARE / 2 <= TARGET[0] + TARGET_SIZE
                  and TARGET[1] <= cy - SQUARE / 2
                  and cy + SQUARE / 2 <= TARGET[1] + TARGET_SIZE)
        if inside:
            self.dropped = True
            self.status.set_text("Dropped!")
            log("drag: square dropped inside target")
        else:
            self.status.set_text("Missed: square at (%d,%d)" %
                                 (self.square[0], self.square[1]))
            log("drag: released outside target at (%d,%d)" %
                (self.square[0], self.square[1]))
        self.queue_draw()
        return True


class Demo(Gtk.Window):
    def __init__(self):
        super().__init__(title="UI Demo Form")
        self.set_default_size(640, 480)
        nb = Gtk.Notebook()
        self.add(nb)
        nb.append_page(self.build_form(), Gtk.Label(label="Form"))
        nb.append_page(self.build_drag(), Gtk.Label(label="Drag"))
        nb.append_page(self.build_pixels(), Gtk.Label(label="Pixels"))
        nb.append_page(self.build_perf(), Gtk.Label(label="Performance"))
        self.connect("destroy", Gtk.main_quit)

    def build_form(self):
        grid = Gtk.Grid(column_spacing=8, row_spacing=8, margin=12)

        grid.attach(Gtk.Label(label="Name", xalign=1), 0, 0, 1, 1)
        self.name = a11y_name(Gtk.Entry(), "Name")
        grid.attach(self.name, 1, 0, 2, 1)

        grid.attach(Gtk.Label(label="Quest", xalign=1), 0, 1, 1, 1)
        self.quest = a11y_name(Gtk.Entry(), "Quest")
        grid.attach(self.quest, 1, 1, 2, 1)

        grid.attach(Gtk.Label(label="Color", xalign=1), 0, 2, 1, 1)
        rbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.radios = []
        prev = None
        for color in ("Red", "Green", "Blue"):
            rb = Gtk.RadioButton.new_with_label_from_widget(prev, color)
            rb.connect("toggled", self.on_radio, color)
            rbox.pack_start(rb, False, False, 0)
            self.radios.append(rb)
            prev = rb
        grid.attach(rbox, 1, 2, 2, 1)

        self.subscribe = Gtk.CheckButton(label="Subscribe")
        self.subscribe.connect(
            "toggled",
            lambda w: log("checkbox: subscribe=%s" % w.get_active()))
        grid.attach(self.subscribe, 1, 3, 2, 1)

        grid.attach(Gtk.Label(label="Volume", xalign=1), 0, 4, 1, 1)
        self.volume = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.volume.set_hexpand(True)
        a11y_name(self.volume, "Volume")
        self.volume.connect(
            "value-changed",
            lambda w: log("slider: volume=%d" % w.get_value()))
        grid.attach(self.volume, 1, 4, 2, 1)

        reset = Gtk.Button(label="Reset")
        reset.connect("clicked", self.on_reset)
        submit = Gtk.Button(label="Submit")
        submit.connect("clicked", self.on_submit)
        grid.attach(reset, 1, 5, 1, 1)
        grid.attach(submit, 2, 5, 1, 1)

        self.status = Gtk.Label(label="Ready")
        self.status.set_xalign(0)
        a11y_name(self.status, "Status")
        grid.attach(self.status, 0, 6, 3, 1)
        return grid

    def on_radio(self, rb, color):
        if rb.get_active():
            log("radio: color=%s" % color)

    def color(self):
        for rb in self.radios:
            if rb.get_active():
                return rb.get_label()
        return "?"

    def on_reset(self, _b):
        self.name.set_text("")
        self.quest.set_text("")
        self.radios[0].set_active(True)
        self.subscribe.set_active(False)
        self.volume.set_value(0)
        self.status.set_text("Ready")
        log("form: reset")

    def on_submit(self, _b):
        if not self.name.get_text():
            self.status.set_text("Error: Name is required")
            log("form: submit rejected (empty name)")
            return
        summary = "Saved: name=%s quest=%s color=%s volume=%d subscribed=%s" % (
            self.name.get_text(), self.quest.get_text(), self.color(),
            self.volume.get_value(), self.subscribe.get_active())
        self.status.set_text(summary)
        log("form: " + summary)

    def build_drag(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                      margin=12)
        self.drag_status = Gtk.Label(label="Drag the blue square into the "
                                           "red target outline")
        self.drag_status.set_xalign(0)
        a11y_name(self.drag_status, "DragStatus")
        canvas = DragCanvas(self.drag_status)
        hint = Gtk.Label(
            label="square: %dx%d at canvas (%d,%d) — target: %dx%d at "
                  "canvas (%d,%d)" % (SQUARE, SQUARE, *SQUARE_START,
                                      TARGET_SIZE, TARGET_SIZE, *TARGET))
        hint.set_xalign(0)
        a11y_name(hint, "DragHint")
        box.pack_start(self.drag_status, False, False, 0)
        box.pack_start(canvas, False, False, 0)
        box.pack_start(hint, False, False, 0)
        return box

    def build_pixels(self):
        fixed = Gtk.Fixed()
        fixed.set_size_request(320, 150)

        left = Gtk.EventBox()
        left.set_size_request(100, 80)
        left.add(Gtk.Label(label="100 x 80"))
        a11y_name(left, "LeftPanel")

        right = Gtk.EventBox()
        right.set_size_request(120, 80)
        right.add(Gtk.Label(label="120 x 80"))
        a11y_name(right, "RightPanel")

        # Left ends at x=120 and right starts at x=125: exactly five pixels.
        fixed.put(left, 20, 30)
        fixed.put(right, 125, 30)
        return fixed

    def build_perf(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16,
                      margin=24)
        self.perf_status = Gtk.Label(label="Idle", xalign=0)
        a11y_name(self.perf_status, "PerfStatus")
        button = Gtk.Button(label="Run staged update")
        button.connect("clicked", self.on_staged_update)
        self.perf_button = button
        box.pack_start(button, False, False, 0)
        box.pack_start(self.perf_status, False, False, 0)
        return box

    def on_staged_update(self, _button):
        self.perf_button.set_sensitive(False)
        self.perf_status.set_text("Working")
        log("performance: immediate update")
        GLib.timeout_add(500, self.finish_staged_update)

    def finish_staged_update(self):
        self.perf_status.set_text("Complete")
        self.perf_button.set_sensitive(True)
        log("performance: delayed update at 500ms")
        return False


if __name__ == "__main__":
    win = Demo()
    win.show_all()
    log("ui-demo-form: ready")
    Gtk.main()
