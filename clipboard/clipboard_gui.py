#!/usr/bin/env python3
"""GTK side of clipboard-popup. Imported only by the daemon process so the
toggle/capture CLI paths never pay the GTK import cost."""

import socket
import subprocess
import threading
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
    SEARCH_DEBOUNCE_MS,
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
    def __init__(self, entry: ClipEntry, store: HistoryStore, on_activate) -> None:
        super().__init__()
        self.entry = entry
        self.store = store
        self.on_activate = on_activate
        self.set_relief(Gtk.ReliefStyle.NONE)
        self.get_style_context().add_class("entry-button")
        # Buttons must select scroll events or the wheel dies over them
        # instead of reaching the scrolled list.
        self.add_events(Gdk.EventMask.SCROLL_MASK | Gdk.EventMask.SMOOTH_SCROLL_MASK)
        self.connect("clicked", self._clicked)
        self.add(self._build())

    def _build(self) -> Gtk.Widget:
        wrapper = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        wrapper.set_margin_top(5)
        wrapper.set_margin_bottom(4)
        wrapper.set_margin_start(8)
        wrapper.set_margin_end(8)

        wrapper.pack_start(self._content_widget(), True, True, 0)

        self.meta_label = Gtk.Label(xalign=1)
        self.meta_label.get_style_context().add_class("entry-meta")
        self.meta_label.set_halign(Gtk.Align.END)
        self.meta_label.set_text(format_timestamp(self.entry.created_at))
        wrapper.pack_end(self.meta_label, False, False, 0)
        return wrapper

    def refresh_meta(self) -> None:
        self.meta_label.set_text(format_timestamp(self.entry.created_at))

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
            POPUP_WIDTH - 24,
            IMAGE_PREVIEW_MAX_HEIGHT,
            True,
        )
        image = Gtk.Image.new_from_pixbuf(pixbuf)
        image.set_halign(Gtk.Align.START)
        return image

    def _clicked(self, *_args) -> None:
        self.on_activate(self.entry)


class PopupWindow(Gtk.Window):
    def __init__(self, store: HistoryStore, backend: ClipboardBackend) -> None:
        super().__init__(title="Clipboard")
        self.store = store
        self.backend = backend
        self.search_term = ""
        self.search_timer = 0
        self.logical_visible = False
        self.popup_width = POPUP_WIDTH
        self.popup_height = POPUP_DEFAULT_HEIGHT
        self.frame_pos: Optional[tuple[int, int]] = None
        self.awaiting_position = False
        self.target_window: Optional[tuple[int, str]] = None
        self.built_version = -1
        self.built_search: Optional[str] = None
        self.entry_buttons: list[EntryButton] = []

        self.set_decorated(False)
        self.set_app_paintable(True)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.ENTER_NOTIFY_MASK
        )
        self.connect("key-press-event", self._on_key_press)
        self.connect("map-event", self._on_map)
        self.connect("enter-notify-event", self._on_pointer_event)
        self.connect("motion-notify-event", self._on_pointer_event)
        self.connect("button-press-event", self._on_button_press)

        # The surface spans the whole focused output as a transparent overlay.
        # That is what makes the cursor position knowable on Wayland (the
        # pointer-enter event carries it) and lets clicks outside the frame
        # close the popup.
        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_namespace(self, "clipboard-popup")
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.TOP)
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

        self.list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.scroller.add(self.list_box)
        outer.pack_start(self.scroller, True, True, 0)

        self.search = Gtk.SearchEntry()
        self.search.set_placeholder_text("Search clipboard")
        self.search.connect("search-changed", self._queue_search)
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
        return False

    def _queue_search(self, *_args) -> None:
        if self.search_timer:
            GLib.source_remove(self.search_timer)
        self.search_timer = GLib.timeout_add(SEARCH_DEBOUNCE_MS, self._apply_search)

    def _apply_search(self) -> bool:
        self.search_timer = 0
        self.search_term = self.search.get_text().strip().lower()
        self.refresh()
        return False

    def refresh(self) -> None:
        # Rebuilding loads every image preview from disk; skip it when
        # neither the history nor the search term changed since last build.
        if self.built_version == self.store.version and self.built_search == self.search_term:
            for button in self.entry_buttons:
                button.refresh_meta()
            return

        for child in self.list_box.get_children():
            self.list_box.remove(child)
        self.entry_buttons = []

        entries = self.store.all()
        if self.search_term:
            entries = [
                entry for entry in entries
                if entry.kind != "image" and self.search_term in (entry.text or "").lower()
            ]

        for entry in entries:
            button = EntryButton(entry, self.store, self._activate_entry)
            self.entry_buttons.append(button)
            self.list_box.pack_start(button, False, False, 0)

        if not entries:
            empty = Gtk.Label(xalign=0.5, yalign=0.5)
            empty.get_style_context().add_class("empty-state")
            empty.set_text("No clipboard items")
            empty.set_margin_top(48)
            empty.set_margin_bottom(48)
            self.list_box.pack_start(empty, True, True, 0)

        self.list_box.show_all()
        self.built_version = self.store.version
        self.built_search = self.search_term

    def _activate_entry(self, entry: ClipEntry) -> None:
        log(f"entry activated kind={entry.kind} sha={entry.sha256[:12]}")
        self.backend.restore(entry, self.store)
        target = self.target_window
        self.hide_popup("entry activated")
        GLib.timeout_add(FOCUS_RESTORE_DELAY_MS, self._paste_into_target, entry.kind, target)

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
        self.canvas.move(self.frame, target_x, target_y)
        self.frame.set_opacity(1)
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
        self.hide()
        self.logical_visible = False
        self.awaiting_position = False
        visibility_path().write_text("hidden")
        log(f"popup hidden reason={reason}")

    def show_popup(self) -> None:
        log("popup show requested")
        self.target_window = focused_window_info()
        self.refresh()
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
