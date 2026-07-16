#!/usr/bin/env python3
"""GTK fixture that emits labeled UI changes on a deterministic schedule."""

import argparse
import json
import os
import time

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk


STAGES = ((200, "stage-1"), (500, "stage-2"), (900, "stage-3"))


class TimingWindow(Gtk.Window):
    def __init__(self, trigger, events):
        super().__init__(title="UI Profiler Timing Fixture")
        self.trigger = trigger
        self.events = events
        self.started = False
        self.set_default_size(420, 180)
        self.set_border_width(24)
        self.label = Gtk.Label(label="waiting-for-trigger")
        self.label.get_accessible().set_name("TimingStatus")
        self.add(self.label)
        self.connect("destroy", Gtk.main_quit)
        GLib.timeout_add(2, self.poll_trigger)

    def poll_trigger(self):
        if not os.path.exists(self.trigger):
            return True
        if self.started:
            return False
        self.started = True
        origin = time.monotonic_ns()
        self.write_event("trigger", origin, 0)
        for delay_ms, text in STAGES:
            GLib.timeout_add(delay_ms, self.change_label, origin,
                             delay_ms, text)
        GLib.timeout_add(STAGES[-1][0] + 300, self.finish)
        return False

    def write_event(self, text, timestamp_ns, delay_ms):
        record = {
            "text": text,
            "monotonic_ns": timestamp_ns,
            "scheduled_delay_ms": delay_ms,
        }
        with open(self.events, "a") as f:
            f.write(json.dumps(record) + "\n")

    def change_label(self, origin, delay_ms, text):
        now = time.monotonic_ns()
        self.write_event(text, now, delay_ms)
        self.label.set_text(text)
        return False

    def finish(self):
        self.destroy()
        return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--trigger", required=True)
    parser.add_argument("--events", required=True)
    args = parser.parse_args()
    GLib.set_prgname("ui-timing-fixture")
    window = TimingWindow(args.trigger, args.events)
    window.show_all()
    Gtk.main()


if __name__ == "__main__":
    main()
