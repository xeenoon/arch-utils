"""Transient, non-focusing message cards. Only local buttons can copy a code."""

from gi.repository import GLib

from popup_theme import GtkLayerShell, themed_css

from .phone_sms import copy_code
from .ui import Gdk, Gtk, Pango, box, button, icon, label

CSS = b"""
window { background: transparent; }
.sms-card {
  color: #cdd6f4; background: #1e1e2e; border-radius: 16px;
  border: 1px solid #585b70; padding: 12px 16px 16px;
}
.sms-title { font-size: 14px; font-weight: 700; }
.sms-body { font-size: 14px; }
.sms-type { color: #a6adc8; font-size: 12px; }
button { border: 0; box-shadow: none; min-height: 24px; min-width: 24px; }
.dismiss { padding: 2px; background: transparent; color: #bac2de; }
.dismiss:hover { background: #45475a; }
.copy { padding: 5px 14px; background: #89b4fa; color: #11111b;
  font-weight: 700; border-radius: 9px; }
.copy:hover { background: #b4befe; }
"""
_window = None


class Cards(Gtk.Window):
    def __init__(self):
        super().__init__(decorated=False, resizable=False, accept_focus=False)
        self.set_visual(self.get_screen().get_rgba_visual())
        provider = Gtk.CssProvider()
        provider.load_from_data(themed_css(CSS))
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_namespace(self, "phone-messages")
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.NONE)
        for edge in (GtkLayerShell.Edge.BOTTOM, GtkLayerShell.Edge.RIGHT):
            GtkLayerShell.set_anchor(self, edge, True)
            GtkLayerShell.set_margin(self, edge, 24)
        self.stack = box(True, 8)
        self.add(self.stack)

    def push(self, sender, body, code):
        card = box(True, 9, "sms-card")
        card.set_size_request(340, -1)
        header = box(spacing=10)
        header.add(icon("phone-symbolic", 16))
        header.add(label(" ".join(sender.split()), "sms-title", True))
        header.add(label("SMS", "sms-type"))
        header.add(
            button("", card.destroy, "window-close-symbolic", "dismiss", "Dismiss")
        )
        card.add(header)
        text = label(" ".join(body.split()), "sms-body")
        text.set_max_width_chars(38)
        text.set_line_wrap(True)
        text.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        text.set_ellipsize(Pango.EllipsizeMode.END)
        text.set_lines(4)
        card.add(text)

        def dismiss():
            nonlocal timer
            timer = None
            card.destroy()

        def destroyed(*_):
            nonlocal timer
            if timer:
                GLib.source_remove(timer)
                timer = None
            if not self.stack.get_children():
                self.hide()

        def copied(ok):
            nonlocal timer
            if not timer:
                return
            action.set_label("Copied" if ok else "Try again")
            action.set_sensitive(not ok)
            if ok:
                GLib.source_remove(timer)
                timer = GLib.timeout_add(850, dismiss)

        def clicked(widget):
            if timer and widget.get_sensitive():
                widget.set_sensitive(False)
                copy_code(code, copied)

        if code:
            action = Gtk.Button(label="Copy code", halign=Gtk.Align.END)
            action.get_style_context().add_class("copy")
            action.connect("clicked", clicked)
            card.add(action)
        timer = GLib.timeout_add_seconds(30 if code else 12, dismiss)
        card.connect("destroy", destroyed)
        self.stack.add(card)
        if len(children := self.stack.get_children()) > 3:
            children[0].destroy()
        self.show_all()


def show_message(sender, body, code):
    global _window
    if _window is None:
        _window = Cards()
    _window.push(sender, body, code)
