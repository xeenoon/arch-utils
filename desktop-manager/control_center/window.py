"""One on-demand window per session. Pages share navigation, not popupd's event loop."""

import subprocess
import sys
from pathlib import Path

from gi.repository import Gio, GLib

from . import shortcuts
from .library import Library
from .monitors import Arrangement, display_page
from .preferences import Preferences
from .settings import Interface, Settings, sway
from .ui import Gdk, Gtk, box, button, icon, label

PAGES = {
    "settings": (
        "Settings",
        "preferences-system-symbolic",
        "Mod4+i",
        "Hold the Windows key to reveal hidden bars.",
    ),
    "ui": (
        "UI/UX",
        "view-dual-symbolic",
        "Mod4+i",
        "Choose what appears in the overview and on the top bar.",
    ),
    "shortcuts": (
        "Shortcuts",
        "input-keyboard-symbolic",
        "Mod4+i",
        "Choose an action to change its key or mouse button. Apply to save your edits.",
    ),
    "gallery": (
        "App gallery",
        "view-grid-symbolic",
        "Mod4+Shift+g",
        "Click an app to open it or star it for quick access.",
    ),
    "quick": (
        "Quick apps",
        "starred-symbolic",
        "Mod4+q",
        "The first six apps have shortcuts. Use the arrows to reorder them.",
    ),
    "displays": (
        "Displays",
        "video-display-symbolic",
        "Mod4+p",
        "Choose a scale to preview it. Higher percentages make text and apps larger.",
    ),
}


class Window(Gtk.ApplicationWindow):
    def __init__(self, application):
        super().__init__(application=application, title="Desktop settings", decorated=False)
        visual = self.get_screen().get_rgba_visual()
        if visual:
            self.set_visual(visual)
        self.set_default_size(890, 660)
        self.connect("key-press-event", self.key_press)
        self.display_preview = None
        self.preferences = {}
        self.editor = None
        self.section = None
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
        for key, (title, symbol, _, _) in PAGES.items():
            nav = button(title, lambda k=key: self.show_page(k), symbol, "nav")
            sidebar.add(nav)
            self.nav[key] = nav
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
        try:
            self.update_shortcuts(shortcuts.load())
        except (OSError, ValueError):
            self.update_shortcuts({})
        self.show_all()
        self.connect("destroy", self.clean_up)

    def update_shortcuts(self, changes):
        self.remaps = changes
        for key, (title, _, default, _) in PAGES.items():
            chord = shortcuts.display(changes.get(default, default))
            self.nav[key].set_tooltip_text(f"{title}  ·  {chord}")
            if self.section == key:
                self.shortcut.set_text(chord)

    def clean_up(self, *_):
        if self.timeout:
            GLib.source_remove(self.timeout)
        self.library = self.preferences = self.editor = None

    def key_press(self, _, event):
        if event.keyval == Gdk.KEY_Escape:
            if self.section == "shortcuts" and self.editor and self.editor.editing:
                self.editor.cancel()
                return True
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

    def show_page(self, page):
        if (
            page in ("displays", "arrange")
            and self.display_preview
            and self.display_preview.page.get_mapped()
        ):
            return
        section = "displays" if page == "arrange" else page
        self.section = section
        title, _, shortcut, hint = PAGES[section]
        if page == "arrange":
            title = "Arrange displays"
            hint = "Drag screens to match your desk, or enter exact positions below."
        self.heading.set_text(title)
        self.shortcut.set_text(shortcuts.display(self.remaps.get(shortcut, shortcut)))
        self.hint.set_text(hint)
        self.notice.hide()
        for key, nav in self.nav.items():
            context = nav.get_style_context()
            if key == section:
                context.add_class("selected")
            else:
                context.remove_class("selected")
        for child in self.content.get_children():
            self.content.remove(child)
        if page in ("settings", "ui"):
            if page not in self.preferences:
                model = Interface if page == "ui" else Settings
                self.preferences[page] = Preferences(self, model)
            widget = self.preferences[page].widget
        elif page == "shortcuts":
            if self.editor is None:
                from .shortcut_editor import ShortcutEditor

                self.editor = ShortcutEditor(self)
            widget = self.editor.widget
        elif page == "arrange":
            widget = Arrangement(self).widget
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
        elif page == "shortcuts":
            if self.editor.editing:
                self.editor.focus_input()
            else:
                self.editor.search.grab_focus()
        elif section == "displays":
            widget.child_focus(Gtk.DirectionType.TAB_FORWARD)
        elif page in self.preferences:
            next(iter(self.preferences[page].controls.values())).grab_focus()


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
