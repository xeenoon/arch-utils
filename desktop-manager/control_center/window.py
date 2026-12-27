"""One on-demand window per session. Pages share navigation, not popupd's event loop."""

import subprocess
import sys
from pathlib import Path

from gi.repository import Gio, GLib

from . import displays
from .library import Library
from .monitors import display_page
from .preferences import Preferences
from .settings import sway
from .ui import Gdk, Gtk, box, button, icon, label

PAGES = {
    "settings": (
        "Settings",
        "preferences-system-symbolic",
        "Win + I",
        "Hold the Windows key to reveal hidden bars.",
    ),
    "gallery": (
        "App gallery",
        "view-grid-symbolic",
        "Win + Shift + G",
        "Click an app to open it or star it for quick access.",
    ),
    "quick": (
        "Quick apps",
        "starred-symbolic",
        "Win + Q",
        "The first six apps have shortcuts. Use the arrows to reorder them.",
    ),
    "displays": (
        "Displays",
        "video-display-symbolic",
        "Win + P",
        "Choose Arrange displays to drag screens, set resolution, scale or rotate.",
    ),
}


class Window(Gtk.ApplicationWindow):
    def __init__(self, application):
        super().__init__(application=application, title="Desktop settings", decorated=False)
        self.set_default_size(890, 660)
        self.connect("key-press-event", self.key_press)
        self.preferences = None
        self.library = None
        self.timeout = None
        self.nav = {}
        layout = box()
        self.add(layout)
        sidebar = box(True, 6, "sidebar")
        layout.add(sidebar)
        branding = box(spacing=10, name="branding")
        branding.add(icon("computer-symbolic", 23))
        branding.add(label("Desktop", "brand"))
        sidebar.add(branding)
        for key, (title, symbol, shortcut, _) in PAGES.items():
            nav = button(
                title, lambda k=key: self.show_page(k), symbol, "nav", f"{title}  ·  {shortcut}"
            )
            sidebar.add(nav)
            self.nav[key] = nav
        sidebar.pack_end(label("Sway  /  Waybar", "footnote"), False, False, 0)
        body = box(True, 16, "body")
        body.set_hexpand(True)
        layout.add(body)
        header = box(spacing=12)
        self.heading = label("", "heading", expand=True)
        header.add(self.heading)
        self.shortcut = label("", "key")
        header.add(self.shortcut)
        header.add(button("", self.close, "window-close-symbolic", "close", "Close  ·  Esc"))
        body.add(header)
        self.hint = label("", "muted")
        self.hint.set_line_wrap(True)
        self.hint.set_max_width_chars(58)
        body.add(self.hint)
        self.notice = label("", "notice")
        self.notice.set_line_wrap(True)
        self.notice.set_max_width_chars(56)
        self.notice.set_no_show_all(True)
        body.add(self.notice)
        self.content = box(True)
        self.content.set_vexpand(True)
        body.add(self.content)
        self.show_all()
        self.connect("destroy", self.clean_up)

    def clean_up(self, *_):
        if self.timeout:
            GLib.source_remove(self.timeout)
        self.library = self.preferences = None

    def key_press(self, _, event):
        if event.keyval == Gdk.KEY_Escape:
            self.close()
            return True
        return False

    def message(self, text, error=False):
        if self.timeout:
            GLib.source_remove(self.timeout)
            self.timeout = None
        self.notice.set_name("error" if error else "success")
        self.notice.set_text(text)
        self.notice.set_visible(True)

        def clear():
            self.timeout = None
            self.notice.hide()

        if not error:
            self.timeout = GLib.timeout_add(2000, clear)

    def open_editor(self):
        # Release the floating window so it cannot cover the tiled editor.
        displays.edit()
        self.close()

    def show_page(self, page):
        title, _, shortcut, hint = PAGES[page]
        self.heading.set_text(title)
        self.shortcut.set_text(shortcut)
        self.hint.set_text(hint)
        self.notice.hide()
        for key, nav in self.nav.items():
            context = nav.get_style_context()
            if key == page:
                context.add_class("selected")
            else:
                context.remove_class("selected")
        for child in self.content.get_children():
            self.content.remove(child)
        if page == "settings":
            if self.preferences is None:
                self.preferences = Preferences(self)
            widget = self.preferences.widget
        elif page == "displays":
            widget = display_page(self)
        else:
            if self.library is None:
                self.library = Library(self)
            widget = self.library.gallery() if page == "gallery" else self.library.quick()
        self.content.pack_start(widget, True, True, 0)
        self.content.show_all()
        if page == "gallery":
            self.library.search.grab_focus()


class Center(Gtk.Application):
    def __init__(self):
        GLib.set_prgname("io.github.archutils.Desktop")
        super().__init__(
            application_id="io.github.archutils.Desktop",
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )

    def do_startup(self):
        Gtk.Application.do_startup(self)
        css = Gtk.CssProvider()
        css.load_from_path(str(Path(__file__).with_name("style.css")))
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        sys.excepthook = self.on_error

    def on_error(self, kind, error, traceback):
        sys.__excepthook__(kind, error, traceback)
        window = self.get_active_window()
        if window and isinstance(
            error,
            (OSError, GLib.Error, ValueError, RuntimeError, TypeError, subprocess.TimeoutExpired),
        ):
            window.message(str(error), error=True)

    def do_command_line(self, command):
        page = command.get_arguments()[1]
        window = self.get_active_window()
        if window is None:
            window = Window(self)
        else:
            # GTK presents a reused surface on its original workspace. Bring
            # only the control center to the workspace that requested it.
            sway(
                '[app_id="^io[.]github[.]archutils[.]Desktop$"] '
                "move container to workspace current, move position center, focus"
            )
        window.present()
        window.show_page(page)
        return 0
