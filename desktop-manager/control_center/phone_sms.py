"""KDE Connect SMS data and clipboard operations. No GUI or persistent cache."""

import re
from dataclasses import dataclass

from gi.repository import Gio, GLib

from .phone import DAEMON, SERVICE, choose_device

DEVICE = SERVICE + ".device"
CONVERSATIONS = DEVICE + ".conversations"
# KDE Connect's models/conversationmessage.h serializes a struct inside a variant.
MESSAGE_TYPE = "(isa(s)xiixixa(xsss))"
TIMEOUT_MS = 1500
COPY_SECONDS = 60

_NUMBER = re.compile(r"(?<![\w+])(?:[0-9]{3}[ -][0-9]{3}|[0-9]{4,8})(?!\w)")
_LABEL = (
    r"(?:otp|2fa|mfa|(?:one[ -]time|two[ -](?:factor|step)|verification|security|"
    r"authentication|confirmation|login|log[ -]in|sign[ -]in|access|pass|2fa|mfa)"
    r"[ -]?(?:code|password|pin)|your (?:code|passcode))"
)
_BEFORE = re.compile(rf"\b{_LABEL}\b(?:\s+is)?\s*[:#-]?\s*$", re.IGNORECASE)
_AFTER = re.compile(
    rf"^\s+is\s+(?:your\s+)?(?:[\w.]+[ -]){{0,4}}{_LABEL}\b", re.IGNORECASE
)
_PURPOSE = re.compile(
    r"^\s+to\s+(?:log[ -]?in|sign[ -]?in|verify|authenticate)\b", re.IGNORECASE
)


def verification_code(text):
    """Only offer one unambiguous, explicitly labelled numeric code."""
    candidate = None
    for match in _NUMBER.finditer(text):
        before = text[max(0, match.start() - 100) : match.start()]
        after = text[match.end() : match.end() + 100]
        if re.search(r"\d[ -]$", before) or re.match(r"[ -]\d", after):
            continue
        purpose = _PURPOSE.match(after) and re.search(
            r"\b(?:use|type|enter)\s+$", before, re.IGNORECASE
        )
        if _BEFORE.search(before) or _AFTER.match(after) or purpose:
            if candidate or re.match(r"\s*(?:or|/)\s*\d", after, re.IGNORECASE):
                return None
            candidate = match.group().replace("-", "").replace(" ", "")
    return candidate


@dataclass(frozen=True, repr=False)
class Message:
    sender: str
    body: str
    timestamp_ms: int
    incoming: bool
    thread: int = 0
    uid: int = 0
    read: bool = False


def parse_message(entry):
    if entry.get_type_string() != MESSAGE_TYPE:
        return None
    # Skip attachment data. Only inbox and sent text belong in previews.
    event, body, addresses, date, kind, read, thread, uid = (
        entry.get_child_value(index).unpack() for index in range(8)
    )
    if not (event & 1 and kind in (1, 2) and body.strip() and date > 0):
        return None
    sender = "Group message" if len(addresses) > 1 else "SMS"
    if len(addresses) == 1:
        sender = addresses[0][0] or "SMS"
    return Message(sender, body.strip(), date, kind == 1, thread, uid, bool(read))


class RecentMessages:
    """One preview per conversation, scoped to the lifetime of an open panel."""

    def __init__(self, kind, on_change, on_error):
        self.kind = kind
        self.on_change = on_change
        self.on_error = on_error
        self.messages = {}
        self.subscriptions = []
        self.pending = None
        self.loading = None
        self.cancel = Gio.Cancellable()

    def start(self):
        Gio.bus_get(Gio.BusType.SESSION, self.cancel, self.connected)

    def connected(self, _, result):
        if self.cancel.is_cancelled():
            return
        try:
            self.bus = Gio.bus_get_finish(result)
        except GLib.Error:
            self.on_error("KDE Connect is unavailable.")
            return
        self.bus.call(
            SERVICE,
            DAEMON,
            SERVICE + ".daemon",
            "devices",
            GLib.Variant("(bb)", (True, True)),
            GLib.VariantType.new("(as)"),
            Gio.DBusCallFlags.NONE,
            TIMEOUT_MS,
            self.cancel,
            self.selected,
        )

    def selected(self, bus, result):
        if self.cancel.is_cancelled():
            return
        try:
            (online,) = bus.call_finish(result).unpack()
            device = choose_device(self.kind, online)
        except (RuntimeError, OSError, UnicodeError, GLib.Error):
            self.on_error(
                f"Check the paired {self.kind} and its connection in KDE Connect."
            )
            return
        self.path = f"{DAEMON}/devices/{device}"
        for signal in (
            "conversationCreated",
            "conversationUpdated",
            "conversationRemoved",
        ):
            self.subscriptions.append(
                self.bus.signal_subscribe(
                    SERVICE,
                    CONVERSATIONS,
                    signal,
                    self.path,
                    None,
                    Gio.DBusSignalFlags.NONE,
                    self.changed,
                )
            )
        # The desktop may already have cached messages. Request fresh thread
        # heads too, because unchanged entries may not emit another signal.
        self.bus.call(
            SERVICE,
            self.path,
            CONVERSATIONS,
            "activeConversations",
            None,
            GLib.VariantType.new("(av)"),
            Gio.DBusCallFlags.NO_AUTO_START,
            TIMEOUT_MS,
            self.cancel,
            self.loaded,
        )

    def loaded(self, bus, result):
        if self.cancel.is_cancelled():
            return
        try:
            entries = bus.call_finish(result).get_child_value(0)
        except GLib.Error:
            self.on_error(
                "SMS unavailable. Check the connection and KDE Connect SMS permissions."
            )
            return
        # A large thread list must not monopolize the clipboard window's GTK loop.
        indexes = iter(range(entries.n_children()))

        def batch():
            for _ in range(32):
                index = next(indexes, None)
                if index is None:
                    self.loading = None
                    self.schedule()
                    return GLib.SOURCE_REMOVE
                self.add(entries.get_child_value(index).get_variant())
            return GLib.SOURCE_CONTINUE

        self.loading = GLib.idle_add(batch)
        bus.call(
            SERVICE,
            self.path,
            CONVERSATIONS,
            "requestAllConversationThreads",
            None,
            None,
            Gio.DBusCallFlags.NO_AUTO_START,
            TIMEOUT_MS,
            self.cancel,
            self.requested,
        )

    def requested(self, bus, result):
        try:
            bus.call_finish(result)
        except GLib.Error:
            if not self.cancel.is_cancelled():
                self.stop()
                self.on_error(
                    "Could not refresh messages. Check the device connection."
                )

    def add(self, entry):
        message = parse_message(entry)
        if not message:
            return
        previous = self.messages.get(message.thread)
        if previous and (previous.timestamp_ms, previous.uid) >= (
            message.timestamp_ms,
            message.uid,
        ):
            return
        self.messages[message.thread] = message
        if len(self.messages) > 12:
            oldest = min(self.messages.values(), key=lambda item: item.timestamp_ms)
            del self.messages[oldest.thread]
            if oldest is message:
                return
        self.schedule()

    def changed(self, bus, owner, path, interface, signal, params):
        if self.cancel.is_cancelled() or path != self.path:
            return
        if signal == "conversationRemoved":
            self.messages.pop(params.unpack()[0], None)
            self.schedule()
        elif params.get_type_string() == "(v)":
            self.add(params.get_child_value(0).get_variant())

    def schedule(self):
        # Android can send one signal per thread in a burst.
        if not self.pending:
            self.pending = GLib.timeout_add(100, self.publish)

    def publish(self):
        self.pending = None
        self.on_change(
            sorted(
                self.messages.values(), key=lambda item: item.timestamp_ms, reverse=True
            )
        )

    def stop(self):
        self.cancel.cancel()
        if self.loading:
            GLib.source_remove(self.loading)
            self.loading = None
        if self.pending:
            GLib.source_remove(self.pending)
            self.pending = None
        for subscription in self.subscriptions:
            self.bus.signal_unsubscribe(subscription)
        self.subscriptions.clear()
        self.messages.clear()


def copy_code(code, callback):
    """Copy only after a click. Expire our own selection without clearing a later one."""
    try:
        # The deadline runs independently of the GTK process that requested it.
        child = Gio.Subprocess.new(
            [
                "timeout",
                "--foreground",
                "--signal=KILL",
                f"{COPY_SECONDS}s",
                "wl-copy",
                "--sensitive",
                "--foreground",
                "--type",
                "text/plain",
            ],
            Gio.SubprocessFlags.STDIN_PIPE
            | Gio.SubprocessFlags.STDOUT_SILENCE
            | Gio.SubprocessFlags.STDERR_SILENCE,
        )
    except GLib.Error:
        callback(False)
        return

    def copied():
        nonlocal ready
        ready = None
        callback(True)

    def finished(proc, result):
        try:
            proc.communicate_utf8_finish(result)
            success = proc.get_successful()
        except GLib.Error:
            success = False
        if ready:
            GLib.source_remove(ready)
            callback(success)

    # A successful foreground wl-copy stays alive serving the selection.
    ready = GLib.timeout_add(180, copied)
    child.communicate_utf8_async(code, None, finished)
