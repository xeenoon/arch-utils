"""Shared GTK widgets for the control center."""

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk, Pango

__all__ = ["Gdk", "Gtk", "Pango", "box", "button", "icon", "label", "scroll"]


def box(vertical=False, spacing=0, name=None):
    widget = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL,
        spacing=spacing,
    )
    if name:
        widget.get_style_context().add_class(name)
    return widget


def label(text, style=None, expand=False):
    widget = Gtk.Label(label=text, xalign=0, hexpand=expand)
    if style:
        widget.get_style_context().add_class(style)
    if expand:
        widget.set_ellipsize(Pango.EllipsizeMode.END)
        widget.set_width_chars(1)
    return widget


def icon(name, size=18):
    image = Gtk.Image.new_from_icon_name(name, Gtk.IconSize.BUTTON)
    image.set_pixel_size(size)
    return image


def button(title, callback, symbol=None, style=None, tip=None):
    widget = Gtk.Button()
    content = box(spacing=9)
    if symbol:
        content.add(icon(symbol))
    if title:
        content.add(label(title))
    widget.add(content)
    widget.connect("clicked", lambda _: callback())
    if style:
        widget.get_style_context().add_class(style)
    if tip:
        widget.set_tooltip_text(tip)
    widget.get_accessible().set_name(tip or title)
    return widget


def scroll(content):
    view = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
    view.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    view.add(content)
    return view
