#!/usr/bin/env python3
"""GTK side of clipboard-popup. Imported only by the daemon process so the
toggle/capture CLI paths never pay the GTK import cost."""

import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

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

APPEAR_ANIMATION_MS = 130
APPEAR_SLIDE_PX = 10
ENTRY_SIDE_MARGIN = 14
CARD_SCROLLBAR_GAP = 6
SCROLLBAR_EDGE_CLEARANCE = 0
FRAME_CHROME = 10  # .window-shell CSS: 1px border + 4px padding per side
ENTRY_BORDER = 2  # .entry-button CSS: 1px border per side
DELETE_CONTENT_CLEARANCE = 28


class EntryButton(Gtk.Button):
    def __init__(
        self,
        entry: ClipEntry,
        store: HistoryStore,
        on_activate,
        on_delete,
        content_width: int,
    ) -> None:
        super().__init__()
        self.entry = entry
        self.store = store
        self.on_activate = on_activate
        self.on_delete = on_delete
        self.content_width = content_width
        self.search_text = (entry.text or "").lower()
        self.deleted = False
        self.set_relief(Gtk.ReliefStyle.NONE)
        # The gap lives on the button, not the wrapper: a margin inside the
        # button would inset the content but leave the card's background and
        # outline flush against the scrollbar trough.
        self.set_margin_end(CARD_SCROLLBAR_GAP)
        self.get_style_context().add_class("entry-button")
        # Buttons must select scroll events or the wheel dies over them
        # instead of reaching the scrolled list.
        self.add_events(Gdk.EventMask.SCROLL_MASK | Gdk.EventMask.SMOOTH_SCROLL_MASK)
        self.connect("clicked", self._clicked)
        self.add(self._build())

    def _build(self) -> Gtk.Widget:
        overlay = Gtk.Overlay()
        wrapper = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        wrapper.set_margin_top(4)
        wrapper.set_margin_bottom(3)
        wrapper.set_margin_start(ENTRY_SIDE_MARGIN)
        wrapper.set_margin_end(ENTRY_SIDE_MARGIN)

        content = self._content_widget()
        if isinstance(content, Gtk.Label):
            content.set_margin_end(DELETE_CONTENT_CLEARANCE)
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

        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
            str(image_path),
            self.content_width,
            IMAGE_PREVIEW_MAX_HEIGHT,
            True,
        )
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
        self.empty_label: Optional[Gtk.Label] = None
        self.appear_tick_id = 0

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
        self.scroller.set_overlay_scrolling(False)
        self.scroller.set_margin_end(SCROLLBAR_EDGE_CLEARANCE)
        self.scroller.set_propagate_natural_height(False)
        self.scroller.set_min_content_height(0)
        self.scroller.set_max_content_height(POPUP_DEFAULT_HEIGHT - 44)

        self.list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.scroller.add(self.list_box)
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
        scrollbar {
            background: transparent;
            border: none;
        }
        scrollbar.vertical {
            min-width: 11px;
            padding-top: 2px;
            padding-bottom: 2px;
        }
        scrollbar slider {
            background: #343434;
            border: none;
            border-radius: 7px;
            box-shadow: inset 0 0 0 1px #555555;
            min-width: 10px;
        }
        scrollbar slider:hover {
            background: #3e3e3e;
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
            padding: 1px;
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

    def _on_map(self, *_args):
        log("popup map-event")
        GLib.idle_add(self.search.grab_focus)
        # Sway only sends pointer-enter to a freshly mapped surface once the
        # cursor moves; nudge it in place so the enter event (and with it the
        # cursor position) arrives even when the mouse is stationary.
        GLib.timeout_add(20, self._nudge_pointer)
        GLib.timeout_add(120, self._nudge_pointer_hard)
        return False

    def _nudge_pointer(self) -> bool:
        if self.awaiting_position:
            subprocess.run(
                ["swaymsg", "seat", "seat0", "cursor", "move", "0", "0"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        return False

    def _nudge_pointer_hard(self, force: bool = False) -> bool:
        # A +1/-1 jiggle produces real motion events, which GDK needs to
        # route wheel and click events correctly while the mouse is still.
        if force or self.awaiting_position:
            for dx in ("1", "-1"):
                subprocess.run(
                    ["swaymsg", "seat", "seat0", "cursor", "move", dx, "0"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
        return False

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
        self._apply_filter()
        self.scroller.get_vadjustment().set_value(0)

    def refresh(self) -> None:
        # Widgets are built once per history version (image previews come
        # from disk); searching never rebuilds, it only toggles visibility.
        if self.built_version == self.store.version:
            for button in self.entry_buttons:
                button.refresh_meta()
            self._apply_filter()
            return

        started = time.monotonic()
        for child in self.list_box.get_children():
            self.list_box.remove(child)
        self.entry_buttons = []

        # Widest an entry's content can be without the button overflowing the
        # viewport: hscrollbar policy is NEVER, so any overflow is silently
        # clipped under the scrollbar (taking the entry outlines with it).
        scrollbar_width = self.scroller.get_vscrollbar().get_preferred_width().natural_width
        content_width = (
            POPUP_WIDTH
            - FRAME_CHROME
            - SCROLLBAR_EDGE_CLEARANCE
            - scrollbar_width
            - CARD_SCROLLBAR_GAP
            - (ENTRY_SIDE_MARGIN * 2)
            - ENTRY_BORDER
        )

        for entry in self.store.all():
            button = EntryButton(
                entry,
                self.store,
                self._activate_entry,
                self._delete_entry,
                content_width,
            )
            self.entry_buttons.append(button)
            self.list_box.pack_start(button, False, False, 0)

        self.empty_label = Gtk.Label(xalign=0.5, yalign=0.5)
        self.empty_label.get_style_context().add_class("empty-state")
        self.empty_label.set_text("No clipboard items")
        self.empty_label.set_margin_top(48)
        self.empty_label.set_margin_bottom(48)
        self.list_box.pack_start(self.empty_label, True, True, 0)

        self.list_box.show_all()
        self.built_version = self.store.version
        log(f"rebuilt {len(self.entry_buttons)} entries in {(time.monotonic() - started) * 1000:.1f}ms")
        self._apply_filter()

    def _apply_filter(self) -> None:
        started = time.monotonic()
        term = self.search_term
        visible = 0
        for button in self.entry_buttons:
            if term:
                match = button.entry.kind != "image" and term in button.search_text
            else:
                match = True
            button.set_no_show_all(not match)
            button.set_visible(match)
            visible += match

        if self.empty_label is not None:
            show_empty = visible == 0
            self.empty_label.set_no_show_all(not show_empty)
            self.empty_label.set_visible(show_empty)
        if term:
            log(f"filter '{term}' matched {visible} in {(time.monotonic() - started) * 1000:.2f}ms")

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
        self._animate_in(target_x, target_y)
        GLib.timeout_add(30, self._nudge_pointer_hard, True)
        log(
            "position "
            f"pointer={x},{y} overlay={total_w}x{total_h} "
            f"size={width}x{height} target={target_x},{target_y}"
        )

    def _animate_in(self, x: int, y: int) -> None:
        # Frame-clock driven fade + short ease-out drift into place. Runs for
        # ~8 frames and never blocks input; the frame's logical position
        # (frame_pos) is final from the start so clicks land correctly.
        if self.appear_tick_id:
            self.frame.remove_tick_callback(self.appear_tick_id)
            self.appear_tick_id = 0
        duration = APPEAR_ANIMATION_MS / 1000.0
        start_time: list[float] = []

        def tick(_widget, clock) -> bool:
            now = clock.get_frame_time() / 1_000_000.0
            if not start_time:
                start_time.append(now)
            progress = min(1.0, (now - start_time[0]) / duration)
            ease = 1.0 - (1.0 - progress) ** 3
            self.canvas.move(self.frame, x, y + round(APPEAR_SLIDE_PX * (1.0 - ease)))
            self.frame.set_opacity(ease)
            if progress >= 1.0:
                self.appear_tick_id = 0
                return False
            return True

        self.appear_tick_id = self.frame.add_tick_callback(tick)

    def _fallback_position(self) -> bool:
        if self.awaiting_position and self.logical_visible:
            self.awaiting_position = False
            log("position fallback: no pointer event, centering")
            self._place_frame(self.get_allocated_width() // 2, self.get_allocated_height() // 2)
        return False

    def hide_popup(self, reason: str = "requested") -> None:
        if self.appear_tick_id:
            self.frame.remove_tick_callback(self.appear_tick_id)
            self.appear_tick_id = 0
        self.hide()
        self.logical_visible = False
        self.awaiting_position = False
        visibility_path().write_text("hidden")
        log(f"popup hidden reason={reason}")

    def show_popup(self) -> None:
        log("popup show requested")
        self.target_window = focused_window_info()
        if self.search.get_text():
            self.search.set_text("")
        self.refresh()
        self.scroller.get_vadjustment().set_value(0)
        self.frame_pos = None
        self.awaiting_position = True
        self.frame.set_opacity(0)
        self.canvas.move(self.frame, -POPUP_WIDTH * 2, 0)
        self.show_all()
        self.present()
        self.logical_visible = True
        visibility_path().write_text("visible")
        log("popup shown")
        GLib.idle_add(self.search.grab_focus)
        GLib.timeout_add(POSITION_FALLBACK_MS, self._fallback_position)
        GLib.timeout_add(250, self._log_focus_state)

    def _log_focus_state(self) -> bool:
        log(
            "focus probe: "
            f"toplevel={self.has_toplevel_focus()} search={self.search.is_focus()} "
            f"visible={self.logical_visible}"
        )
        return False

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
        # already-constructed tree just like every later open.
        GLib.idle_add(self.window.refresh)
        log("daemon entering gtk main")
        Gtk.main()

    def _handle_command(self, command: str) -> bool:
        if command == "ping":
            return False
        if command == "toggle":
            self.window.toggle()
        elif command == "capture":
            changed = self.backend.capture_current(self.store)
            if changed and self.window.is_popup_visible():
                self.window.refresh()
        return False
