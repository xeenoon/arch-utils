"""Synthetic messages only. Never query a running KDE Connect session."""

import os
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gi.repository import Gio, GLib

from clipboard.clipboard_popup import ClipboardBackend, HistoryStore
from control_center.phone_sms import (
    CONVERSATIONS,
    DAEMON,
    DEVICE,
    MESSAGE_TYPE,
    SERVICE,
    RecentMessages,
    copy_code,
    parse_message,
    verification_code,
)
from phone_messages import Incoming, Listener


def entry(
    body="Your verification code is 001234.", *, age=0, kind=1, read=0, thread=5, uid=17
):
    date = time.time_ns() // 1_000_000 - age
    return GLib.Variant(
        MESSAGE_TYPE, (1, body, [("Example",)], date, kind, read, thread, uid, 1, [])
    )


def signal(*args, **kwargs):
    return GLib.Variant("(v)", (entry(*args, **kwargs),))


class PhoneMessageTests(unittest.TestCase):
    def test_verification_code_context_and_leading_zeroes(self):
        for text, expected in (
            ("Your OTP is 001234", "001234"),
            ("G-123456 is your Google verification code.", "123456"),
            ("111-222 is your login code", "111222"),
            ("Use 111 222 to sign in.", "111222"),
            ("Your one-time password: 5012", "5012"),
            ("Your code is 12345678. It expires in 10 minutes.", "12345678"),
            ("Never share your security code: 0042.", "0042"),
            ("123456 is your Microsoft account verification code.", "123456"),
            ("Your 2FA code is 987654.", "987654"),
        ):
            with self.subTest(text=text):
                self.assertEqual(verification_code(text), expected)

    def test_ignore_numbers_orders_phones_dates_and_ambiguous_codes(self):
        for text in (
            "Pickup is at 1234 Main St",
            "123456",
            "Your order number is 123456",
            "Your postal code is 1234",
            "Code review at 1234",
            "Call +61 412 345 678",
            "OTP: 123456789",
            "OTP: 1234-5678-1234",
            "Login code A123456B",
            "OTP 1234, security code 5678",
            "Code for 2026-01-12",
            "Call 123456 for your OTP.",
            "Call 123456 to verify your account",
            "OTP: 123456 or 234567",
        ):
            with self.subTest(text=text):
                self.assertIsNone(verification_code(text))

    def test_only_fresh_unread_incoming_text_once(self):
        incoming = Incoming()
        message = signal()
        self.assertEqual(
            incoming.read("phone", message),
            ("Example", "Your verification code is 001234."),
        )
        self.assertIsNone(incoming.read("phone", message))
        for ignored in (
            signal(kind=2),
            signal(read=1),
            signal(age=120_000),
            signal(age=-120_000),
            signal(" "),
            GLib.Variant("(s)", ("unexpected",)),
            GLib.Variant("(v)", (GLib.Variant("s", "unexpected"),)),
        ):
            self.assertIsNone(incoming.read("phone", ignored))
        incoming.started = time.time_ns() // 1_000_000
        self.assertIsNone(incoming.read("phone", signal(age=1000)))

    def test_recent_messages_bound_sort_and_cleanup(self):
        changed = Mock()
        recent = RecentMessages("tablet", changed, self.fail)
        for index in range(30):
            recent.add(entry(thread=index, age=index * 1000 + 1000))
        recent.add(entry("new", thread=5, kind=2))
        recent.add(entry("old", thread=5, age=9000))
        self.assertIsNone(parse_message(entry(kind=3)))
        self.assertEqual(len(recent.messages), 12)
        GLib.source_remove(recent.pending)
        recent.publish()
        (messages,) = changed.call_args.args
        self.assertEqual(messages[0].body, "new")
        self.assertFalse(messages[0].incoming)
        self.assertEqual(messages[-1].thread, 11)
        self.assertNotIn("new", repr(messages))
        recent.add(entry(thread=30))
        recent.stop()
        self.assertFalse(recent.messages)
        self.assertFalse(recent.pending)

    def test_stale_sender_and_paused_notifications_never_show(self):
        bus = Mock()
        display = Mock()
        with patch.object(Gio, "bus_watch_name_on_connection"):
            listener = Listener(bus, display)
        listener.owner, listener.path = ":1.99", "/example"
        listener.message(
            bus, ":1.88", "/example", CONVERSATIONS, "conversationCreated", signal()
        )
        listener.message(
            bus, ":1.99", "/elsewhere", CONVERSATIONS, "conversationCreated", signal()
        )
        bus.call.assert_not_called()
        bus.call_finish.return_value = GLib.Variant("(v)", (GLib.Variant("b", True),))
        listener.checked_pause(bus, Mock(), (":1.99", "/example", ("Example", "Text")))
        bus.call_finish.side_effect = GLib.Error.new_literal(
            Gio.io_error_quark(), "Delayed", Gio.IOErrorEnum.TIMED_OUT
        )
        listener.checked_pause(bus, Mock(), (":1.99", "/example", ("Example", "Text")))
        display.assert_not_called()

    def test_offline_previews_fail_without_querying_another_device(self):
        bus = Mock()
        bus.call_finish.return_value = GLib.Variant("(as)", (["unrelated_device"],))
        error = Mock()
        recent = RecentMessages("phone", self.fail, error)
        with patch(
            "control_center.phone_sms.choose_device",
            side_effect=RuntimeError("private"),
        ):
            recent.selected(bus, Mock())
        bus.call.assert_not_called()
        error.assert_called_once()
        self.assertNotIn("private", error.call_args.args[0])
        recent.stop()
        recent.selected(bus, Mock())
        error.assert_called_once()

    def test_copy_passes_digits_only_on_stdin_and_expires_own_selection(self):
        with (
            patch.object(Gio.Subprocess, "new") as spawn,
            patch.object(GLib, "timeout_add"),
        ):
            copy_code("046789", Mock())
            argv = spawn.call_args.args[0]
            self.assertNotIn("046789", argv)
            self.assertEqual(
                argv[:4], ["timeout", "--foreground", "--signal=KILL", "60s"]
            )
            self.assertIn("--sensitive", argv)
            self.assertIn("--foreground", argv[4:])
            child = spawn.return_value
            self.assertEqual(child.communicate_utf8_async.call_args.args[0], "046789")

    def test_copy_expires_even_if_gtk_parent_dies(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "ready"
            owner = Path(tmp) / "wl-copy"
            owner.write_text(
                f"#!{sys.executable}\n"
                "import os, sys, time\n"
                "from pathlib import Path\n"
                "assert sys.stdin.read().isdigit()\n"
                f"Path({str(marker)!r}).write_text(str(os.getpid()))\n"
                "time.sleep(8)\n"
            )
            owner.chmod(0o700)
            # The child receives no clipboard data through argv or environment.
            runner = (
                "import sys; from gi.repository import GLib; "
                "from control_center import phone_sms as sms; sms.COPY_SECONDS = 1; "
                "sms.copy_code(sys.stdin.read(), lambda ok: None); GLib.MainLoop().run()"
            )
            with subprocess.Popen(
                [sys.executable, "-c", runner],
                stdin=subprocess.PIPE,
                env=dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"]),
            ) as parent:
                try:
                    parent.stdin.write(b"001234")
                    parent.stdin.close()
                    deadline = time.monotonic() + 3
                    while not marker.exists() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertTrue(marker.exists())
                    pid = int(marker.read_text())
                    self.assertNotIn(
                        b"001234", Path(f"/proc/{pid}/cmdline").read_bytes()
                    )
                    fd = os.pidfd_open(pid)
                finally:
                    parent.kill()
                    parent.wait(timeout=2)
                try:
                    self.assertTrue(select.select([fd], [], [], 3)[0])
                finally:
                    os.close(fd)

    def test_win_v_uses_the_original_offer_even_after_a_sensitive_replacement(self):
        script = Path(__file__).resolve().parents[1] / "clipboard/clipboard_popup.py"
        backend = ClipboardBackend(script)
        with tempfile.TemporaryDirectory() as tmp:
            store = HistoryStore(Path(tmp))
            channel, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            read, write = os.pipe()
            with (
                writer,
                os.fdopen(read, "rb") as offer,
                os.fdopen(write, "wb") as source,
            ):
                socket.send_fds(writer, [b"t"], [offer.fileno()])
                source.write(b"original")
            # Process the earlier notification only after the selection changed.
            # No wl-paste query can race to read the sensitive replacement.
            with patch("clipboard.clipboard_popup.subprocess.run") as read:
                read.return_value.stdout = b"001234"
                backend._receive_offers(channel, store, Mock())
                read.assert_not_called()
            self.assertEqual([entry.text for entry in store.all()], ["original"])
            self.assertNotIn("001234", store.index_path.read_text())

    def test_win_v_ignores_binary_oversized_and_stalled_offers(self):
        backend = ClipboardBackend(Path("clipboard_popup.py"))
        store = Mock()
        for data in (b"\xff", b"\x00binary", b"   "):
            self.assertFalse(backend.capture_offer(store, b"t", data))
        store.add.assert_not_called()
        read, write = os.pipe()
        try:
            with patch("clipboard.clipboard_popup.OFFER_TIMEOUT", 0.01):
                self.assertIsNone(backend.read_offer(read, 100))
            os.write(write, b"abcdef")
            self.assertIsNone(backend.read_offer(read, 3))
        finally:
            os.close(read)
            os.close(write)

    @unittest.skipUnless(
        shutil.which("dbus-run-session"), "requires a private D-Bus session"
    )
    def test_private_bus(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as home:
            subprocess.run(
                [
                    "dbus-run-session",
                    "--",
                    sys.executable,
                    __file__,
                    "--private-fixture",
                ],
                env=dict(os.environ, PYTHONPATH=str(root), HOME=home),
                cwd=root,
                check=True,
                timeout=10,
            )


def private_fixture():
    """Exercise the actual sender, paths, signatures and asynchronous lifecycle."""
    from control_center.phone import ROOT

    ROOT.mkdir(parents=True)
    (ROOT / "phone-id").write_text("phone")
    (ROOT / "tablet-id").write_text("tablet")
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    result = bus.call_sync(
        "org.freedesktop.DBus",
        "/org/freedesktop/DBus",
        "org.freedesktop.DBus",
        "RequestName",
        GLib.Variant("(su)", (SERVICE, 4)),
        None,
        Gio.DBusCallFlags.NONE,
        1000,
        None,
    )
    assert result.unpack() == (1,)
    bus.call_sync(
        "org.freedesktop.DBus",
        "/org/freedesktop/DBus",
        "org.freedesktop.DBus",
        "RequestName",
        GLib.Variant("(su)", ("org.freedesktop.Notifications", 4)),
        None,
        Gio.DBusCallFlags.NONE,
        1000,
        None,
    )
    props = Gio.DBusNodeInfo.new_for_xml(
        '<node><interface name="org.dunstproject.cmd0">'
        '<property name="paused" type="b" access="read"/></interface></node>'
    )
    bus.register_object(
        "/org/freedesktop/Notifications",
        props.interfaces[0],
        None,
        lambda *_: GLib.Variant("b", False),
        None,
    )
    phone = DAEMON + "/devices/phone"
    tablet = DAEMON + "/devices/tablet"
    requests, displayed, errors, panels = [], [], [], []
    loop = GLib.MainLoop()

    def method(bus, sender, path, interface, name, args, invocation):
        requests.append((path, name, args.unpack()))
        if name == "devices":
            invocation.return_value(GLib.Variant("(as)", (["phone", "tablet"],)))
        elif name == "activeConversations":
            invocation.return_value(
                GLib.Variant("(av)", ([entry("Cached", age=90_000)],))
            )
        else:
            invocation.return_value(None)
            if name == "requestConversation":
                first = signal()
                for device, event, params in (
                    (
                        DAEMON + "/devices/other",
                        "conversationCreated",
                        signal("Wrong device", uid=21),
                    ),
                    (phone, "conversationCreated", first),
                    (phone, "conversationUpdated", first),
                    (phone, "conversationUpdated", signal("Next", uid=18)),
                    (phone, "conversationCreated", signal("Old", age=300_000, uid=19)),
                    (phone, "conversationCreated", signal("Sent", kind=2, uid=20)),
                ):
                    bus.emit_signal(None, device, CONVERSATIONS, event, params)
            elif name == "requestAllConversationThreads":
                bus.emit_signal(
                    None,
                    tablet,
                    CONVERSATIONS,
                    "conversationUpdated",
                    signal("New tablet", uid=24, thread=22),
                )

    def register(path, interface, body):
        xml = f'<node><interface name="{interface}">{body}</interface></node>'
        info = Gio.DBusNodeInfo.new_for_xml(xml)
        bus.register_object(path, info.interfaces[0], method, None, None)

    register(
        DAEMON,
        SERVICE + ".daemon",
        '<method name="devices"><arg type="b"/>'
        '<arg type="b"/><arg type="as" direction="out"/></method>',
    )
    register(
        phone + "/sms",
        DEVICE + ".sms",
        '<method name="requestConversation">'
        '<arg type="x"/><arg type="x"/><arg type="x"/></method>',
    )
    register(
        tablet,
        CONVERSATIONS,
        '<method name="activeConversations">'
        '<arg type="av" direction="out"/></method><method name="requestAllConversationThreads"/>',
    )
    listener = Listener(bus, lambda *args: displayed.append(args))
    recent = RecentMessages("tablet", panels.append, errors.append)
    recent.start()
    GLib.timeout_add(600, loop.quit)
    loop.run()
    recent.stop()
    assert not errors, errors
    assert listener.path == phone
    assert (phone + "/sms", "requestConversation", (-1, 0, 0)) in requests, requests
    assert (tablet, "requestAllConversationThreads", ()) in requests
    assert displayed == [
        ("Example", "Your verification code is 001234.", "001234"),
        ("Example", "Next", None),
    ], displayed
    assert panels and [m.body for m in panels[-1]] == ["New tablet", "Cached"]


if __name__ == "__main__":
    if sys.argv[1:] == ["--private-fixture"]:
        private_fixture()
    else:
        unittest.main()
