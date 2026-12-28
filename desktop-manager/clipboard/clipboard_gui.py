"""GTK side of clipboard-popup. Imported only by the daemon process so the
toggle CLI path never pays the GTK import cost."""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path

import cairo
import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
gi.require_version("Pango", "1.0")

import clipboard_popup
from clipboard_links import GalleryItem, Link, load_links
from clipboard_popup import (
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
    FocusedWindow,
    HistoryStore,
    focused_window_info,
    format_timestamp,
    log,
    socket_path,
    state_dir,
    text_preview,
    visibility_path,
)
from gallery_drag import GalleryDrag, deliver_x11, notify_drop
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, GtkLayerShell, Pango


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


GALLERY_COLUMNS = 3
GALLERY_SPACING = 4
TAB_ROW_HEIGHT = 26
TABS_PER_ROW = 3


def _scroll_delta(adjustment: Gtk.Adjustment, event) -> float:
    step = adjustment.get_step_increment() or 40.0
    if event.direction == Gdk.ScrollDirection.SMOOTH:
        return event.delta_y * step
    if event.direction == Gdk.ScrollDirection.UP:
        return -step
    if event.direction == Gdk.ScrollDirection.DOWN:
        return step
    return 0.0


def _hit(widget: Gtk.Widget, window: Gtk.Widget, x: float, y: float) -> bool:
    coords = widget.translate_coordinates(window, 0, 0)
    if coords is None:
        return False
    bx, by = coords
    alloc = widget.get_allocation()
    return bx <= x <= bx + alloc.width and by <= y <= by + alloc.height


def _to_png(data: bytes) -> bytes | None:
    # Phone photos are JPEG/HEIF/WebP; the clipboard offers image/png, which
    # is what every paste target understands. Runs on a worker thread.
    try:
        loader = GdkPixbuf.PixbufLoader()
        loader.write(data)
        loader.close()
        pixbuf = loader.get_pixbuf()
        if pixbuf is None:
            return None
        pixbuf = pixbuf.apply_embedded_orientation() or pixbuf
        ok, png = pixbuf.save_to_bufferv("png", [], [])
        return bytes(png) if ok else None
    except GLib.GError as exc:
        log(f"image decode failed: {exc}")
        return None


class HistoryView:
    """One scrollable, paged, searchable list of ClipEntry boxes backed by a
    HistoryStore. The Computer tab and every link's clipboard tab are one of
    these, so they share all the incremental-refresh and paging behaviour."""

    def __init__(self, title: str, store: HistoryStore, on_activate, empty_text) -> None:
        self.title = title
        self.store = store
        self.on_activate = on_activate
        # str or callable returning str (links show their connection status)
        self.empty_text = empty_text
        self.search_placeholder = "Search clipboard" if title == "Computer" else f"Search {title.lower()} clipboard"
        self.built_version = -1
        self.entry_buttons: list[EntryButton] = []
        self.page = 0
        self.search_term = ""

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
        self.empty_label.set_line_wrap(True)
        self.empty_label.set_justify(Gtk.Justification.CENTER)
        self.empty_label.set_margin_top(48)
        self.empty_label.set_margin_bottom(48)
        content.pack_start(self.empty_label, True, True, 0)

        self.page_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.prev_button = Gtk.Button(label="‹ Prev")
        self.prev_button.get_style_context().add_class("page-button")
        self.prev_button.connect("clicked", lambda *_: self.change_page(-1))
        self.page_label = Gtk.Label()
        self.page_label.get_style_context().add_class("entry-meta")
        self.next_button = Gtk.Button(label="Next ›")
        self.next_button.get_style_context().add_class("page-button")
        self.next_button.connect("clicked", lambda *_: self.change_page(1))
        self.page_bar.pack_start(self.prev_button, True, True, 0)
        self.page_bar.set_center_widget(self.page_label)
        self.page_bar.pack_end(self.next_button, True, True, 0)
        content.pack_end(self.page_bar, False, False, 0)

        self.scroller.add(content)
        self.widget = self.scroller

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
            self.apply_filter()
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
                button = EntryButton(entry, self.store, self._activate, self._delete)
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
            f"refreshed {self.title} {len(buttons)} entries ({created} new) "
            f"in {(time.monotonic() - started) * 1000:.1f}ms"
        )
        self.apply_filter()

    def set_search(self, term: str) -> None:
        self.search_term = term
        self.page = 0
        self.apply_filter()
        self.scroller.get_vadjustment().set_value(0)

    def apply_filter(self) -> None:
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
        if show_empty:
            text = self.empty_text() if callable(self.empty_text) else self.empty_text
            self.empty_label.set_text("No matches" if term else text)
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
                f"filter {self.title} '{term}' matched {len(matches)} "
                f"page {self.page + 1}/{total_pages} in {(time.monotonic() - started) * 1000:.2f}ms"
            )

    def change_page(self, delta: int) -> None:
        self.page += delta
        self.apply_filter()
        self.scroller.get_vadjustment().set_value(0)
        log(f"{self.title} page changed to {self.page + 1}")

    def reset_page(self) -> None:
        if self.page != 0:
            self.page = 0
            self.apply_filter()

    def hit_test(self, window: Gtk.Widget, x: float, y: float) -> bool:
        for button in self.entry_buttons:
            if not button.get_visible() or not _hit(button, window, x, y):
                continue
            if button.delete_contains_point(window, x, y):
                log("fallback click delete")
                self._delete(button.entry)
                return True
            log("fallback click activation")
            self._activate(button.entry)
            return True
        return False

    def _activate(self, entry: ClipEntry) -> None:
        self.on_activate(entry, self.store)

    def _delete(self, entry: ClipEntry) -> None:
        log(f"entry delete requested view={self.title} kind={entry.kind} sha={entry.sha256[:12]}")
        if self.store.delete(entry.entry_id):
            self.refresh()


CHAT_CLIENTS = {"chatgpt", "codex", "chromium", "google-chrome", "brave-browser"}


class GalleryButton(Gtk.Button):
    def __init__(self, item: GalleryItem, size: int, on_activate, link: Link) -> None:
        super().__init__()
        self.item = item
        self.size = size
        self.on_activate = on_activate
        self.thumb_path: Path | None = None
        self.search_text = item.name.lower()
        self.set_relief(Gtk.ReliefStyle.NONE)
        self.set_tooltip_text(item.name)
        self.get_style_context().add_class("gallery-button")
        self.add_events(Gdk.EventMask.SCROLL_MASK | Gdk.EventMask.SMOOTH_SCROLL_MASK)
        self.image = Gtk.Image()
        self.image.set_size_request(size, size)
        self.add(self.image)
        self.connect("clicked", lambda *_: self.on_activate(self.item))
        self.drag_source_set(Gdk.ModifierType.BUTTON1_MASK, [], Gdk.DragAction.COPY)
        self.drag_source_add_uri_targets()
        self._retry: GalleryDrag | None = None
        self.connect("drag-begin", self._begin_drag, link)
        self.connect("drag-data-get", self._provide_photo)
        self.connect("drag-end", self._finish_drag)
        self.update(item)

    def _begin_drag(self, _widget, context, link):
        photo, self._retry = self._retry, None
        if not photo or (photo.finished and not photo.uri):
            photo = GalleryDrag(link, self.item)
        context.photo = photo
        popup = self.get_toplevel()
        popup.hide_popup("photo drag")
        target = popup.target_window
        if target and target.xid:
            popup._route_x11_drop(self, target, context)

        pixbuf = self.image.get_pixbuf()
        if pixbuf is None:
            return
        if target and not target.xid and not photo.finished:
            # Native browsers request the URI on entry and can discard the
            # gesture if released before the original is available.
            icon = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            icon.add(Gtk.Image.new_from_pixbuf(pixbuf))
            label = Gtk.Label(label="Hold to load…")
            label.get_style_context().add_class("gallery-drag-status")
            icon.add(label)
            icon.show_all()
            Gtk.drag_set_icon_widget(context, icon, 8, 8)
            photo.when_ready(lambda uri: label.set_text("Ready" if uri else "Unavailable"))
        else:
            Gtk.drag_set_icon_pixbuf(context, pixbuf, 8, 8)

    def _finish_drag(self, _widget, context):
        photo = context.photo
        if photo.awaiting_uri and context.get_selected_action():
            self._retry = photo
            photo.when_ready(self._retry_ready)

    def _retry_ready(self, uri):
        if uri and self._retry and self._retry.uri == uri:
            notify_drop("Photo loaded. Drag it again from Win+V to attach it.")

    def _provide_photo(self, _widget, context, selection, _info, _timestamp):
        photo = context.photo
        uri = photo.get_uri()
        if uri:
            selection.set_uris([uri])
        else:
            notify_drop("Unable to fetch photo. Check the device connection.")

    def update(self, item: GalleryItem) -> None:
        if item != self.item:
            self._retry = None
            self.search_text = item.name.lower()
            self.set_tooltip_text(item.name)
        self.item = item
        if item.thumb_path == self.thumb_path and self.thumb_path is not None:
            return
        self.thumb_path = item.thumb_path
        pixbuf = None
        if item.thumb_path is not None:
            try:
                pixbuf = self._square(GdkPixbuf.Pixbuf.new_from_file(str(item.thumb_path)))
            except GLib.GError:
                pixbuf = None
        if pixbuf is None:
            self.image.set_from_icon_name("image-x-generic-symbolic", Gtk.IconSize.DND)
        else:
            self.image.set_from_pixbuf(pixbuf)

    def _square(self, pixbuf: GdkPixbuf.Pixbuf) -> GdkPixbuf.Pixbuf:
        # Centre-crop to a square, like the phone's own gallery grid.
        w, h = pixbuf.get_width(), pixbuf.get_height()
        side = min(w, h)
        cropped = pixbuf.new_subpixbuf((w - side) // 2, (h - side) // 2, side, side)
        return cropped.scale_simple(self.size, self.size, GdkPixbuf.InterpType.BILINEAR)


class GalleryView:
    """Thumbnail grid of a link's photo gallery."""

    def __init__(self, title: str, link: Link, on_activate) -> None:
        self.title = title
        self.link = link
        self.on_activate = on_activate
        self.search_placeholder = "Search photo names"
        self.built_version = -1
        self.buttons: dict[str, GalleryButton] = {}
        self.order: list[str] = []
        self.search_term = ""
        inner = POPUP_WIDTH - 8 - 2  # frame padding + border
        self.thumb_size = (inner - GALLERY_SPACING * (GALLERY_COLUMNS - 1)) // GALLERY_COLUMNS - 6

        self.scroller = Gtk.ScrolledWindow()
        self.scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroller.set_propagate_natural_height(False)
        self.scroller.set_min_content_height(0)
        self.scroller.set_max_content_height(POPUP_DEFAULT_HEIGHT - 44)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.grid = Gtk.FlowBox()
        self.grid.set_selection_mode(Gtk.SelectionMode.NONE)
        self.grid.set_homogeneous(True)
        self.grid.set_min_children_per_line(GALLERY_COLUMNS)
        self.grid.set_max_children_per_line(GALLERY_COLUMNS)
        self.grid.set_row_spacing(GALLERY_SPACING)
        self.grid.set_column_spacing(GALLERY_SPACING)
        self.grid.set_valign(Gtk.Align.START)
        self.grid.set_filter_func(self._filter)
        content.pack_start(self.grid, False, False, 0)

        self.empty_label = Gtk.Label(xalign=0.5, yalign=0.5)
        self.empty_label.get_style_context().add_class("empty-state")
        self.empty_label.set_line_wrap(True)
        self.empty_label.set_justify(Gtk.Justification.CENTER)
        self.empty_label.set_margin_top(48)
        self.empty_label.set_margin_bottom(48)
        content.pack_start(self.empty_label, True, True, 0)

        self.scroller.add(content)
        self.widget = self.scroller

    def refresh(self) -> None:
        if self.built_version == self.link.gallery_version:
            self._update_empty()
            return
        started = time.monotonic()
        items = self.link.gallery()
        wanted = [item.media_id for item in items]
        wanted_set = set(wanted)
        for media_id in list(self.buttons):
            if media_id not in wanted_set:
                child = self.buttons.pop(media_id).get_parent()
                self.grid.remove(child)
        created = 0
        for index, item in enumerate(items):
            button = self.buttons.get(item.media_id)
            if button is None:
                button = GalleryButton(item, self.thumb_size, self._activate, self.link)
                self.buttons[item.media_id] = button
                self.grid.insert(button, index)
                created += 1
            else:
                button.update(item)
        if wanted != self.order:
            # FlowBox has no reorder; re-insert children whose slot moved.
            for index, media_id in enumerate(wanted):
                child = self.buttons[media_id].get_parent()
                if child.get_index() != index:
                    self.grid.remove(child)
                    self.grid.insert(child, index)
        self.order = wanted
        self.grid.show_all()
        self.built_version = self.link.gallery_version
        log(
            f"refreshed {self.title} {len(items)} thumbs ({created} new) "
            f"in {(time.monotonic() - started) * 1000:.1f}ms"
        )
        self._update_empty()

    def _filter(self, child: Gtk.FlowBoxChild) -> bool:
        if not self.search_term:
            return True
        button = child.get_child()
        return isinstance(button, GalleryButton) and self.search_term in button.search_text

    def _update_empty(self) -> None:
        if self.search_term:
            shown = sum(1 for b in self.buttons.values() if self.search_term in b.search_text)
        else:
            shown = len(self.buttons)
        show_empty = shown == 0
        if show_empty:
            if self.search_term:
                self.empty_label.set_text("No matches")
            else:
                self.empty_label.set_text(f"No photos from {self.link.name} yet\n({self.link.status})")
        self.empty_label.set_no_show_all(not show_empty)
        self.empty_label.set_visible(show_empty)

    def set_search(self, term: str) -> None:
        self.search_term = term
        self.grid.invalidate_filter()
        self._update_empty()
        self.scroller.get_vadjustment().set_value(0)

    def reset_page(self) -> None:
        pass

    def hit_test(self, window: Gtk.Widget, x: float, y: float) -> bool:
        for button in self.buttons.values():
            if button.get_mapped() and _hit(button, window, x, y):
                log("fallback click gallery activation")
                self._activate(button.item)
                return True
        return False

    def _activate(self, item: GalleryItem) -> None:
        self.on_activate(self.link, item)


class PopupWindow(Gtk.Window):
    def __init__(self, store: HistoryStore, backend: ClipboardBackend, links: list[Link]) -> None:
        super().__init__(title="Clipboard")
        self.store = store
        self.backend = backend
        self.links = links
        self.logical_visible = False
        self.device = None
        self.popup_width = POPUP_WIDTH
        self.popup_height = POPUP_DEFAULT_HEIGHT
        self.frame_pos: tuple[int, int] | None = None
        self.awaiting_position = False
        self.target_window: FocusedWindow | None = None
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

        # One view per tab: the local history first, then each link's
        # clipboard, then each link's gallery. Without links there is a single
        # view and no tab bar, i.e. exactly the original popup.
        self.views = [HistoryView("Computer", self.store, self._activate_entry, "No clipboard items")]
        gallery_links = [link for link in self.links if link.has_gallery]
        for link in self.links:
            if link.store is not None:
                self.views.append(
                    HistoryView(
                        link.name,
                        link.store,
                        self._activate_entry,
                        lambda link=link: f"Nothing copied on {link.name} yet\n({link.status})",
                    )
                )
        for link in gallery_links:
            title = "Gallery" if len(gallery_links) == 1 else f"{link.name} Gallery"
            self.views.append(GalleryView(title, link, self._activate_gallery_item))
        self.active_index = 0

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.NONE)
        for index, view in enumerate(self.views):
            self.stack.add_named(view.widget, str(index))

        self.tab_buttons: list[Gtk.Button] = []
        self.tab_bar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        for index, view in enumerate(self.views):
            if index % TABS_PER_ROW == 0:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
                row.set_homogeneous(True)
                row.set_size_request(-1, TAB_ROW_HEIGHT - 4)
                self.tab_bar.pack_start(row, False, False, 0)
            tab = Gtk.Button(label=view.title)
            tab.get_child().set_ellipsize(Pango.EllipsizeMode.END)
            tab.set_tooltip_text(view.title)
            tab.set_focus_on_click(False)
            tab.get_style_context().add_class("tab-button")
            tab.connect("clicked", lambda _b, i=index: self.select_view(i))
            row.pack_start(tab, True, True, 0)
            self.tab_buttons.append(tab)
        if len(self.views) > 1:
            outer.pack_start(self.tab_bar, False, False, 0)
        else:
            self.tab_bar.set_no_show_all(True)
        # Keep gallery buttons parented during a drag. Device mode adds its
        # messages beside the very same grid used by Win+V.
        self.body = Gtk.Box()
        self.column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.column.pack_start(self.stack, True, True, 0)
        self.body.pack_start(self.column, True, True, 0)
        outer.pack_start(self.body, True, True, 0)

        self.search = Gtk.SearchEntry()
        self.search.set_placeholder_text("Search clipboard")
        self.search.connect("search-changed", self._on_search_changed)
        self.search.connect("key-press-event", self._on_key_press)
        outer.pack_end(self.search, False, False, 0)

        self._mark_active_tab()
        self.canvas.put(self.frame, -POPUP_WIDTH * 2, 0)
        return self.canvas

    @property
    def active_view(self):
        return self.views[self.active_index]

    @property
    def scroller(self) -> Gtk.ScrolledWindow:
        return self.active_view.scroller

    def _mark_active_tab(self) -> None:
        for index, tab in enumerate(self.tab_buttons):
            context = tab.get_style_context()
            if index == self.active_index:
                context.add_class("tab-active")
            else:
                context.remove_class("tab-active")

    def select_view(self, index: int) -> None:
        index %= len(self.views)
        if index == self.active_index:
            return
        self.active_index = index
        view = self.active_view
        view.refresh()
        self.stack.set_visible_child_name(str(index))
        self._mark_active_tab()
        self.search.set_placeholder_text(view.search_placeholder)
        term = self.search.get_text().strip().lower()
        if term != view.search_term:
            view.set_search(term)
        log(f"tab selected {view.title}")
        GLib.idle_add(self._focus_input)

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
        .tab-button {
            background: transparent;
            box-shadow: none;
            text-shadow: none;
            border: 1px solid transparent;
            border-radius: 6px;
            color: #b3b3b3;
            font: 11px "Adwaita Sans";
            padding: 1px 4px;
            min-height: 0;
        }
        .tab-button:hover {
            background: #222222;
            color: #f5f5f5;
        }
        .tab-button.tab-active {
            background: #2b2b2b;
            border-color: #3c3c3c;
            color: #f5f5f5;
        }
        .gallery-drag-status {
            background: #222222;
            color: #f5f5f5;
            font: 12px "Adwaita Sans";
            border-radius: 5px;
            padding: 3px 6px;
        }
        .gallery-button {
            background: #222222;
            border: 1px solid #363636;
            border-radius: 6px;
            padding: 2px;
            min-height: 0;
            min-width: 0;
        }
        .gallery-button:hover {
            background: #2b2b2b;
            border-color: #5a5a5a;
        }
        flowboxchild {
            padding: 0;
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
        GLib.idle_add(self._focus_input)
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
        if self.device:
            return False
        ctrl = event.state & Gdk.ModifierType.CONTROL_MASK
        if ctrl and event.keyval in (Gdk.KEY_Tab, Gdk.KEY_Page_Down):
            self.select_view(self.active_index + 1)
            return True
        if ctrl and event.keyval in (Gdk.KEY_ISO_Left_Tab, Gdk.KEY_Page_Up):
            self.select_view(self.active_index - 1)
            return True
        return False

    def _on_pointer_event(self, _widget, event):
        if self.awaiting_position:
            self.awaiting_position = False
            self._place_frame(int(event.x_root), int(event.y_root))
        return False

    def _on_window_scroll(self, _widget, event):
        if self.device:
            return False  # Photos and messages scroll independently.
        # Wheel events that miss the list (frame border, search box, the
        # transparent overlay) still scroll it, so scrolling never depends
        # on which exact pixel the cursor sits on.
        adjustment = self.scroller.get_vadjustment()
        delta = _scroll_delta(adjustment, event)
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
        if self.device:
            return False
        # Fallback activation: GTK can mis-route the first press on a freshly
        # realized widget tree, in which case the press bubbles up here
        # unhandled. Hit-test it against the entries so one click always works.
        for tab_index, tab in enumerate(self.tab_buttons):
            if tab.get_mapped() and _hit(tab, self, event.x_root, event.y_root):
                self.select_view(tab_index)
                return True
        return self.active_view.hit_test(self, event.x_root, event.y_root)

    def _on_search_changed(self, *_args) -> None:
        # No debounce: filtering only flips visibility on already-built
        # widgets, so it is cheap enough to run on every keystroke.
        self.active_view.set_search(self.search.get_text().strip().lower())

    def refresh(self) -> None:
        self.active_view.refresh()

    def refresh_all(self) -> None:
        for view in self.views:
            view.refresh()

    def on_link_changed(self, link: Link, what: str) -> bool:
        # Paid while hidden too, so opening a tab never builds widgets.
        for view in self.views:
            if isinstance(view, GalleryView):
                affected = view.link is link and what in ("gallery", "status")
            else:
                affected = link.store is not None and view.store is link.store
            if affected:
                view.refresh()
                if self.device and self.device.gallery is view:
                    self.device.update_gallery()
        return False

    def _activate_entry(self, entry: ClipEntry, store: HistoryStore) -> None:
        log(f"entry activated kind={entry.kind} sha={entry.sha256[:12]}")
        self.backend.restore(entry, store)
        target = self.target_window
        self.hide_popup("entry activated")
        GLib.timeout_add(FOCUS_RESTORE_DELAY_MS, self._paste_into_target, entry.kind, target)

    def _route_x11_drop(self, button, target: FocusedWindow, source_context) -> None:
        """Intercept only the focused XWayland editor for this one drag."""
        if target.app.lower() not in CHAT_CLIENTS or not os.getenv("DISPLAY"):
            return

        # Keep other windows on the compositor's normal drag path. Only our
        # own gallery button can drop onto this temporary input region.
        region = cairo.Region(cairo.RectangleInt(*target.bounds))
        self.get_window().input_shape_combine_region(region, 0, 0)
        files = Gtk.TargetEntry.new("text/uri-list", Gtk.TargetFlags.SAME_APP, 0)
        self.drag_dest_set(Gtk.DestDefaults.MOTION, [files], Gdk.DragAction.COPY)

        point = None

        def dropped(_widget, context, x, y, timestamp):
            nonlocal point
            if Gtk.drag_get_source_widget(context) is not button or not region.contains_point(x, y):
                return False
            point = x + target.output_origin[0], y + target.output_origin[1]
            Gtk.drag_finish(context, True, False, timestamp)
            return True

        def end(*_):
            self.disconnect(drop_handler)
            button.disconnect(end_handler)
            self.drag_dest_unset()
            if not self.logical_visible:
                # There may be no subsequent frame to commit the empty region.
                self._set_inert(True)
                self.queue_draw()
                self.get_window().process_updates(True)
            if point is not None:
                source_context.photo.when_ready(lambda uri: deliver_x11(target, point, uri))

        drop_handler = self.connect("drag-drop", dropped)
        end_handler = button.connect("drag-end", end)

    def _activate_gallery_item(self, link: Link, item: GalleryItem) -> None:
        # The full photo has to come over from the device first (a few MB,
        # seconds over Wi-Fi), so close now and paste once it has landed.
        log(f"gallery activated link={link.name}")
        target = self.target_window
        self.hide_popup("gallery activated")

        def work() -> None:
            started = time.monotonic()
            data = link.fetch_gallery_image(item)
            png = _to_png(data) if data else None
            if png is None:
                log(f"gallery fetch failed id={item.media_id}")
                return
            subprocess.run(["wl-copy", "--type", "image/png"], input=png, check=False)
            log(
                f"gallery image ready id={item.media_id} {len(data)}B -> {len(png)}B png "
                f"in {(time.monotonic() - started) * 1000:.0f}ms"
            )
            GLib.idle_add(self._paste_into_target, "image", target)

        threading.Thread(target=work, daemon=True).start()

    def _paste_into_target(self, kind: str, target: FocusedWindow | None) -> bool:
        con_id, app = (target.con_id, target.app) if target else (None, "")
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
        paste_cmd = self.backend.paste_command(kind, app)
        if paste_cmd:
            subprocess.Popen(paste_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return False

    def _place_frame(self, x: int, y: int) -> None:
        total_w = self.get_allocated_width()
        total_h = self.get_allocated_height()
        if self.device:
            width = min(620, max(320, total_w - 24))
            height = min(478, max(220, total_h - 60))
            x = max(0, min(x - width // 2, total_w - width - 12))
            y = min(42, max(0, total_h - height))
        else:
            width = min(POPUP_WIDTH, max(160, total_w - POPUP_EDGE_GAP * 2))
            height = max(
                160,
                min(total_h // POPUP_VERTICAL_FRACTION, total_h - POPUP_EDGE_GAP * 2),
            )
            scroller_height = max(80, height - 44)
            if len(self.views) > 1:
                rows = len(self.tab_bar.get_children())
                scroller_height = max(80, scroller_height - rows * TAB_ROW_HEIGHT)
            for view in self.views:
                view.scroller.set_max_content_height(scroller_height)
                view.scroller.set_size_request(-1, scroller_height)

        self.popup_width, self.popup_height = width, height
        self.frame.set_size_request(width, height)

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
        if self.device:
            self.device.stop()
            self.device = None
        self.awaiting_position = False
        self._pending_first_frame = False
        self._pending_placed_frame = False
        self.active_view.reset_page()
        visibility_path().write_text("hidden")
        log(f"popup hidden reason={reason}")

    def show_popup(self, kind=None) -> None:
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
        if kind:
            # The daemon is launched by filename from the clipboard directory.
            repo = str(Path(__file__).resolve().parents[1])
            if repo not in sys.path:
                sys.path.insert(0, repo)
            from control_center.device_panel import DevicePanel

            gallery = next(
                (v for v in self.views if isinstance(v, GalleryView) and v.link.slug == kind),
                None,
            )
            self.device = DevicePanel(self, kind, gallery)
        else:
            # Every Win+V open starts on the Computer tab and page 1.
            if self.active_index != 0:
                self.select_view(0)
            self.active_view.reset_page()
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
        GLib.idle_add(self._focus_input)
        GLib.timeout_add(24 if self.device else POSITION_FALLBACK_MS, self._fallback_position)
        GLib.timeout_add(250, self._log_focus_state)

    def _focus_input(self):
        if self.logical_visible:
            (self.device.browse if self.device else self.search).grab_focus()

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

    def toggle(self, kind=None) -> None:
        log(f"popup toggle visible={self.logical_visible}")
        if self.logical_visible:
            current = self.device.kind if self.device else None
            self.hide_popup("toggle")
            if kind == current:
                return
        # The warmed layer surface stays on the output where it was first
        # mapped. Resolve the focused output before exposing private previews,
        # including on empty workspaces with no target application.
        monitors = self.get_display().get_n_monitors()
        if monitors > 1 or (kind and not monitors):
            self._target_token += 1
            threading.Thread(
                target=self._locate_output, args=(kind, self._target_token), daemon=True
            ).start()
        else:
            self.show_popup(kind)

    def _locate_output(self, kind, token):
        try:
            outputs = subprocess.check_output(["swaymsg", "-rt", "get_outputs"], timeout=0.4)
            name = next((item["name"] for item in json.loads(outputs) if item.get("focused")), None)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            name = None
        GLib.idle_add(self._open_on_output, kind, token, name)

    def _open_on_output(self, kind, token, name):
        if token != self._target_token:
            return
        display = self.get_display()
        for index in range(display.get_n_monitors()):
            if name and self.get_screen().get_monitor_plug_name(index) == name:
                monitor = display.get_monitor(index)
                if monitor is None:
                    continue
                surface = self.get_window()
                if not surface or display.get_monitor_at_window(surface) != monitor:
                    GtkLayerShell.set_monitor(self, monitor)
                break
        else:
            if kind:
                notify_drop("Could not identify the active display. Try opening the device again.")
                return
        self.show_popup(kind)

    def is_popup_visible(self) -> bool:
        return self.logical_visible


class ControlServer:
    def __init__(self, sock_path: Path, on_command) -> None:
        self.sock_path = sock_path
        self.on_command = on_command
        self.version = clipboard_popup.capture_version()
        self.watcher = None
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
            with conn, suppress(OSError, UnicodeDecodeError):
                conn.settimeout(1.0)
                data = conn.recv(4096).decode("utf-8").strip()
                if data:
                    if data == "capture-version":
                        active = self.watcher is not None and self.watcher.poll() is None
                        conn.sendall(self.version if active else b"offer stopped")
                        continue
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
                    reply = b"panel\n" if data in DEVICE_COMMANDS else b"ok\n"
                    conn.sendall(reply)


DEVICE_COMMANDS = {"device phone": "phone", "device tablet": "tablet"}


class ClipboardApp:
    def __init__(self) -> None:
        self.store = HistoryStore(state_dir())
        self.backend = ClipboardBackend()
        self.links = load_links(self._on_link_changed)
        self.window = PopupWindow(self.store, self.backend, self.links)
        self.control = ControlServer(socket_path(), self._handle_command)
        self.watch_process: subprocess.Popen | None = None

    def start(self) -> None:
        log("daemon starting")
        self.watch_process = self.backend.start_watch(
            self.store, lambda: GLib.idle_add(self.window.refresh)
        )
        self.control.watcher = self.watch_process
        self.control.start()
        visibility_path().write_text("hidden")
        # Pre-build the entry widgets so the first open reuses a warm,
        # already-constructed tree just like every later open, then map once
        # invisibly to pay the first-map GTK costs up front.
        GLib.idle_add(self.window.refresh_all)
        GLib.idle_add(self.window.warm_up)
        for link in self.links:
            log(f"starting link {link.name} ({link.config.get('type')})")
            link.start()
        log("daemon entering gtk main")
        Gtk.main()

    def _on_link_changed(self, link: Link, what: str) -> None:
        # Called from link worker threads.
        GLib.idle_add(self.window.on_link_changed, link, what)

    def _handle_command(self, command: str) -> bool:
        if command == "ping":
            return False
        if command == "toggle":
            self.window.toggle()
        elif command in DEVICE_COMMANDS:
            self.window.toggle(DEVICE_COMMANDS[command])
        return False
