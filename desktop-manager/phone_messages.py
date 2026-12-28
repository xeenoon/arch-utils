#!/usr/bin/env python3
"""Listen for new, incoming SMS text from the selected KDE Connect phone."""

import os
import socket
import time
from collections import deque
from pathlib import Path

from gi.repository import Gio, GLib

from control_center.phone import DAEMON, SERVICE, choose_device
from control_center.phone_sms import (
    CONVERSATIONS,
    DEVICE,
    TIMEOUT_MS,
    parse_message,
    verification_code,
)

NOTIFICATIONS = "org.freedesktop.Notifications"


class Incoming:
    def __init__(self):
        self.started = time.time_ns() // 1_000_000
        self.seen = deque(maxlen=128)

    def read(self, path, params):
        # The same signals are used to load history into the KDE Connect SMS app.
        if params.get_type_string() != "(v)":
            return None
        message = parse_message(params.get_child_value(0).get_variant())
        if not message or not message.incoming or message.read:
            return None
        now = time.time_ns() // 1_000_000
        if (
            message.timestamp_ms < self.started
            or not -5000 <= now - message.timestamp_ms <= 60_000
        ):
            return None
        key = (path, message.thread, message.uid, message.timestamp_ms)
        if key in self.seen:
            return None
        self.seen.append(key)
        return message.sender, message.body


class Listener:
    """Pin subscriptions to the current daemon owner and selected device path."""

    def __init__(self, bus, display):
        self.bus = bus
        self.display = display
        self.incoming = Incoming()
        self.owner = self.path = None
        self.daemon_signals = []
        self.phone_signals = []
        self.generation = 0
        Gio.bus_watch_name_on_connection(
            bus,
            SERVICE,
            Gio.BusNameWatcherFlags.AUTO_START,
            self.appeared,
            self.vanished,
        )

    def appeared(self, bus, name, owner):
        self.owner = owner
        self.daemon_signals = [
            self.subscribe(SERVICE + ".daemon", signal, DAEMON, self.refresh)
            for signal in ("deviceListChanged", "deviceVisibilityChanged")
        ]
        self.refresh()

    def vanished(self, *_):
        self.owner = self.path = None
        self.generation += 1
        for subscription in self.daemon_signals + self.phone_signals:
            self.bus.signal_unsubscribe(subscription)
        self.daemon_signals.clear()
        self.phone_signals.clear()

    def subscribe(self, interface, signal, path, callback):
        return self.bus.signal_subscribe(
            self.owner,
            interface,
            signal,
            path,
            None,
            Gio.DBusSignalFlags.NONE,
            callback,
        )

    def refresh(self, *_):
        if not self.owner:
            return
        self.generation += 1
        self.bus.call(
            self.owner,
            DAEMON,
            SERVICE + ".daemon",
            "devices",
            GLib.Variant("(bb)", (True, True)),
            GLib.VariantType.new("(as)"),
            Gio.DBusCallFlags.NO_AUTO_START,
            TIMEOUT_MS,
            None,
            self.devices,
            self.generation,
        )

    def devices(self, bus, result, generation):
        if generation != self.generation:
            return
        try:
            (online,) = bus.call_finish(result).unpack()
            device = choose_device("phone", online)
            path = f"{DAEMON}/devices/{device}"
        except (GLib.Error, RuntimeError, OSError, UnicodeError):
            path = None
        if self.path != path:
            for subscription in self.phone_signals:
                bus.signal_unsubscribe(subscription)
            self.phone_signals.clear()
            self.path = path
            if path:
                self.phone_signals = [
                    self.subscribe(DEVICE, "pluginsChanged", path, self.refresh),
                    self.subscribe(
                        CONVERSATIONS, "conversationCreated", path, self.message
                    ),
                    self.subscribe(
                        CONVERSATIONS, "conversationUpdated", path, self.message
                    ),
                ]
        if path:
            # Android's SMSPlugin sends live updates only after the first request.
            # Invalid thread, through epoch zero, zero messages. Never request the
            # thread list, history, attachments, or actions from mirrored apps.
            bus.call(
                self.owner,
                path + "/sms",
                DEVICE + ".sms",
                "requestConversation",
                GLib.Variant("(xxx)", (-1, 0, 0)),
                None,
                Gio.DBusCallFlags.NO_AUTO_START,
                TIMEOUT_MS,
                None,
            )

    def message(self, bus, sender, path, interface, signal, params):
        if sender != self.owner or path != self.path:
            return
        message = self.incoming.read(path, params)
        if message:
            bus.call(
                NOTIFICATIONS,
                "/org/freedesktop/Notifications",
                "org.freedesktop.DBus.Properties",
                "Get",
                GLib.Variant("(ss)", ("org.dunstproject.cmd0", "paused")),
                GLib.VariantType.new("(v)"),
                Gio.DBusCallFlags.NO_AUTO_START,
                TIMEOUT_MS,
                None,
                self.checked_pause,
                (sender, path, message),
            )

    def checked_pause(self, bus, result, data):
        owner, path, message = data
        if owner != self.owner or path != self.path:
            return
        try:
            (paused,) = bus.call_finish(result).unpack()
        except GLib.Error:
            # A timeout or a missing notification service cannot confirm that
            # previews are welcome on this desktop.
            return
        if paused is False:
            self.display(*message, verification_code(message[1]))


def display(sender, body, code):
    # Keep GTK off the idle listener's startup path.
    from control_center.sms_popup import show_message

    show_message(sender, body, code)


def main():
    if not os.getenv("WAYLAND_DISPLAY") or not os.getenv("XDG_RUNTIME_DIR"):
        return 1
    path = Path(os.environ["XDG_RUNTIME_DIR"]) / os.environ["WAYLAND_DISPLAY"]
    # The session bus can survive logout. Bind the singleton and its lifetime to
    # this compositor, even before a first message causes GTK to open a display.
    with socket.socket(socket.AF_UNIX) as session:
        session.settimeout(1)
        try:
            session.connect(str(path))
            display_id = path.stat().st_ino
        except OSError:
            return 1
        app = Gio.Application(
            application_id=f"io.github.archutils.PhoneMessages.d{display_id}"
        )

        def startup(app):
            app.hold()
            listener = Listener(app.get_dbus_connection(), display)
            app.connect("activate", lambda app: listener.refresh())
            GLib.io_add_watch(
                session.fileno(),
                GLib.PRIORITY_DEFAULT,
                GLib.IO_HUP | GLib.IO_ERR | GLib.IO_NVAL,
                lambda *_: app.quit(),
            )

        app.connect("startup", startup)
        return app.run(None)


if __name__ == "__main__":
    raise SystemExit(main())
