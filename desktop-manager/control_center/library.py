"""Searchable application tiles and ordered favourites."""

import threading

from gi.repository import Gio, GLib

from . import apps, shortcuts
from .settings import SLOTS, load_pins, save_pins
from .ui import Gtk, Pango, box, button, label, scroll


def app_icon(app, size):
    image = (
        Gtk.Image.new_from_gicon(app.get_icon(), Gtk.IconSize.DIALOG)
        if app and app.get_icon()
        else (Gtk.Image.new_from_icon_name("application-x-executable", Gtk.IconSize.DIALOG))
    )
    image.set_pixel_size(size)
    return image


class Library:
    def __init__(self, window):
        self.window = window
        self.apps = apps.catalog()
        self.pins = load_pins(self.apps)
        self.gallery_page = None
        self.pin_buttons = {}
        self.launching = False
        self.apps_dirty = False
        self.monitor = Gio.AppInfoMonitor.get()
        self.monitor_handler = self.monitor.connect("changed", self.invalidate_apps)
        window.connect("destroy", self.disconnect_monitor)

    def invalidate_apps(self, *_):
        self.apps_dirty = True

    def disconnect_monitor(self, *_):
        self.monitor.disconnect(self.monitor_handler)

    def refresh_catalog(self):
        if not self.apps_dirty:
            return
        self.apps = apps.catalog()
        self.pins = load_pins(self.apps)
        if self.gallery_page is not None:
            self.gallery_page.destroy()
            self.gallery_page = None
        self.pin_buttons.clear()
        self.apps_dirty = False

    def launch(self, key):
        if key == "io.github.archutils.Desktop.desktop":
            self.window.show_page("settings")
            return
        if key == "nwg-displays.desktop":
            self.window.show_page("arrange")
            return
        if self.launching:
            return
        self.launching = True
        app = self.apps[key]

        def finish(error):
            self.launching = False
            if self.window.get_mapped():
                if error:
                    self.window.message(error, error=True)
                else:
                    self.window.close()
            return False

        def launch():
            try:
                apps.launch(app)
            except (GLib.Error, OSError, RuntimeError) as error:
                GLib.idle_add(finish, str(error))
            else:
                GLib.idle_add(finish, None)

        threading.Thread(target=launch, daemon=True).start()

    def change(self, pins):
        save_pins(pins)
        changed = set(self.pins) ^ set(pins)
        self.pins = pins
        for key in changed:
            if key in self.pin_buttons:
                self.style_pin(key, self.pin_buttons[key])

    def toggle(self, key):
        if key in self.pins:
            self.change([item for item in self.pins if item != key])
        else:
            self.change([*self.pins, key])
        self.window.message(
            "Added to Quick apps" if key in self.pins else "Removed from Quick apps"
        )

    def style_pin(self, key, pin):
        active = key in self.pins
        name = "starred-symbolic" if active else "non-starred-symbolic"
        pin.set_image(Gtk.Image.new_from_icon_name(name, Gtk.IconSize.BUTTON))
        action = "Unpin" if active else "Pin"
        tip = f"{action} {self.apps[key].get_display_name()}"
        pin.set_tooltip_text(tip)
        pin.get_accessible().set_name(tip)
        context = pin.get_style_context()
        if active:
            context.add_class("pinned")
        else:
            context.remove_class("pinned")

    def tile(self, key, app):
        title = app.get_display_name()
        tile = Gtk.Overlay()
        run = Gtk.Button(tooltip_text=title)
        run.get_style_context().add_class("tile")
        run.connect("clicked", lambda _: self.launch(key))
        run.get_accessible().set_name(title)
        content = box(True, 9)
        content.add(app_icon(app, 38))
        caption = label(title)
        caption.set_max_width_chars(13)
        caption.set_ellipsize(Pango.EllipsizeMode.END)
        caption.set_xalign(0.5)
        content.add(caption)
        run.add(content)
        tile.add(run)
        pin = Gtk.Button(halign=Gtk.Align.END, valign=Gtk.Align.START)
        pin.get_style_context().add_class("star")
        self.style_pin(key, pin)
        self.pin_buttons[key] = pin
        pin.connect("clicked", lambda _: self.toggle(key))
        tile.add_overlay(pin)
        return tile

    def gallery(self):
        # Keep one grid for this window. Loading every icon again stalls navigation.
        self.refresh_catalog()
        if self.gallery_page is not None:
            self.search.set_text("")
            return self.gallery_page
        page = box(True, 14)
        search = Gtk.SearchEntry(placeholder_text="Search installed apps")
        page.add(search)
        grid = Gtk.FlowBox(
            selection_mode=Gtk.SelectionMode.NONE,
            homogeneous=True,
            min_children_per_line=2,
            max_children_per_line=6,
            column_spacing=8,
            row_spacing=8,
            valign=Gtk.Align.START,
        )
        index = {}
        for key, app in self.apps.items():
            names = " ".join(apps.aliases(app, key))
            index[key] = f"{names} {key} {app.get_description() or ''}".casefold()
            tile = self.tile(key, app)
            grid.add(tile)
            tile.get_parent().key = key
        view = scroll(grid)
        page.add(view)
        empty = label("No matching apps. Try a different name.", "muted")
        empty.set_no_show_all(True)
        page.add(empty)

        def filter_apps(*_):
            query = search.get_text().strip().casefold()
            self.matches = [key for key, text in index.items() if query in text]
            grid.invalidate_filter()
            empty.set_visible(not self.matches)
            view.set_visible(bool(self.matches))
            view.get_vadjustment().set_value(0)

        grid.set_filter_func(lambda child: search.get_text().strip().casefold() in index[child.key])
        search.connect("changed", filter_apps)
        search.connect("activate", lambda _: self.launch(self.matches[0]) if self.matches else None)
        filter_apps()
        self.search = search
        self.gallery_page = page
        return page

    def move(self, key, offset):
        pins = self.pins.copy()
        index = pins.index(key)
        pins.insert(index + offset, pins.pop(index))
        self.change(pins)
        self.window.show_page("quick")

    def remove(self, key):
        self.change([item for item in self.pins if item != key])
        self.window.show_page("quick")

    def quick(self):
        self.refresh_catalog()
        page = box(True, 14)
        rows = box(True, 7)
        page.add(scroll(rows))
        if not self.pins:
            rows.add(label("Star an app in the gallery to pin it here.", "muted"))
        for i, key in enumerate(self.pins):
            app = self.apps.get(key)
            row = box(spacing=4, name="quick")
            run = Gtk.Button(hexpand=True, sensitive=app is not None)
            run.connect("clicked", lambda _, k=key: self.launch(k))
            content = box(spacing=14)
            content.add(app_icon(app, 32))
            title = app.get_display_name() if app else f"{key} • unavailable"
            content.add(label(title, expand=True))
            run.get_accessible().set_name(title)
            if i < SLOTS:
                default = f"Mod4+F{i + 1}"
                chord = self.window.remaps.get(default, default)
                content.add(label(shortcuts.display(chord), "key"))
            run.add(content)
            row.add(run)
            for direction, symbol, text in [
                (-1, "go-up-symbolic", "Move up"),
                (1, "go-down-symbolic", "Move down"),
            ]:
                move = button("", lambda k=key, d=direction: self.move(k, d), symbol, tip=text)
                move.set_sensitive(0 <= i + direction < len(self.pins))
                row.add(move)
            row.add(button("", lambda k=key: self.remove(k), "list-remove-symbolic", tip="Unpin"))
            rows.add(row)
        page.add(
            button(
                "Choose apps",
                lambda: self.window.show_page("gallery"),
                "list-add-symbolic",
                "primary",
            )
        )
        return page
