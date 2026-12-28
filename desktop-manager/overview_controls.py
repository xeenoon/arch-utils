"""Native GTK controls shared by the overview's GL and Cairo renderers."""

import subprocess
import threading
from functools import partial

from gi.repository import Gdk, GLib, Gtk, Pango

import workspace_actions as actions
from control_center.settings import Interface
from control_center.ui import box, button, label

CSS = b"""
window { background: transparent; }
.overview-header { padding: 14px 26px; }
.overview-header, .review, .feedback {
  font: 14px "Adwaita Sans", sans-serif; color: #cdd6f4;
}
.overview-header label, .review label { color: inherit; }
.overview-header .title, .review .title { font-size: 17px; font-weight: bold; }
.overview-header .detail, .review .detail { color: #a6adc8; font-size: 13px; }
.overview-header button, .review button, button.preview-close {
  background: #313244; color: #cdd6f4; border: none; border-radius: 10px;
  box-shadow: none; text-shadow: none; padding: 9px 14px; min-height: 18px;
}
.overview-header button, button.preview-close {
  padding: 5px; min-height: 20px; min-width: 20px; border-radius: 15px;
}
button.preview-close { background: #181825; box-shadow: inset 0 0 0 1px #585b70; }
.overview-header button:hover, .review button:hover { background: #45475a; }
.review button.primary { background: #cba6f7; color: #181825; font-weight: bold; }
.review button.primary:hover { background: #ddc6fc; }
.review button.danger { color: #f38ba8; }
.review button.danger:hover, button.preview-close:hover { background: #f38ba8; color: #181825; }
.review button:focus, .overview-header button:focus, button.preview-close:focus {
  box-shadow: inset 0 0 0 2px #cba6f7;
}
.review, .feedback {
  background: #1e1e2e; border: 1px solid #585b70; border-radius: 16px; padding: 22px;
}
.feedback { padding: 10px 16px; margin-bottom: 28px; }
"""


def count_text(n):
    return f"{n} window" if n == 1 else f"{n} windows"


class Controls:
    def __init__(self, owner, overlay):
        self.owner = owner
        self.busy = False
        self.timer = None
        self.header = box(spacing=16, name="overview-header")
        self.header.set_valign(Gtk.Align.START)
        info = box(True, 2)
        self.title = label("", "title", expand=True)
        self.title.set_single_line_mode(True)
        self.detail = label("", "detail", expand=True)
        info.add(self.title)
        info.add(self.detail)
        self.header.pack_start(info, True, True, 0)
        self.hints = label(
            "← →  Workspace     ↑ ↓  Desktop     Shift + ← →  Window     F10  Actions", "detail"
        )
        self.hints.set_no_show_all(True)
        self.header.add(self.hints)
        self.manage = button(
            "", self.menu, "view-more-symbolic", tip="Workspace and desktop actions · F10"
        )
        self.manage.set_valign(Gtk.Align.CENTER)
        self.manage.set_can_focus(False)
        self.manage.show_all()
        self.manage.set_no_show_all(True)
        self.header.add(self.manage)
        overlay.add_overlay(self.header)

        self.close = button("", self.review_window, "window-close-symbolic", "preview-close")
        self.close.set_can_focus(False)
        self.close.set_halign(Gtk.Align.START)
        self.close.set_valign(Gtk.Align.START)
        self.review = box(True, 14, "review")
        self.review.set_halign(Gtk.Align.CENTER)
        self.review.set_valign(Gtk.Align.CENTER)
        self.feedback = label("", "feedback")
        self.feedback.set_halign(Gtk.Align.CENTER)
        self.feedback.set_valign(Gtk.Align.END)
        self.feedback.set_line_wrap(True)
        self.feedback.set_max_width_chars(56)
        for child in (self.close, self.review, self.feedback):
            child.show_all()
            child.hide()
            child.set_no_show_all(True)
            overlay.add_overlay(child)
        owner.connect("hide", self.clear)
        self.reset()

    def reset(self):
        self.options = Interface.load()
        self.clear()

    def clear(self, *_):
        self.clear_notice()
        self.review.hide()
        self.close.hide()
        self.last = None

    def clear_notice(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None
        self.feedback.hide()

    def notice(self, message):
        self.clear_notice()
        self.feedback.set_text(message)
        self.feedback.show()

        def clear():
            self.timer = None
            self.feedback.hide()

        self.timer = GLib.timeout_add(3800, clear)

    @property
    def active(self):
        return self.review.get_visible() or self.busy

    def update(self):
        owner = self.owner
        slot = owner.current_slot()
        self.header.set_opacity(min(1, owner.open_t * 2))
        settled = (
            owner.open_t == 1
            and abs(owner.target_x - owner.off_x) < 0.015
            and abs(owner.target_y - owner.off_y) < 0.015
        )
        state = (slot, owner.win_index, owner._hover, settled, owner.output_size(), self.active)
        if self.last == state:
            return
        self.last = state
        title, detail = owner.header_text()
        self.title.set_text(title)
        self.detail.set_text(detail)
        self.hints.set_visible(
            self.options.hints and owner.output_size()[0] >= 900 and not self.active
        )
        self.manage.set_visible(
            bool(
                slot
                and not slot.is_add
                and self.options.manage_button
                and not self.active
                and not owner.args.dummy
            )
        )
        self.close.hide()
        if not (
            settled
            and slot
            and slot.windows
            and self.options.close_button
            and not self.active
            and not owner.args.dummy
        ):
            return
        hover = owner._hover
        index = hover[2] if hover and hover[:2] == (owner.row, owner.col) else owner.win_index
        win = slot.windows[index]
        x, y, w, h = owner.preview_rect(win)
        if w < 44 or h < 44:
            return
        self.close_target = win
        name = f"Close {win.title or win.app_id}"
        if index == owner.win_index:
            name += " · Delete"
        self.close.set_tooltip_text(name)
        self.close.get_accessible().set_name(name)
        self.close.set_margin_start(max(0, round(x + w - 38)))
        self.close.set_margin_top(max(0, round(y + 8)))
        self.close.show()

    def handle_key(self, key):
        if self.busy:
            if key == Gdk.KEY_Escape:
                self.owner.dismiss()
            return True
        if key == Gdk.KEY_Escape:
            self.cancel()
        elif key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space):
            focused = self.owner.get_focus()
            if focused in self.choices:
                focused.clicked()
        elif key in (Gdk.KEY_Up, Gdk.KEY_Down, Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab):
            focused = self.owner.get_focus()
            index = self.choices.index(focused) if focused in self.choices else -1
            step = -1 if key in (Gdk.KEY_Up, Gdk.KEY_ISO_Left_Tab) else 1
            self.choices[(index + step) % len(self.choices)].grab_focus()
        return True

    def cancel(self):
        if not self.busy:
            self.review.hide()
            self.owner.set_focus(None)
            self.update()

    def panel(self, title, text, choices):
        self.clear_notice()
        for child in self.review.get_children():
            child.destroy()
        heading = label(title, "title")
        heading.set_max_width_chars(40)
        heading.set_ellipsize(Pango.EllipsizeMode.END)
        self.review.add(heading)
        if text:
            details = label(text, "detail")
            details.set_line_wrap(True)
            details.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
            details.set_max_width_chars(46)
            self.review.add(details)
        buttons = box(True, 6)
        self.review.add(buttons)
        for name, callback, style in choices:
            buttons.add(button(name, callback, style=style))
        cancel = button("Cancel", self.cancel)
        buttons.add(cancel)
        self.choices = buttons.get_children()
        self.review.get_accessible().set_name(f"{title}. {text}")
        for child in self.review.get_children():
            child.show_all()
        self.review.show()
        self.update()
        cancel.grab_focus()

    def menu(self):
        owner = self.owner
        slot = owner.current_slot()
        if not slot or slot.is_add or self.busy or owner.args.dummy:
            return
        choices = []
        if slot.windows:
            choices.append(("Close selected window…", self.review_selected, None))
        if slot.workspace:
            choices.append((f"Remove workspace {slot.local}…", self.review_workspace, None))
        if slot.desktop != 1:
            choices.append((f"Remove desktop {slot.desktop}…", self.review_desktop, None))
        self.panel(
            f"Desktop {slot.desktop}  ·  Workspace {slot.local}",
            "Desktop 1 is always available." if slot.desktop == 1 else "",
            choices,
        )

    def review_window(self):
        self.confirm_window(self.close_target)

    def review_selected(self):
        self.confirm_window(self.owner.current_window())

    def confirm_window(self, win):
        slot = self.owner.current_slot()
        if self.owner.args.dummy or not win or win not in slot.windows or self.busy:
            return
        job = partial(actions.close_window, slot.workspace.con_id, win.con_id)
        name = " ".join((win.title or win.app_id).split())
        self.panel(
            "Close this window?",
            f"{name[:100]}\nUnsaved changes may be lost.",
            [("Close window", partial(self.run, job), "danger")],
        )

    def review_workspace(self):
        self.review_group(False)

    def review_desktop(self):
        self.review_group(True)

    def review_group(self, desktop):
        owner = self.owner
        slot = owner.current_slot()
        if self.busy or owner.args.dummy or not slot or slot.is_add:
            return
        try:
            plan = actions.plan(
                owner.workspaces, owner.reserved, slot.desktop, None if desktop else slot.num
            )
        except actions.ActionError as exc:
            self.panel("Cannot remove this item", str(exc), [])
            return
        subject = f"desktop {slot.desktop}" if desktop else f"workspace {slot.local}"
        title = f"Remove {subject}?"
        count = len(plan.windows)
        where = "\n".join(
            (f"{r.output}  →  " if len(plan.routes) > 1 else "") + r.label for r in plan.routes
        )
        choices = []
        if count:
            scope = f" · {len(plan.sources)} workspaces" if len(plan.sources) > 1 else ""
            text = f"{count_text(count)}{scope}\nKeep open and move to\n{where}"
            choices.append(
                ("Move and remove", partial(self.run, partial(actions.remove, plan)), "primary")
            )
            choices.append(
                (
                    f"Close {count_text(count)} instead…",
                    partial(self.confirm_group, plan, subject),
                    "danger",
                )
            )
        else:
            text = "No windows are open."
            if where:
                text += f" Switch to\n{where}"
            choices.append(
                (f"Remove {subject}", partial(self.run, partial(actions.remove, plan)), "primary")
            )
        self.panel(title, text, choices)

    def confirm_group(self, plan, subject):
        count = count_text(len(plan.windows))
        job = partial(actions.remove, plan, close=True)
        self.panel(
            f"Close {count} and remove {subject}?",
            "Unsaved changes may be lost. If an app stays open, removal stops.",
            [(f"Close {count}", partial(self.run, job), "danger")],
        )

    def run(self, job):
        if self.busy:
            return
        self.busy = True
        self.review.hide()
        self.update()
        self.notice("Updating…")

        def worker():
            live = None
            message = "Could not refresh the layout. Reopen the overview to check."
            try:
                try:
                    message, live = job()
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                    live = actions.snapshot()
                    message = str(exc) or "Sway did not complete the action."
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                message = "Sway is unavailable. Reopen the overview to check."
            finally:
                GLib.idle_add(self.finished, live, message)

        threading.Thread(target=worker, daemon=True).start()

    def finished(self, live, message):
        self.busy = False
        if self.owner.get_visible():
            if live is not None:
                self.owner.refresh_after_action(live)
            self.cancel()
            self.notice(message)
        return GLib.SOURCE_REMOVE
