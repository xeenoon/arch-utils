"""Phone and tablet views on the existing Win+V surface and gallery link."""

from datetime import datetime
from pathlib import Path

from gi.repository import Gio, GLib

from .phone_sms import RecentMessages, copy_code, verification_code
from .ui import Gdk, Gtk, Pango, box, button, icon, label, scroll

CENTER = Path(__file__).resolve().parents[1] / "control-center"
_provider = None


def install_style():
    global _provider
    if _provider is None:
        _provider = Gtk.CssProvider()
        _provider.load_from_path(str(Path(__file__).with_name("device_panel.css")))
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), _provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )


def wrapped(text, style="device-muted", lines=4):
    widget = label(text, style)
    widget.set_line_wrap(True)
    widget.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
    widget.set_ellipsize(Pango.EllipsizeMode.END)
    widget.set_lines(lines)
    widget.set_max_width_chars(30)
    return widget


def message_row(message):
    row = box(True, 4, "device-row")
    title = box(spacing=8)
    sender = " ".join(message.sender.split())
    title.add(label(sender if message.incoming else f"You → {sender}", "device-sender", True))
    try:
        when = datetime.fromtimestamp(message.timestamp_ms / 1000)
        title.add(
            label(
                when.strftime("%H:%M" if when.date() == datetime.now().date() else "%d %b"),
                "device-time",
            )
        )
    except (OSError, OverflowError, ValueError):
        pass
    row.add(title)
    row.add(wrapped(" ".join(message.body.split()), "device-text", 3))
    code = verification_code(message.body) if message.incoming else None
    if code:
        action = Gtk.Button(label="Copy code", halign=Gtk.Align.START)
        action.get_style_context().add_class("device-copy")

        def copied(ok):
            if action.get_parent() is not None:
                action.set_label("Copied" if ok else "Try again")
                action.set_sensitive(not ok)

        def clicked(widget):
            widget.set_sensitive(False)
            copy_code(code, copied)

        action.connect("clicked", clicked)
        row.add(action)
    return row


class DevicePanel:
    """Add temporary device controls around the existing, already populated grid."""

    def __init__(self, window, kind, gallery):
        install_style()
        self.kind = kind
        self.window = window
        self.gallery = gallery
        self.header = box(spacing=12, name="device-header")
        self.header.add(icon(f"{kind}-symbolic", 25))
        title = box(True, 2)
        title.set_hexpand(True)
        title.add(label(kind.title(), "device-title"))
        self.status = label("", "device-muted", True)
        title.add(self.status)
        self.header.add(title)
        self.browse = button(
            "Browse files", self.open_files, "folder-open-symbolic", "device-action"
        )
        self.header.add(self.browse)
        self.header.add(
            button(
                "",
                window.hide_popup,
                "window-close-symbolic",
                "device-close",
                "Close  ·  Esc",
            )
        )

        self.photos = box(True, 4, "device-subhead")
        self.photos.add(label("Recent photos", "device-heading"))
        self.hint = wrapped("Drag a photo or click to paste.")
        self.photos.add(self.hint)
        self.inbox = box(True, 0, "device-inbox")
        self.inbox.set_hexpand(True)
        self.inbox.add(label("Messages", "device-heading"))
        self.rows = box(True)
        self.rows.set_valign(Gtk.Align.START)
        self.inbox.add(scroll(self.rows))

        window.frame.get_style_context().add_class("devices")
        for part in (window.tab_bar, window.search):
            part.set_no_show_all(True)
            part.hide()
        window.frame.pack_start(self.header, False, False, 0)
        window.frame.reorder_child(self.header, 0)
        window.column.pack_start(self.photos, False, False, 0)
        window.column.reorder_child(self.photos, 0)
        window.column.set_size_request(242, -1)
        window.body.set_child_packing(window.column, False, True, 0, Gtk.PackType.START)
        window.body.pack_start(self.inbox, True, True, 0)
        if gallery:
            window.stack.set_homogeneous(False)
            window.stack.set_visible_child(gallery.widget)
            gallery.scroller.set_size_request(-1, -1)
            gallery.set_search("")
            gallery.refresh()
            self.update_gallery()
        else:
            window.stack.set_no_show_all(True)
            window.stack.hide()
            self.status.set_text("Photo link not configured")
            self.hint.set_lines(8)
            self.hint.set_text(
                f"Add an ADB gallery named “{kind.title()}” to ~/.config/clipboard-popup/links.json, "
                "then restart the clipboard daemon. For folders, choose Browse files."
            )
        self.set_notice("Checking KDE Connect…")
        self.messages = RecentMessages(kind, self.show_messages, self.set_notice)
        self.messages.start()

    def update_gallery(self):
        state = self.gallery.link.status
        if state.startswith("connected via "):
            self.status.set_text(
                "Photos connected via " + ("Wi-Fi" if state.endswith("Wi-Fi") else "ADB")
            )
            self.hint.set_text("Drag a photo or click to paste.")
        else:
            self.status.set_text(
                "Photos offline" if not self.gallery.buttons else "Photos offline · Saved previews"
            )
            self.hint.set_text(
                "Install android-tools to sync photos."
                if state == "adb not installed"
                else "Connect by USB or enable wireless debugging on a trusted network."
            )

    def clear_rows(self):
        for row in self.rows.get_children():
            row.destroy()

    def set_notice(self, text):
        self.clear_rows()
        self.rows.add(wrapped(text, "device-notice", 6))
        self.rows.show_all()

    def show_messages(self, messages):
        if not messages:
            self.set_notice("No recent messages. Check SMS permissions in KDE Connect.")
            return
        self.clear_rows()
        for message in messages:
            self.rows.add(message_row(message))
        self.rows.show_all()

    def open_files(self):
        try:
            Gio.Subprocess.new(
                [str(CENTER), f"{self.kind}-files"],
                Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_SILENCE,
            )
        except GLib.Error:
            self.status.set_text("Unable to open the file browser.")
            return
        self.window.hide_popup("browse files")

    def stop(self):
        self.messages.stop()
        self.messages = None
        self.clear_rows()
        window = self.window
        for part in (self.header, self.photos, self.inbox):
            part.destroy()
        window.frame.get_style_context().remove_class("devices")
        window.body.set_child_packing(window.column, True, True, 0, Gtk.PackType.START)
        window.column.set_size_request(-1, -1)
        window.search.set_no_show_all(False)
        window.tab_bar.set_no_show_all(len(window.views) == 1)
        window.stack.set_no_show_all(False)
        window.stack.set_homogeneous(True)
        window.stack.set_visible_child(window.active_view.widget)
