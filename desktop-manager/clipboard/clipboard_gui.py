#!/usr/bin/env python3
"""GTK side of clipboard-popup. Imported only by the daemon process so the
toggle/capture CLI paths never pay the GTK import cost."""

import os
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

import cairo
import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
gi.require_version("Pango", "1.0")

from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, GtkLayerShell, Pango  # noqa: E402

import clipboard_popup  # noqa: E402
from clipboard_popup import (  # noqa: E402
    FOCUS_RESTORE_DELAY_MS,
    IMAGE_PREVIEW_MAX_HEIGHT,
    PAGE_SIZE,
    POPUP_DEFAULT_HEIGHT,
    POPUP_EDGE_GAP,
    POPUP_VERTICAL_FRACTION,
    POPUP_WIDTH,
    POSITION_FALLBACK_MS,
    ClipboardBackend,
    ClipEntry,
    HistoryStore,
    focused_window_info,
    format_timestamp,
    is_terminal_app,
    log,
    socket_path,
    state_dir,
    text_preview,
    visibility_path,
)

class EntryButton(Gtk.Button):
    def __init__(self, entry: ClipEntry, store: HistoryStore, on_activate, on_delete) -> None:
        super().__init__()
        self.entry = entry
        self.store = store
        self.on_activate = on_activate
        self.on_delete = on_delete
        self.search_text = (entry.text or "").lower()
        self.deleted = False
        self.set_relief(Gtk.ReliefStyle.NONE)
        self.get_style_context().add_class("entry-button")
        # Buttons must select scroll events or the wheel dies over them
        # instead of reaching the scrolled list.
        self.add_events(Gdk.EventMask.SCROLL_MASK | Gdk.EventMask.SMOOTH_SCROLL_MASK)
        self.connect("clicked", self._clicked)
        self.add(self._build())

    def _build(self) -> Gtk.Widget:
        overlay = Gtk.Overlay()
        wrapper = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        wrapper.set_margin_top(5)
        wrapper.set_margin_bottom(4)
        wrapper.set_margin_start(8)
        wrapper.set_margin_end(8)

        content = self._content_widget()
        if isinstance(content, Gtk.Label):
            content.set_margin_end(22)
        wrapper.pack_start(content, True, True, 0)

        self.meta_label = Gtk.Label(xalign=1)
        self.meta_label.get_style_context().add_class("entry-meta")
        self.meta_label.set_halign(Gtk.Align.END)
        self.meta_label.set_text(format_timestamp(self.entry.created_at))
        wrapper.pack_end(self.meta_label, False, False, 0)

        overlay.add(wrapper)
        self.delete_button = Gtk.Button()
        self.delete_button.set_relief(Gtk.ReliefStyle.NONE)
        self.delete_button.set_focus_on_click(False)
        self.delete_button.set_tooltip_text("Delete")
        self.delete_button.set_size_request(20, 20)
        self.delete_button.set_halign(Gtk.Align.END)
        self.delete_button.set_valign(Gtk.Align.START)
        self.delete_button.set_margin_top(3)
        self.delete_button.set_margin_end(3)
        self.delete_button.get_style_context().add_class("entry-delete")
        self.delete_button.add(Gtk.Image.new_from_icon_name("user-trash-symbolic", Gtk.IconSize.MENU))
        self.delete_button.connect("clicked", self._delete_clicked)
        overlay.add_overlay(self.delete_button)
        return overlay

    def refresh_meta(self) -> None:
        self.meta_label.set_text(format_timestamp(self.entry.created_at))

    def delete_contains_point(self, widget: Gtk.Widget, x: float, y: float) -> bool:
        coords = self.delete_button.translate_coordinates(widget, 0, 0)
        if coords is None:
            return False
        bx, by = coords
        alloc = self.delete_button.get_allocation()
        return bx <= x <= bx + alloc.width and by <= y <= by + alloc.height

    def _content_widget(self) -> Gtk.Widget:
        if self.entry.kind != "image":
            label = Gtk.Label(xalign=0, yalign=0)
            label.get_style_context().add_class("entry-text")
            label.set_text(text_preview(self.entry.text or "", 220))
            label.set_line_wrap(True)
            label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
            label.set_lines(3)
            label.set_max_width_chars(32)
            return label

        image_path = self.store.resolve_image_path(self.entry)
        if not image_path or not image_path.exists():
            label = Gtk.Label(xalign=0)
            label.get_style_context().add_class("entry-text")
            label.set_text("Image")
            return label

        try:
            pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                str(image_path),
                POPUP_WIDTH - 24,
                IMAGE_PREVIEW_MAX_HEIGHT,
                True,
            )
        except GLib.GError:
            label = Gtk.Label(xalign=0)
            label.get_style_context().add_class("entry-text")
            label.set_text("Image (corrupt)")
            return label
        image = Gtk.Image.new_from_pixbuf(pixbuf)
        image.set_halign(Gtk.Align.START)
        return image

    def _clicked(self, *_args) -> None:
        if self.deleted:
            return
        self.on_activate(self.entry)

    def _delete_clicked(self, *_args) -> None:
        self.deleted = True
        self.on_delete(self.entry)


class PopupWindow(Gtk.Window):
    def __init__(self, store: HistoryStore, backend: ClipboardBackend) -> None:
        super().__init__(title="Clipboard")
        self.store = store
        self.backend = backend
        self.search_term = ""
        self.logical_visible = False
        self.popup_width = POPUP_WIDTH
        self.popup_height = POPUP_DEFAULT_HEIGHT
        self.frame_pos: Optional[tuple[int, int]] = None
        self.awaiting_position = False
        self.target_window: Optional[tuple[int, str]] = None
        self.built_version = -1
        self.entry_buttons: list[EntryButton] = []
        self.page = 0
        self._target_token = 0
        self._show_started = 0.0
        self._pending_first_frame = False
        self._pending_placed_frame = False

        self.set_decorated(False)
        self.set_app_paintable(True)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.ENTER_NOTIFY_MASK
            | Gdk.EventMask.LEAVE_NOTIFY_MASK
            | Gdk.EventMask.SCROLL_MASK
            | Gdk.EventMask.SMOOTH_SCROLL_MASK
        )
        self.connect("key-press-event", self._on_key_press)
        self.connect("map-event", self._on_map)
        self.connect_after("draw", self._on_draw_after)
        self.connect("enter-notify-event", self._on_pointer_event)
        self.connect("motion-notify-event", self._on_pointer_event)
        self.connect("button-press-event", self._on_button_press)
        self.connect("scroll-event", self._on_window_scroll)
        self.connect("focus-in-event", lambda *_: log("keyboard focus in") or False)
        self.connect("focus-out-event", lambda *_: log("keyboard focus out") or False)
        self.connect("leave-notify-event", lambda *_: log("pointer left surface") or False)

        # The surface spans the whole focused output as a transparent overlay.
        # That is what makes the cursor position knowable on Wayland (the
        # pointer-enter event carries it) and lets clicks outside the frame
        # close the popup.
        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_namespace(self, "clipboard-popup")
        # OVERLAY rather than TOP: sway draws fullscreen windows above the
        # TOP layer, which would silently steal the popup's pointer input.
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.EXCLUSIVE)
        for edge in (
            GtkLayerShell.Edge.LEFT,
            GtkLayerShell.Edge.RIGHT,
            GtkLayerShell.Edge.TOP,
            GtkLayerShell.Edge.BOTTOM,
        ):
            GtkLayerShell.set_anchor(self, edge, True)

        self.add(self._build())
        self._install_css()
        self.hide()

    def _build(self) -> Gtk.Widget:
        self.canvas = Gtk.Fixed()
        self.frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        outer = self.frame
        outer.get_style_context().add_class("window-shell")
        outer.set_size_request(POPUP_WIDTH, POPUP_DEFAULT_HEIGHT)

        self.scroller = Gtk.ScrolledWindow()
        self.scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroller.set_propagate_natural_height(False)
        self.scroller.set_min_content_height(0)
        self.scroller.set_max_content_height(POPUP_DEFAULT_HEIGHT - 44)

        # The scroller holds entries, the empty-state label, and the page bar.
        # Only list_box is rebuilt when history changes; the page bar lives at
        # the bottom so it is reached by scrolling past the last entry.
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        content.pack_start(self.list_box, False, False, 0)

        self.empty_label = Gtk.Label(xalign=0.5, yalign=0.5)
        self.empty_label.get_style_context().add_class("empty-state")
        self.empty_label.set_text("No clipboard items")
        self.empty_label.set_margin_top(48)
        self.empty_label.set_margin_bottom(48)
        content.pack_start(self.empty_label, True, True, 0)

        self.page_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.prev_button = Gtk.Button(label="‹ Prev")
        self.prev_button.get_style_context().add_class("page-button")
        self.prev_button.connect("clicked", lambda *_: self._change_page(-1))
        self.page_label = Gtk.Label()
        self.page_label.get_style_context().add_class("entry-meta")
        self.next_button = Gtk.Button(label="Next ›")
        self.next_button.get_style_context().add_class("page-button")
        self.next_button.connect("clicked", lambda *_: self._change_page(1))
        self.page_bar.pack_start(self.prev_button, True, True, 0)
        self.page_bar.set_center_widget(self.page_label)
        self.page_bar.pack_end(self.next_button, True, True, 0)
        content.pack_end(self.page_bar, False, False, 0)

        self.scroller.add(content)
        outer.pack_start(self.scroller, True, True, 0)

        self.search = Gtk.SearchEntry()
        self.search.set_placeholder_text("Search clipboard")
        self.search.connect("search-changed", self._on_search_changed)
        self.search.connect("key-press-event", self._on_key_press)
        outer.pack_end(self.search, False, False, 0)

        self.canvas.put(self.frame, -POPUP_WIDTH * 2, 0)
        return self.canvas

    def _install_css(self) -> None:
        css = b"""
        window { background: transparent; }
        .window-shell {
            background: #171717;
            border: 1px solid #343434;
            border-radius: 8px;
            padding: 4px;
        }
        .entry-button {
            background: #222222;
            border: 1px solid #363636;
            border-radius: 8px;
            padding: 0;
            min-height: 0;
        }
        .entry-button:hover {
            background: #2b2b2b;
        }
        .entry-delete {
            background: transparent;
            border: none;
            border-radius: 5px;
            color: #cfcfcf;
            min-height: 20px;
            min-width: 20px;
            padding: 0;
        }
        .entry-delete:hover {
            background: #453030;
            color: #ffb4a8;
        }
        .entry-text {
            color: #f5f5f5;
            font: 12px "Adwaita Sans";
        }
        .entry-meta {
            color: #b3b3b3;
            font: 7px "Adwaita Sans";
        }
        .empty-state {
            color: #b3b3b3;
            font: 12px "Adwaita Sans";
        }
        .page-button {
            background: #222222;
            border: 1px solid #363636;
            border-radius: 8px;
            color: #f5f5f5;
            font: 11px "Adwaita Sans";
            padding: 2px 6px;
            min-height: 0;
        }
        .page-button:hover {
            background: #2b2b2b;
        }
        .page-button:disabled {
            color: #5a5a5a;
        }
        entry {
            background: #202020;
            color: #efefef;
            border: 1px solid #383838;
            border-radius: 6px;
            font: 12px "Adwaita Sans";
            min-height: 20px;
            padding: 2px 6px;
        }
        """
        provider = Gtk.CssProvider()
        provider.load_from_data(css)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def _on_draw_after(self, _widget, _cr) -> bool:
        # Perf-test landmarks. first-frame = overlay painted after the show
        # request; frame-visible = the frame box itself painted at its final
        # position, i.e. the popup is actually on screen for the user.
        if self._pending_first_frame:
            self._pending_first_frame = False
            log(
                "popup first-frame "
                f"+{(time.monotonic() - self._show_started) * 1000:.1f}ms after show request"
            )
            # The commit carrying the restored input region is now in flight;
            # jiggle the cursor so the pointer-enter (and with it the cursor
            # position) arrives right away instead of at the 60ms retry.
            if self.awaiting_position:
                GLib.timeout_add(5, self._nudge_pointer_hard, True)
        elif self._pending_placed_frame and self.frame_pos is not None:
            self._pending_placed_frame = False
            log(
                "popup frame-visible "
                f"+{(time.monotonic() - self._show_started) * 1000:.1f}ms after show request"
            )
        return False

    def _set_inert(self, inert: bool) -> None:
        # The surface stays mapped while logically hidden: unmapping and
        # remapping costs a compositor configure round trip with occasional
        # ~90ms outliers. An empty input region plus no keyboard grab makes
        # the transparent overlay completely inert instead.
        gdk_window = self.get_window()
        if inert:
            GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.NONE)
            if gdk_window is not None:
                gdk_window.input_shape_combine_region(cairo.Region(), 0, 0)
        else:
            GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.EXCLUSIVE)
            if gdk_window is not None:
                full = cairo.Region(cairo.RectangleInt(0, 0, 1 << 15, 1 << 15))
                gdk_window.input_shape_combine_region(full, 0, 0)

    def _on_map(self, *_args):
        log(f"popup map-event +{(time.monotonic() - self._show_started) * 1000:.1f}ms")
        if not self.logical_visible:
            # Warm-up map at daemon start: stay mapped but inert.
            self._set_inert(True)
            return False
        GLib.idle_add(self.search.grab_focus)
        # Sway only sends pointer-enter to a freshly mapped surface once the
        # cursor moves; jiggle it immediately so the enter event (and with it
        # the cursor position) arrives even when the mouse is stationary. The
        # retry covers the surface not being mapped compositor-side yet.
        self._nudge_pointer_hard()
        GLib.timeout_add(60, self._nudge_pointer_hard)
        return False

    def _nudge_pointer_hard(self, force: bool = False) -> bool:
        # A +1/-1 jiggle produces real motion events, which GDK needs to
        # route wheel and click events correctly while the mouse is still.
        # Raw sway IPC, not swaymsg: spawning a process costs tens of ms when
        # the system is cold, which alone can blow the popup's latency budget.
        if force or self.awaiting_position:
            self._sway_command("seat seat0 cursor move 1 0; seat seat0 cursor move -1 0")
        return False

    def _sway_command(self, command: str) -> None:
        sock = os.environ.get("SWAYSOCK")
        if not sock:
            return
        try:
            client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            client.settimeout(0.5)
            client.connect(sock)
            payload = command.encode("utf-8")
            header = b"i3-ipc" + len(payload).to_bytes(4, "little") + (0).to_bytes(4, "little")
            client.sendall(header + payload)
            # Read the reply: closing early races sway's command processing
            # and the command can be dropped entirely.
            client.recv(4096)
            client.close()
        except OSError:
            pass

    def _on_key_press(self, _widget, event):
        if event.keyval == Gdk.KEY_Escape:
            log("popup escape")
            self.hide_popup("escape")
            return True
        return False

    def _on_pointer_event(self, _widget, event):
        if self.awaiting_position:
            self.awaiting_position = False
            self._place_frame(int(event.x_root), int(event.y_root))
        return False

    def _on_window_scroll(self, _widget, event):
        # Wheel events that miss the list (frame border, search box, the
        # transparent overlay) still scroll it, so scrolling never depends
        # on which exact pixel the cursor sits on.
        adjustment = self.scroller.get_vadjustment()
        step = adjustment.get_step_increment() or 40.0
        delta = 0.0
        if event.direction == Gdk.ScrollDirection.SMOOTH:
            delta = event.delta_y * step
        elif event.direction == Gdk.ScrollDirection.UP:
            delta = -step
        elif event.direction == Gdk.ScrollDirection.DOWN:
            delta = step
        if delta:
            adjustment.set_value(adjustment.get_value() + delta)
        return True

    def _on_button_press(self, _widget, event):
        if self.frame_pos is None:
            return False
        fx, fy = self.frame_pos
        inside = (
            fx <= event.x_root <= fx + self.popup_width
            and fy <= event.y_root <= fy + self.popup_height
        )
        if not inside:
            self.hide_popup("click outside")
            return True
        # Fallback activation: GTK can mis-route the first press on a freshly
        # realized widget tree, in which case the press bubbles up here
        # unhandled. Hit-test it against the entries so one click always works.
        for button in self.entry_buttons:
            if not button.get_visible():
                continue
            coords = button.translate_coordinates(self, 0, 0)
            if coords is None:
                continue
            bx, by = coords
            alloc = button.get_allocation()
            if bx <= event.x_root <= bx + alloc.width and by <= event.y_root <= by + alloc.height:
                if button.delete_contains_point(self, event.x_root, event.y_root):
                    log("fallback click delete")
                    self._delete_entry(button.entry)
                    return True
                log("fallback click activation")
                self._activate_entry(button.entry)
                return True
        return False

    def _on_search_changed(self, *_args) -> None:
        # No debounce: filtering only flips visibility on already-built
        # widgets, so it is cheap enough to run on every keystroke.
        self.search_term = self.search.get_text().strip().lower()
        self.page = 0
        self._apply_filter()
        self.scroller.get_vadjustment().set_value(0)

    def refresh(self) -> None:
        # Widgets are keyed by entry_id and reused across history versions:
        # a copy inserts one new widget, a delete removes one, everything else
        # (image previews included) is untouched. A full rebuild costs ~300ms
        # on a 200-entry history, which is exactly the "first open after a
        # copy" lag if paid in the show path. Searching never rebuilds, it
        # only toggles visibility.
        if self.built_version == self.store.version:
            for button in self.entry_buttons:
                button.refresh_meta()
            self._apply_filter()
            return

        started = time.monotonic()
        existing = {button.entry.entry_id: button for button in self.entry_buttons}
        entries = self.store.all()
        wanted = {entry.entry_id for entry in entries}

        for entry_id, button in existing.items():
            if entry_id not in wanted:
                self.list_box.remove(button)

        created = 0
        buttons = []
        for index, entry in enumerate(entries):
            button = existing.get(entry.entry_id)
            if button is None:
                button = EntryButton(entry, self.store, self._activate_entry, self._delete_entry)
                self.list_box.pack_start(button, False, False, 0)
                created += 1
            else:
                button.refresh_meta()
            self.list_box.reorder_child(button, index)
            buttons.append(button)

        self.entry_buttons = buttons
        self.list_box.show_all()
        self.built_version = self.store.version
        log(
            f"refreshed {len(buttons)} entries ({created} new) "
            f"in {(time.monotonic() - started) * 1000:.1f}ms"
        )
        self._apply_filter()

    def _apply_filter(self) -> None:
        # Pagination rides on the same visibility toggling as search: the
        # filtered matches are windowed to PAGE_SIZE per page, so no widgets
        # are ever rebuilt when paging or filtering.
        started = time.monotonic()
        term = self.search_term
        matches = []
        for button in self.entry_buttons:
            if term:
                match = button.entry.kind != "image" and term in button.search_text
            else:
                match = True
            if match:
                matches.append(button)

        total_pages = max(1, -(-len(matches) // PAGE_SIZE))
        self.page = max(0, min(self.page, total_pages - 1))
        start = self.page * PAGE_SIZE
        page_buttons = set(matches[start : start + PAGE_SIZE])
        for button in self.entry_buttons:
            visible = button in page_buttons
            button.set_no_show_all(not visible)
            button.set_visible(visible)

        show_empty = not matches
        self.empty_label.set_no_show_all(not show_empty)
        self.empty_label.set_visible(show_empty)

        show_bar = total_pages > 1
        self.page_bar.set_no_show_all(not show_bar)
        self.page_bar.set_visible(show_bar)
        if show_bar:
            self.page_bar.show_all()
            self.page_label.set_text(f"Page {self.page + 1} / {total_pages}")
            self.prev_button.set_sensitive(self.page > 0)
            self.next_button.set_sensitive(self.page < total_pages - 1)
        if term:
            log(
                f"filter '{term}' matched {len(matches)} "
                f"page {self.page + 1}/{total_pages} in {(time.monotonic() - started) * 1000:.2f}ms"
            )

    def _change_page(self, delta: int) -> None:
        self.page += delta
        self._apply_filter()
        self.scroller.get_vadjustment().set_value(0)
        log(f"page changed to {self.page + 1}")

    def _activate_entry(self, entry: ClipEntry) -> None:
        log(f"entry activated kind={entry.kind} sha={entry.sha256[:12]}")
        self.backend.restore(entry, self.store)
        target = self.target_window
        self.hide_popup("entry activated")
        GLib.timeout_add(FOCUS_RESTORE_DELAY_MS, self._paste_into_target, entry.kind, target)

    def _delete_entry(self, entry: ClipEntry) -> None:
        log(f"entry delete requested kind={entry.kind} sha={entry.sha256[:12]}")
        if self.store.delete(entry.entry_id):
            self.refresh()

    def _paste_into_target(self, kind: str, target: Optional[tuple[int, str]]) -> bool:
        con_id, app = target if target else (None, "")
        if con_id is not None:
            subprocess.run(
                ["swaymsg", f"[con_id={con_id}] focus"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            log(f"refocused target con_id={con_id} app={app}")
        # swaymsg blocks until sway has applied the focus change, so the
        # keystroke can be injected immediately afterwards.
        paste_cmd = self.backend.paste_command(kind, is_terminal_app(app))
        if paste_cmd:
            subprocess.Popen(paste_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return False

    def _place_frame(self, x: int, y: int) -> None:
        total_w = self.get_allocated_width()
        total_h = self.get_allocated_height()
        width = min(POPUP_WIDTH, max(160, total_w - POPUP_EDGE_GAP * 2))
        height = max(
            160,
            min(total_h // POPUP_VERTICAL_FRACTION, total_h - POPUP_EDGE_GAP * 2),
        )
        self.popup_width = width
        self.popup_height = height
        scroller_height = max(80, height - 44)
        self.frame.set_size_request(width, height)
        self.scroller.set_max_content_height(scroller_height)
        self.scroller.set_size_request(-1, scroller_height)

        # A corner of the box sits exactly on the cursor: down-right of the
        # cursor by default, flipping left/up only when the box would not fit.
        place_left = x + width > total_w
        place_down = y + height <= total_h

        target_x = x - width if place_left else x
        target_y = y if place_down else y - height
        target_x = max(0, min(target_x, total_w - width))
        target_y = max(0, min(target_y, total_h - height))

        self.frame_pos = (target_x, target_y)
        # No appear animation: the frame lands at full opacity in its final
        # spot the same frame the cursor position is known.
        self.canvas.move(self.frame, target_x, target_y)
        self.frame.set_opacity(1)
        self._pending_placed_frame = True
        gdk_window = self.get_window()
        if gdk_window is not None:
            self.queue_draw()
            gdk_window.process_updates(True)
        GLib.timeout_add(30, self._nudge_pointer_hard, True)
        log(
            "position "
            f"pointer={x},{y} overlay={total_w}x{total_h} "
            f"size={width}x{height} target={target_x},{target_y}"
        )

    def _fallback_position(self) -> bool:
        if self.awaiting_position and self.logical_visible:
            self.awaiting_position = False
            log("position fallback: no pointer event, centering")
            self._place_frame(self.get_allocated_width() // 2, self.get_allocated_height() // 2)
        return False

    def hide_popup(self, reason: str = "requested") -> None:
        if self.get_mapped():
            self._set_inert(True)
            self.frame.set_opacity(0)
            self.canvas.move(self.frame, -POPUP_WIDTH * 2, 0)
            # Widget-level hide (surface stays mapped) so the widgets stop
            # reporting as showing to accessibility/UI tests while parked.
            self.frame.hide()
        else:
            self.hide()
        self.logical_visible = False
        self.awaiting_position = False
        self._pending_first_frame = False
        self._pending_placed_frame = False
        if self.page != 0:
            self.page = 0
            self._apply_filter()
        visibility_path().write_text("hidden")
        log(f"popup hidden reason={reason}")

    def show_popup(self) -> None:
        self._show_started = time.monotonic()
        self._pending_first_frame = True
        log("popup show requested")
        # focused_window_info shells out to `swaymsg -t get_tree`, which costs
        # tens of ms. The result is only needed at paste time (after a human
        # click), so fetch it off the show path.
        self.target_window = None
        self._target_token += 1
        threading.Thread(
            target=self._fetch_target_window, args=(self._target_token,), daemon=True
        ).start()
        if self.search.get_text():
            self.search.set_text("")
        self.page = 0
        self.refresh()
        self.scroller.get_vadjustment().set_value(0)
        self.frame_pos = None
        self.awaiting_position = True
        self.frame.set_opacity(0)
        self.canvas.move(self.frame, -POPUP_WIDTH * 2, 0)
        self.logical_visible = True
        if self.get_mapped():
            # Persistent surface: restore input + keyboard and provoke the
            # pointer-enter event; no map/configure round trip needed.
            self._set_inert(False)
            self.show_all()
            # After the output has been idle a while the frame clock can sit
            # frozen on a stale frame callback for ~300ms. Painting outside
            # the frame clock commits the restored input region immediately.
            gdk_window = self.get_window()
            if gdk_window is not None:
                self.queue_draw()
                gdk_window.process_updates(True)
            self._nudge_pointer_hard(True)
            # Retry ladder: a jiggle can race the compositor applying the
            # restored input region (notably right after a quick open/close),
            # and a lost jiggle means waiting for the position fallback.
            for delay in (20, 40, 60):
                GLib.timeout_add(delay, self._nudge_pointer_hard)
        else:
            self.show_all()
            self.present()
        visibility_path().write_text("visible")
        log(f"popup shown +{(time.monotonic() - self._show_started) * 1000:.1f}ms")
        GLib.idle_add(self.search.grab_focus)
        GLib.timeout_add(POSITION_FALLBACK_MS, self._fallback_position)
        GLib.timeout_add(250, self._log_focus_state)

    def _fetch_target_window(self, token: int) -> None:
        info = focused_window_info()

        def apply() -> bool:
            if token == self._target_token:
                self.target_window = info
            return False

        GLib.idle_add(apply)

    def _log_focus_state(self) -> bool:
        log(
            "focus probe: "
            f"toplevel={self.has_toplevel_focus()} search={self.search.is_focus()} "
            f"visible={self.logical_visible}"
        )
        return False

    def warm_up(self) -> None:
        # The first map of a GTK window pays surface creation, CSS/font setup
        # and the first allocation of the whole widget tree (~75ms measured).
        # Map once at daemon start — transparent overlay, frame parked
        # off-canvas at opacity 0, keyboard grab disabled — and stay mapped
        # forever: _on_map flips the surface inert, and show/hide only toggle
        # the input region, keyboard grab, and frame placement.
        if self.logical_visible:
            return
        log("warm-up map")
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.NONE)
        # Paint the frame on-canvas at imperceptible opacity: the commit needs
        # real visible damage or sway never renders it, never sends the frame
        # callback, and the frame clock stays frozen — which would stall the
        # first real open by hundreds of ms.
        self.frame.set_opacity(0.02)
        self.canvas.move(self.frame, 0, 0)
        self.show_all()

        def park() -> bool:
            if not self.logical_visible:
                self.frame.set_opacity(0)
                self.canvas.move(self.frame, -POPUP_WIDTH * 2, 0)
                self.frame.hide()
            log("warm-up done")
            return False

        GLib.timeout_add(150, park)

    def toggle(self) -> None:
        log(f"popup toggle visible={self.logical_visible}")
        if self.logical_visible:
            self.hide_popup("toggle")
            return
        self.show_popup()

    def is_popup_visible(self) -> bool:
        return self.logical_visible


class ControlServer:
    def __init__(self, sock_path: Path, on_command) -> None:
        self.sock_path = sock_path
        self.on_command = on_command
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def start(self) -> None:
        self.sock_path.parent.mkdir(parents=True, exist_ok=True)
        if self.sock_path.exists():
            self.sock_path.unlink()
        self.thread.start()

    def _serve(self) -> None:
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(self.sock_path))
        server.listen(8)
        log(f"control server listening at {self.sock_path}")
        while True:
            conn, _addr = server.accept()
            with conn:
                data = conn.recv(4096).decode("utf-8").strip()
                if data:
                    if data == "ping":
                        conn.sendall(b"ok\n")
                        continue
                    if data == "status":
                        status = "hidden"
                        try:
                            status = visibility_path().read_text().strip() or status
                        except OSError:
                            pass
                        conn.sendall((status + "\n").encode("utf-8"))
                        continue
                    log(f"control command {data}")
                    GLib.idle_add(self.on_command, data)
                    conn.sendall(b"ok\n")


class ClipboardApp:
    def __init__(self) -> None:
        self.store = HistoryStore(state_dir())
        self.backend = ClipboardBackend(Path(clipboard_popup.__file__).resolve())
        self.window = PopupWindow(self.store, self.backend)
        self.control = ControlServer(socket_path(), self._handle_command)
        self.watch_process: Optional[subprocess.Popen] = None

    def start(self) -> None:
        log("daemon starting")
        self.control.start()
        self.watch_process = self.backend.start_watch()
        self.backend.capture_current(self.store)
        visibility_path().write_text("hidden")
        # Pre-build the entry widgets so the first open reuses a warm,
        # already-constructed tree just like every later open, then map once
        # invisibly to pay the first-map GTK costs up front.
        GLib.idle_add(self.window.refresh)
        GLib.idle_add(self.window.warm_up)
        log("daemon entering gtk main")
        Gtk.main()

    def _handle_command(self, command: str) -> bool:
        if command == "ping":
            return False
        if command == "toggle":
            self.window.toggle()
        elif command == "capture":
            changed = self.backend.capture_current(self.store)
            if changed:
                # Refresh even while hidden: paying the (now incremental)
                # widget update at capture time keeps the tree warm so the
                # next open never rebuilds anything.
                self.window.refresh()
        return False
