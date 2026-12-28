"""Search and edit desktop shortcuts without grabbing the global keyboard."""

import subprocess
import threading

from gi.repository import GLib

from . import shortcuts
from .ui import Gdk, Gtk, box, button, icon, label, scroll


class ShortcutEditor:
    def __init__(self, window):
        self.window = window
        self.widget = Gtk.Stack()
        self.widget.get_style_context().add_class("shortcuts")
        self.widget.set_homogeneous(False)
        self.editing = None
        self.busy = False
        self.saved = shortcuts.load()
        self.draft = self.saved.copy()
        self.reserved = None
        page = box(True, 12)
        self.widget.add_named(page, "list")
        tools = box(spacing=12)
        self.search = Gtk.SearchEntry(hexpand=True, placeholder_text="Search actions or shortcuts")
        self.search.connect("changed", self.filter)
        self.search.connect("activate", self.first)
        self.search.connect("key-press-event", self.search_key)
        tools.add(self.search)
        self.changed = Gtk.ToggleButton(label="Custom only")
        self.changed.connect("toggled", self.filter)
        tools.add(self.changed)
        page.add(tools)
        rows = box(True, 5)
        self.view = scroll(rows)
        page.add(self.view)
        self.rows = {}
        self.headings = {}
        for name, group in shortcuts.GROUPS.items():
            heading = label(name.upper(), "section")
            self.headings[name] = heading
            rows.add(heading)
            for action, title in group.items():
                row = Gtk.Button()
                row.get_style_context().add_class("shortcut-row")
                row.connect("clicked", lambda _, a=action: self.edit(a))
                content = box(spacing=10)
                content.add(label(title, expand=True))
                badge = label("", "key")
                content.add(badge)
                content.add(icon("go-next-symbolic", 15))
                row.add(content)
                rows.add(row)
                self.rows[action] = row, badge
        self.empty = label("", "muted")
        rows.add(self.empty)
        footer = box(spacing=8)
        self.defaults = button(
            "Defaults", lambda: self.reset(shortcuts.defaults(self.saved, self.reserved))
        )
        footer.add(self.defaults)
        self.status = label("", "muted", expand=True)
        footer.add(self.status)
        self.undo = button("Undo edits", lambda: self.reset(self.saved))
        footer.add(self.undo)
        self.apply = button("Apply shortcuts", self.save, style="primary")
        footer.add(self.apply)
        page.add(footer)
        page.show_all()
        for widget in [
            *self.headings.values(),
            self.empty,
            *(row for row, _ in self.rows.values()),
        ]:
            widget.set_no_show_all(True)
        self.refresh()
        threading.Thread(target=self.check_personal, daemon=True).start()

    def check_personal(self):
        # Includes can live on slow mounts. Leave search and navigation available.
        def finished(reserved, error=None):
            if self.window.editor is None:
                return False
            if error:
                self.status.set_text("Unavailable")
                self.window.message(error, error=True)
            else:
                self.reserved = reserved
                self.refresh()
            return False

        try:
            reserved = shortcuts.personal_bindings()
        except (OSError, ValueError, RuntimeError) as error:
            GLib.idle_add(finished, None, str(error))
        else:
            GLib.idle_add(finished, reserved)

    def refresh(self):
        count = 0
        for action, (row, badge) in self.rows.items():
            chord = self.draft.get(action, action)
            locked = self.reserved is not None and (
                action in self.reserved or chord in self.reserved
            )
            text = "Personal binding" if locked else shortcuts.display(chord)
            badge.set_text(text)
            row.set_sensitive(self.reserved is not None and not locked)
            row.set_tooltip_text("Managed by your Sway configuration" if locked else None)
            row.get_accessible().set_name(f"{shortcuts.ACTIONS[action]} · {text}")
            style = badge.get_style_context()
            if action in self.draft:
                style.add_class("custom-key")
            else:
                style.remove_class("custom-key")
            count += chord != self.saved.get(action, action)
        self.status.set_text(f"{count} unsaved" if count else "")
        self.undo.set_sensitive(bool(count))
        self.defaults.set_sensitive(self.reserved is not None)
        self.apply.set_sensitive(self.reserved is not None and bool(count))
        if self.reserved is None:
            self.status.set_text("Checking…")
        self.filter()

    def filter(self, *_):
        query = self.search.get_text().lower().replace("+", " ").split()
        any_visible = False
        for name, group in shortcuts.GROUPS.items():
            visible = False
            for action, title in group.items():
                row, badge = self.rows[action]
                text = f"{name} {title} {badge.get_text()}".lower()
                match = all(word in text for word in query)
                match &= not self.changed.get_active() or action in self.draft
                row.set_visible(match)
                visible |= match
            self.headings[name].set_visible(visible)
            any_visible |= visible
        self.empty.set_text("No matching shortcuts." if query else "No custom shortcuts yet.")
        self.empty.set_visible(not any_visible)
        if self.search.has_focus():
            self.view.get_vadjustment().set_value(0)

    def search_key(self, _, event):
        if event.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self.first()
            return True
        return False

    def first(self, *_):
        for action, (row, _) in self.rows.items():
            if row.get_visible() and row.get_sensitive():
                self.edit(action)
                return

    def reset(self, changes):
        self.draft = changes.copy()
        self.refresh()

    def edit(self, action):
        self.editing = action
        if self.widget.get_child_by_name("edit") is None:
            self.build_editor()
        self.title.set_text(shortcuts.ACTIONS[action])
        self.default.set_text(f"Default   ·   {shortcuts.display(action)}")
        self.select(self.draft.get(action, action))
        self.widget.set_visible_child_name("edit")
        self.focus_input()

    def build_editor(self):
        edit = box(True, 14)
        details = box(True, 11, "display-card")
        edit.add(scroll(details))
        self.title = label("", "scale-title")
        self.default = label("", "muted")
        details.add(self.title)
        details.add(self.default)
        details.add(label("MODIFIERS", "section"))
        modifiers = box(spacing=8)
        modifiers.set_homogeneous(True)
        self.modifiers = {}
        for key, name in shortcuts.MODIFIERS.items():
            toggle = Gtk.ToggleButton(label=name)
            toggle.connect("toggled", self.preview)
            modifiers.add(toggle)
            self.modifiers[key] = toggle
        details.add(modifiers)
        details.add(label("KEY OR MOUSE BUTTON", "section"))
        inputs = box(spacing=8)
        inputs.set_homogeneous(True)
        self.inputs = {}
        for key, name in {"key": "Keyboard", **shortcuts.MOUSE}.items():
            toggle = Gtk.RadioButton.new_with_label_from_widget(self.inputs.get("key"), name)
            toggle.set_mode(False)
            toggle.get_style_context().add_class("toggle")
            toggle.connect("toggled", self.preview)
            inputs.add(toggle)
            self.inputs[key] = toggle
        details.add(inputs)
        self.key = Gtk.ComboBoxText()
        self.key.get_accessible().set_name("Keyboard key")
        for key, name in shortcuts.KEYS.items():
            self.key.append(key, name)
        self.key.connect("changed", self.preview)
        self.key.connect("key-press-event", self.pick_key)
        details.add(self.key)
        self.help = label("", "muted")
        self.help.set_line_wrap(True)
        self.help.set_max_width_chars(52)
        details.add(self.help)
        self.result = label("", "value")
        self.result.set_line_wrap(True)
        self.result.set_max_width_chars(52)
        details.add(self.result)
        actions = box(spacing=8)
        actions.add(button("Reset to default", lambda: self.select(self.editing)))
        self.accept = button("Use shortcut", self.choose, style="primary")
        actions.pack_end(self.accept, False, False, 0)
        actions.pack_end(button("Cancel", self.cancel), False, False, 0)
        edit.add(actions)
        self.widget.add_named(edit, "edit")
        edit.show_all()

    def focus_input(self):
        if self.inputs["key"].get_active():
            self.key.grab_focus()
        else:
            next(toggle for toggle in self.inputs.values() if toggle.get_active()).grab_focus()

    def select(self, chord):
        *mods, key = chord.split("+")
        self.key.set_active_id(key if key in shortcuts.KEYS else self.editing.split("+")[-1])
        for mod, toggle in self.modifiers.items():
            toggle.set_active(mod in mods)
        self.inputs[key if key in shortcuts.MOUSE else "key"].set_active(True)
        self.preview()

    def pick_key(self, _, event):
        if event.keyval in (Gdk.KEY_Tab, Gdk.KEY_Return, Gdk.KEY_space):
            return False
        key = Gdk.keyval_name(Gdk.keyval_to_lower(event.keyval))
        if key in shortcuts.KEYS:
            self.key.set_active_id(key)
            return True
        return False

    def preview(self, *_):
        key = next((k for k, toggle in self.inputs.items() if toggle.get_active()), None)
        if key is None:
            return
        keyboard = key == "key"
        self.key.set_sensitive(keyboard)
        self.help.set_text(
            "Choose a key or focus the list and type just the key. Select modifiers above "
            "to avoid triggering existing shortcuts."
            if keyboard
            else "Mouse shortcuts act on the window under the pointer. A side button used alone "
            "replaces its usual action."
        )
        if keyboard:
            key = self.key.get_active_id()
            if not key:
                return
        mods = [name for name, toggle in self.modifiers.items() if toggle.get_active()]
        chord = "+".join([*mods, key])
        self.proposed = self.draft.copy()
        if chord == self.editing:
            self.proposed.pop(self.editing, None)
        else:
            self.proposed[self.editing] = chord
        try:
            shortcuts.validate(self.proposed)
            if chord in self.reserved:
                raise ValueError(f"{shortcuts.display(chord)} is a personal Sway binding.")
        except ValueError as error:
            self.accept.set_sensitive(False)
            self.result.set_name("error")
            self.result.set_text(str(error))
        else:
            self.accept.set_sensitive(True)
            self.result.set_name("preview")
            self.result.set_text(shortcuts.display(chord))

    def choose(self):
        self.reset(self.proposed)
        self.cancel()

    def cancel(self):
        action = self.editing
        self.editing = None
        self.widget.set_visible_child_name("list")
        row, _ = self.rows[action]
        (row if row.get_visible() else self.search).grab_focus()

    def save(self):
        if self.busy:
            return
        self.busy = True
        self.widget.set_sensitive(False)

        def finished(error=None):
            self.busy = False
            if not self.window.get_mapped():
                return False
            self.widget.set_sensitive(True)
            if not error:
                self.saved = self.draft.copy()
                self.window.update_shortcuts(self.saved)
                self.refresh()
            if self.widget.get_mapped():
                self.window.message(error or "Shortcuts saved", error=bool(error))
            return False

        def apply():
            try:
                shortcuts.save(self.saved, self.draft)
            except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
                GLib.idle_add(finished, str(error))
            else:
                GLib.idle_add(finished)

        threading.Thread(target=apply).start()
