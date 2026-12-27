"""Deliver gallery files to Chromium windows running through XWayland.

With fast pointer motion Chromium can see a drop before Sway has finished
converting the file list. Receive the real drop over the original client only,
then present a ready file using GDK's X11 drag protocol. No keyboard injection
or clipboard ownership is involved.
"""

import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkX11", "3.0")

from gi.repository import Gdk, GdkX11, GLib, Gtk

COPY = Gdk.DragAction.COPY


def offer(xid, point, uri):
    display = Gdk.Display.get_default()
    if not isinstance(display, GdkX11.X11Display):
        return False
    screen = display.get_default_screen()
    owner = Gtk.Invisible.new_for_screen(screen)
    owner.realize()
    source = owner.get_window()
    files = Gdk.Atom.intern("text/uri-list", False)
    selection = Gdk.Atom.intern("XdndSelection", False)
    context = Gdk.drag_begin(source, [files])
    dest, protocol = Gdk.drag_find_window_for_screen(context, source, screen, *point)
    if not dest or dest.get_xid() != xid or protocol != Gdk.DragProtocol.XDND:
        owner.destroy()
        return False

    owner.connect("selection-get", lambda _, data, *_args: data.set_uris([uri]))
    Gtk.selection_add_target(owner, selection, files, 0)
    if not Gtk.selection_owner_set_for_display(
        display, owner, selection, Gdk.CURRENT_TIME
    ):
        owner.destroy()
        return False

    # The first position asks for the file list. A subsequent position may
    # be needed once the editor has decided whether it accepts the file.
    sent = False
    deadline = GLib.get_monotonic_time() + GLib.USEC_PER_SEC

    def advance():
        nonlocal sent
        if context.get_selected_action() == COPY:
            Gdk.drag_drop(context, Gdk.CURRENT_TIME)
            sent = True
            # Let the recipient finish its selection request before exit.
            GLib.timeout_add(500, Gtk.main_quit)
            return False
        if GLib.get_monotonic_time() >= deadline:
            Gdk.drag_abort(context, Gdk.CURRENT_TIME)
            Gtk.main_quit()
            return False
        Gdk.drag_motion(context, dest, protocol, *point, COPY, COPY, Gdk.CURRENT_TIME)
        return True

    GLib.timeout_add(35, advance)
    Gtk.main()
    owner.destroy()
    display.flush()
    return sent


if __name__ == "__main__":
    window, x, y = map(int, sys.argv[1:])
    sys.exit(0 if offer(window, (x, y), sys.stdin.read()) else 1)
