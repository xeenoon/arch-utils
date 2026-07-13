#!/usr/bin/env python3
"""keepass_popup: read-only quick-access popup backed by a KeePassXC vault.

Everything goes through keepassxc-cli (never writes to the database):
  - unlock: `export <db> --format=xml -q` with the master password on stdin.
    Success returns the whole decrypted vault as XML on stdout; a wrong
    password exits non-zero almost instantly with empty stdout/stderr.
  - copy: `clip <db> <entry-path> <timeout> -q` with the master password on
    stdin. This call blocks for the full timeout (it holds the clipboard and
    clears it itself), so it runs in a background thread; we only wait ~300ms
    to see whether it exits early (== failure) before reporting success.

"Recently used" is a tag (see load_config) you apply to entries from inside
KeePassXC itself — keepassxc-cli has no way to add tags, and this tool never
writes to the vault, so the tag is entirely user-curated. Entries keep the
order they have inside the database.
"""
import argparse
import json
import math
import os
import signal
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
gi.require_version("Pango", "1.0")

from gi.repository import Gdk, GLib, Gtk, GtkLayerShell, Pango


ROW_HEIGHT = 44
ROW_SPACING = 6
VISIBLE_ROWS = 6
BODY_WIDTH = 310
BODY_HEIGHT_PAD = 12
SIDE_INSET = 24
SHOULDER_H = 22
OUTER_R = 15
BOTTOM_R = OUTER_R / 2
FILLET_R = 10
BAR_HEIGHT = 30
WINDOW_WIDTH = BODY_WIDTH + SIDE_INSET * 2
MAX_LIST_HEIGHT = VISIBLE_ROWS * ROW_HEIGHT + (VISIBLE_ROWS - 1) * ROW_SPACING
# Auth view is just the password entry + (only-when-set) error line. The entry
# fills the same width as the unlocked entry list, so its left/right gap to the
# visible card edge is 6px (the SIDE_INSET + 6 content margin minus the
# SIDE_INSET body inset). The card is sized to hug the auth content at runtime
# (see _size_auth_view) so the gap below it matches that same 6px, and the
# error line only takes space when there is actually an error to show. This
# constant is just the initial entry-only height used before the first measure.
AUTH_CONTENT_HEIGHT = 46
BAR_ID = "mainbar"
ACTIVE_FILE = f"{os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')}/waybar-popup-active"
POPUP_NAME = "keepass"
SHELL_R, SHELL_G, SHELL_B = 0x49 / 255.0, 0x4D / 255.0, 0x64 / 255.0
CLIP_EXIT_GRACE_SECONDS = 0.35
COPIED_LABEL_HOLD_SECONDS = 1.5

CONFIG_PATH = os.path.expanduser("~/.config/keepass-popup.json")
DEFAULT_CONFIG = {
    "database": "~/.local/share/keepass/dummy.kdbx",
    "tag": "quickaccess",
    "max_entries": 8,
    "clip_timeout_seconds": 12,
}

# Best-effort category glyphs (Symbols Nerd Font / Material Design Icons).
# Anything that doesn't match a keyword falls back to a plain key, and
# anything with no URL and no keyword match still gets the key too — this
# is a hint, not an attempt to replicate KeePassXC's own per-entry icon.
ICON_KEY = chr(0xF0306)
ICON_WEB = chr(0xF059F)
ICON_EMAIL = chr(0xF01EE)
ICON_BANK = chr(0xF0E80)
ICON_WIFI = chr(0xF05A9)
ICON_CODE = chr(0xF0169)
ICON_GAMING = chr(0xF01F4)
ICON_CLOUD = chr(0xF0163)
ICON_SHOPPING = chr(0xF02F4)

CATEGORY_KEYWORDS = (
    (ICON_BANK, ("bank", "chase", "paypal", "venmo", "wise", "wells fargo",
                 "amex", "american express", "credit union", "capital one")),
    (ICON_EMAIL, ("mail", "gmail", "outlook", "protonmail", "yahoo")),
    (ICON_WIFI, ("wifi", "wi-fi", "wireless", "ssid", "router")),
    (ICON_CODE, ("github", "gitlab", "bitbucket")),
    (ICON_GAMING, ("steam", "xbox", "playstation", "epic games", "nintendo",
                   "battle.net", "riot games")),
    (ICON_CLOUD, ("dropbox", "google drive", "onedrive", "icloud")),
    (ICON_SHOPPING, ("amazon", "ebay", "etsy")),
)


@dataclass
class VaultEntry:
    title: str
    username: str
    url: str
    path: str
    icon: str


def categorize_icon(title: str, username: str, url: str) -> str:
    haystack = " ".join(part.lower() for part in (title, username, url) if part)
    for icon, keywords in CATEGORY_KEYWORDS:
        if any(keyword in haystack for keyword in keywords):
            return icon
    if url:
        return ICON_WEB
    return ICON_KEY


def load_config(path: str = CONFIG_PATH) -> dict:
    config = dict(DEFAULT_CONFIG)
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            config.update({k: v for k, v in data.items() if k in DEFAULT_CONFIG})
    except (OSError, ValueError):
        pass
    config["database"] = os.path.expanduser(str(config["database"]))
    try:
        config["max_entries"] = int(config["max_entries"])
    except (TypeError, ValueError):
        config["max_entries"] = DEFAULT_CONFIG["max_entries"]
    try:
        config["clip_timeout_seconds"] = int(config["clip_timeout_seconds"])
    except (TypeError, ValueError):
        config["clip_timeout_seconds"] = DEFAULT_CONFIG["clip_timeout_seconds"]
    return config


def _entry_strings(entry_el) -> dict:
    strings = {}
    for string_el in entry_el.findall("String"):
        key_el = string_el.find("Key")
        if key_el is None or not key_el.text:
            continue
        value_el = string_el.find("Value")
        strings[key_el.text] = (value_el.text or "") if value_el is not None else ""
    return strings


def _entry_tags(entry_el) -> set:
    tags_el = entry_el.find("Tags")
    if tags_el is None or not tags_el.text:
        return set()
    return {tag.strip().lower() for tag in tags_el.text.split(",") if tag.strip()}


def parse_recent_entries(xml_text: str, tag: str, max_entries: int) -> list[VaultEntry]:
    """Walk the decrypted export, keeping document order, and return every
    entry tagged `tag` (case-insensitive), skipping the Recycle Bin group."""
    root = ET.fromstring(xml_text)
    root_group_el = root.find("Root")
    if root_group_el is None:
        return []

    recycle_uuid = None
    meta_el = root.find("Meta")
    if meta_el is not None:
        recycle_el = meta_el.find("RecycleBinUUID")
        if recycle_el is not None and recycle_el.text and recycle_el.text != "AAAAAAAAAAAAAAAAAAAAAA==":
            recycle_uuid = recycle_el.text

    tag_needle = tag.strip().lower()
    results: list[VaultEntry] = []

    def walk(group_el, path_parts):
        uuid_el = group_el.find("UUID")
        if recycle_uuid is not None and uuid_el is not None and uuid_el.text == recycle_uuid:
            return
        for child in group_el:
            if child.tag == "Group":
                name_el = child.find("Name")
                name = (name_el.text or "").strip() if name_el is not None else ""
                walk(child, path_parts + [name] if name else path_parts)
            elif child.tag == "Entry":
                if tag_needle not in _entry_tags(child):
                    continue
                strings = _entry_strings(child)
                title = strings.get("Title", "") or "(untitled)"
                username = strings.get("UserName", "")
                url = strings.get("URL", "")
                results.append(VaultEntry(
                    title=title,
                    username=username,
                    url=url,
                    path="/".join(path_parts + [title]),
                    icon=categorize_icon(title, username, url),
                ))

    # The top-level Group(s) directly under <Root> are KeePassXC's implicit
    # database root — keepassxc-cli entry paths omit its name, so it does
    # not contribute a path segment (only real, user-created subgroups do).
    for top_group in root_group_el.findall("Group"):
        walk(top_group, [])

    return results[:max_entries]


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dummy", action="store_true")
    parser.add_argument("--x", type=int)
    parser.add_argument("--y", type=int)
    parser.add_argument("--center-bar", action="store_true")
    parser.add_argument("--hosted", action="store_true",
                        help="Window is hosted by popupd; never quit the GTK main loop.")
    return parser.parse_args()


DUMMY_ENTRIES = [
    VaultEntry("GitHub", "octocat", "https://github.com", "GitHub", ICON_CODE),
    VaultEntry("Gmail", "demo.user@gmail.com", "https://mail.google.com", "Gmail", ICON_EMAIL),
    VaultEntry("Chase Bank", "demo.user", "https://chase.com", "Chase Bank", ICON_BANK),
    VaultEntry("Home WiFi", "", "", "Home WiFi", ICON_WIFI),
    VaultEntry("Steam", "demo_gamer", "https://store.steampowered.com", "Steam", ICON_GAMING),
]


def current_pointer_position():
    display = Gdk.Display.get_default()
    if not display:
        return (0, 0)
    seat = display.get_default_seat()
    if not seat:
        return (0, 0)
    pointer = seat.get_pointer()
    if not pointer:
        return (0, 0)
    _screen, x, y = pointer.get_position()
    return (x, y)


def get_focused_output_rect():
    result = subprocess.run(
        ["swaymsg", "-t", "get_outputs"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    try:
        outputs = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    for output in outputs:
        if output.get("focused"):
            rect = output.get("rect") or {}
            return rect.get("x", 0), rect.get("y", 0), rect.get("width", 0), rect.get("height", 0)
    return None


def bar_is_visible():
    waybar = subprocess.run(
        ["pgrep", "-x", "waybar"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if waybar.returncode != 0:
        return False
    result = subprocess.run(
        ["swaymsg", "-t", "get_bar_config", BAR_ID],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return True
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return True
    return payload.get("hidden_state") == "show" or payload.get("mode") == "dock"


class KeepassPopup(Gtk.Window):
    def __init__(self, args):
        super().__init__(title="KeePass")
        self.args = args
        self._hosted = bool(args.hosted)
        self._closing = False
        self._unlocking = False
        self._master_password = None
        self.config = load_config()
        self.database_path = self.config["database"]
        self.tag = self.config["tag"]
        self.max_entries = self.config["max_entries"]
        self.clip_timeout = self.config["clip_timeout_seconds"]
        self._busy_paths = set()

        self.set_decorated(False)
        self.set_resizable(False)
        self.set_app_paintable(True)
        self.set_default_size(WINDOW_WIDTH, AUTH_CONTENT_HEIGHT + BODY_HEIGHT_PAD + SHOULDER_H)
        self.set_size_request(WINDOW_WIDTH, AUTH_CONTENT_HEIGHT + BODY_HEIGHT_PAD + SHOULDER_H)
        self.set_type_hint(Gdk.WindowTypeHint.POPUP_MENU)
        self.connect("destroy", self.on_destroy)

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)

        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.TOP)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.ON_DEMAND)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.TOP, True)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.LEFT, True)

        self.stack = Gtk.Stack()
        # A crossfade animates within a shared bounding box, which fights
        # the manual window resize() below since auth and list are still
        # different heights — cut instead of cross-fade.
        self.stack.set_transition_type(Gtk.StackTransitionType.NONE)

        self.stack.add_named(self._build_auth_view(), "auth")
        self.stack.add_named(self._build_list_view(), "list")
        self.stack.set_visible_child_name("auth")

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        content.set_margin_top(SHOULDER_H + 6)
        content.set_margin_bottom(6)
        content.set_margin_start(SIDE_INSET + 6)
        content.set_margin_end(SIDE_INSET + 6)
        content.pack_start(self.stack, False, False, 0)

        self.shell = Gtk.DrawingArea()
        self.shell.set_size_request(WINDOW_WIDTH, AUTH_CONTENT_HEIGHT + BODY_HEIGHT_PAD + SHOULDER_H)
        self.shell.connect("draw", self.on_shell_draw)

        overlay = Gtk.Overlay()
        overlay.add(self.shell)
        overlay.add_overlay(content)
        overlay.set_overlay_pass_through(content, False)
        self.add(overlay)

        self.apply_css()
        self.position_window(WINDOW_WIDTH)
        self.start_bar_watch()

        if args.dummy:
            self._master_password = "dummy"
            self.populate_entries(list(DUMMY_ENTRIES))
            self.stack.set_visible_child_name("list")
            self.position_window(WINDOW_WIDTH)
            self.resize_to_rows(len(DUMMY_ENTRIES))
        else:
            # Shrink the initial (guessed) height to the real entry height once
            # the widgets have been realized and styled.
            GLib.idle_add(self._size_auth_view)

    # -- view construction --------------------------------------------------

    def _build_auth_view(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.auth_box = box

        self.password_entry = Gtk.Entry()
        self.password_entry.set_visibility(False)
        self.password_entry.set_placeholder_text("master password")
        self.password_entry.set_hexpand(True)
        self.password_entry.connect("activate", self.on_unlock_clicked)

        self.auth_error_label = Gtk.Label(label="")
        self.auth_error_label.set_xalign(0)
        self.auth_error_label.get_style_context().add_class("auth-error")
        self.auth_error_label.set_line_wrap(True)
        # Only reserve room for the error line when there is an error; an empty
        # label still claims a full text row, which is the gap we are removing.
        self.auth_error_label.set_no_show_all(True)
        self.auth_error_label.hide()

        box.pack_start(self.password_entry, False, False, 0)
        box.pack_start(self.auth_error_label, False, False, 0)
        return box

    def _build_list_view(self):
        self.list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=ROW_SPACING)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_min_content_height(0)
        scroller.set_max_content_height(MAX_LIST_HEIGHT)
        scroller.set_size_request(-1, ROW_HEIGHT)
        scroller.add(self.list_box)
        scroller.get_style_context().add_class("popup-scroller")
        self.scroller = scroller
        return scroller

    def on_destroy(self, *_args):
        self._closing = True
        self._master_password = None
        if not self._hosted:
            Gtk.main_quit()

    # -- shell chrome (identical to the other popups) -----------------------

    def on_shell_draw(self, widget, cr):
        alloc = widget.get_allocation()
        w = float(alloc.width)
        h = float(alloc.height)

        cr.save()
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.restore()

        self._path_shell(cr, w, h)
        cr.set_source_rgba(SHELL_R, SHELL_G, SHELL_B, 1.0)
        cr.fill_preserve()
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.35)
        cr.set_line_width(1.0)
        cr.stroke()
        return False

    def _path_shell(self, cr, w, h):
        o_r = float(OUTER_R)
        btm_r = float(BOTTOM_R)
        f_r = float(FILLET_R)
        sh = float(SHOULDER_H)
        body_left = float(SIDE_INSET)
        body_right = w - float(SIDE_INSET)
        height = float(h)

        cr.new_path()
        cr.move_to(o_r, 0.0)
        cr.line_to(w - o_r, 0.0)
        cr.arc(w - o_r, o_r, o_r, -math.pi / 2, 0.0)
        cr.line_to(w, sh)
        cr.line_to(body_right + f_r, sh)
        cr.arc_negative(body_right + f_r, sh + f_r, f_r, -math.pi / 2, math.pi)
        cr.line_to(body_right, height - btm_r)
        cr.arc(body_right - btm_r, height - btm_r, btm_r, 0.0, math.pi / 2)
        cr.line_to(body_left + btm_r, height)
        cr.arc(body_left + btm_r, height - btm_r, btm_r, math.pi / 2, math.pi)
        cr.line_to(body_left, sh + f_r)
        cr.arc_negative(body_left - f_r, sh + f_r, f_r, 0.0, -math.pi / 2)
        cr.line_to(0.0, sh)
        cr.line_to(0.0, o_r)
        cr.arc(o_r, o_r, o_r, math.pi, 3 * math.pi / 2)
        cr.close_path()

    def apply_css(self):
        css = b"""
        window, .popup-shell, .keepass-popup, .popup-scroller,
        .popup-scroller viewport {
          background: transparent;
          background-image: none;
        }
        label {
          color: #cdd6f4;
        }
        .auth-error {
          color: #f38ba8;
          font: 10px "Adwaita Sans";
          min-height: 14px;
        }
        entry {
          background: #181825;
          color: #cdd6f4;
          border: 1px solid #585b70;
          border-radius: 8px;
          padding: 6px;
        }
        button {
          background: #4c566a;
          color: #f5f5f5;
          border-radius: 6px;
          border: 1px solid transparent;
          box-shadow: none;
          outline: none;
          padding: 2px 8px;
          min-height: 24px;
          font: 600 10px "Adwaita Sans";
        }
        button:hover {
          background: #5a657d;
        }
        button:focus,
        button:focus-visible,
        button:active {
          border: 1px solid transparent;
          box-shadow: none;
          outline: none;
          background-image: none;
        }
        button.entry-row {
          background: #232634;
          border-radius: 8px;
          padding: 4px 8px;
          min-height: 0;
        }
        button.entry-row:hover {
          background: #2d3145;
        }
        .entry-title {
          color: #f5f5f5;
          font: 600 11px "Adwaita Sans";
        }
        .entry-user {
          color: #aeb6c8;
          font: 10px "Adwaita Sans";
        }
        .entry-icon {
          color: #cba6f7;
          font: 13px "Symbols Nerd Font";
        }
        .copied-label {
          color: #a6e3a1;
        }
        scrollbar slider {
          background: #6c7086;
          border-radius: 9999px;
        }
        """
        provider = Gtk.CssProvider()
        provider.load_from_data(css)
        # popupd swaps this provider in/out on show/hide so the popups'
        # screen-global selectors (*, label, button...) never cross-style
        # each other inside one process.
        self.css_provider = provider
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def position_window(self, width=WINDOW_WIDTH):
        if self.args.center_bar:
            rect = get_focused_output_rect()
            if rect:
                ox, oy, ow, _oh = rect
                x = ox + (ow // 2) - (width // 2)
                y = oy + BAR_HEIGHT - 10
            else:
                x, y = current_pointer_position()
        else:
            x = self.args.x
            y = self.args.y
            if x is None or y is None:
                x, y = current_pointer_position()

        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.LEFT, max(x, 0))
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, max(y, 0))

    def start_bar_watch(self):
        threading.Thread(target=self._bar_watch_worker, daemon=True).start()

    def _bar_watch_worker(self):
        while not self._closing:
            if os.path.exists(ACTIVE_FILE):
                try:
                    active_popup = open(ACTIVE_FILE, "r", encoding="utf-8").read().strip()
                except OSError:
                    active_popup = POPUP_NAME
                if active_popup and active_popup != POPUP_NAME:
                    GLib.idle_add(self.close)
                    return
            if not bar_is_visible():
                GLib.idle_add(self.close)
                return
            time.sleep(0.2)

    # -- sizing ---------------------------------------------------------

    def set_body_height(self, content_height, width=WINDOW_WIDTH):
        window_height = content_height + BODY_HEIGHT_PAD + SHOULDER_H
        self.shell.set_size_request(width, window_height)
        self.set_default_size(width, window_height)
        self.set_size_request(width, window_height)
        self.resize(width, window_height)

    def resize_to_rows(self, row_count: int):
        visible_rows = max(1, min(row_count, VISIBLE_ROWS))
        list_height = min(
            MAX_LIST_HEIGHT,
            visible_rows * ROW_HEIGHT + max(0, visible_rows - 1) * ROW_SPACING,
        )
        self.scroller.set_min_content_height(list_height)
        self.scroller.set_max_content_height(MAX_LIST_HEIGHT)
        self.scroller.set_size_request(-1, list_height)
        self.set_body_height(list_height)

    def _size_auth_view(self):
        # Hug the current auth content (entry, plus the error line only when an
        # error is shown). set_body_height makes the inner area exactly this
        # tall, so the content box's bottom margin (6px) is all that sits below
        # it — matching the entry's 6px left/right gap to the card edge.
        if self.stack.get_visible_child_name() != "auth":
            return GLib.SOURCE_REMOVE
        _min_h, natural_h = self.auth_box.get_preferred_height()
        self.set_body_height(natural_h)
        return GLib.SOURCE_REMOVE

    # -- auth -------------------------------------------------------------

    def show_auth_error(self, message: str):
        if message:
            self.auth_error_label.set_text(message)
            self.auth_error_label.set_no_show_all(False)
            self.auth_error_label.show()
        else:
            self.auth_error_label.set_text("")
            self.auth_error_label.hide()
        self._size_auth_view()

    def set_auth_busy(self, busy: bool):
        self.password_entry.set_sensitive(not busy)
        self.password_entry.set_placeholder_text(
            "unlocking…" if busy else "master password"
        )

    def on_unlock_clicked(self, *_args):
        if self._unlocking:
            return
        password = self.password_entry.get_text()
        if not password:
            return
        if not os.path.isfile(self.database_path):
            self.show_auth_error(f"Database not found: {self.database_path}")
            return
        self._unlocking = True
        self.show_auth_error("")
        self.set_auth_busy(True)
        threading.Thread(target=self._unlock_worker, args=(password,), daemon=True).start()

    def _unlock_worker(self, password: str):
        result = subprocess.run(
            ["keepassxc-cli", "export", self.database_path, "--format=xml", "-q"],
            input=password + "\n",
            capture_output=True,
            text=True,
        )
        GLib.idle_add(self._on_unlock_result, password, result)

    def _on_unlock_result(self, password, result):
        self._unlocking = False
        if self._closing:
            return GLib.SOURCE_REMOVE
        self.set_auth_busy(False)
        if result.returncode != 0:
            self.show_auth_error("Incorrect password or unable to open database")
            self.password_entry.set_text("")
            self.password_entry.grab_focus()
            return GLib.SOURCE_REMOVE
        try:
            entries = parse_recent_entries(result.stdout, self.tag, self.max_entries)
        except ET.ParseError as exc:
            print(f"keepass-popup: failed to parse export: {exc}", flush=True)
            self.show_auth_error("Failed to read database export")
            return GLib.SOURCE_REMOVE

        self._master_password = password
        self.password_entry.set_text("")
        self.populate_entries(entries)
        self.stack.set_visible_child_name("list")
        self.position_window(WINDOW_WIDTH)
        self.resize_to_rows(max(1, len(entries)))
        return GLib.SOURCE_REMOVE

    # -- list ---------------------------------------------------------------

    def clear_rows(self):
        for child in list(self.list_box.get_children()):
            self.list_box.remove(child)

    def populate_entries(self, entries: list[VaultEntry]):
        self.clear_rows()
        if not entries:
            placeholder = Gtk.Label(
                label=f"No entries tagged “{self.tag}”"
            )
            placeholder.set_xalign(0)
            placeholder.get_style_context().add_class("entry-user")
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.get_style_context().add_class("entry-row")
            row.set_size_request(-1, ROW_HEIGHT)
            row.pack_start(placeholder, True, True, 0)
            self.list_box.pack_start(row, False, False, 0)
        else:
            for entry in entries:
                self.list_box.pack_start(self.make_entry_row(entry), False, False, 0)
        self.list_box.show_all()

    def make_entry_row(self, entry: VaultEntry):
        button = Gtk.Button()
        button.get_style_context().add_class("entry-row")
        button.set_relief(Gtk.ReliefStyle.NONE)
        button.set_size_request(-1, ROW_HEIGHT)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.set_valign(Gtk.Align.CENTER)

        text_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        text_row.set_hexpand(True)

        title_label = Gtk.Label(label=entry.title)
        title_label.set_xalign(0)
        title_label.get_style_context().add_class("entry-title")
        title_label.set_ellipsize(Pango.EllipsizeMode.END)
        title_label.set_max_width_chars(14)

        user_label = Gtk.Label(label=entry.username or "—")
        user_label.set_xalign(0)
        user_label.get_style_context().add_class("entry-user")
        user_label.set_ellipsize(Pango.EllipsizeMode.END)
        user_label.set_hexpand(True)

        text_row.pack_start(title_label, False, False, 0)
        text_row.pack_start(user_label, True, True, 0)

        icon_label = Gtk.Label(label=entry.icon)
        icon_label.get_style_context().add_class("entry-icon")

        row.pack_start(text_row, True, True, 0)
        row.pack_end(icon_label, False, False, 0)

        button.add(row)
        button.connect("clicked", lambda *_: self.copy_entry(entry, user_label))
        return button

    def copy_entry(self, entry: VaultEntry, user_label: Gtk.Label):
        if entry.path in self._busy_paths or self._master_password is None:
            return
        self._busy_paths.add(entry.path)
        threading.Thread(
            target=self._clip_worker,
            args=(entry, user_label, self._master_password),
            daemon=True,
        ).start()

    def _clip_worker(self, entry: VaultEntry, user_label, password: str):
        process = subprocess.Popen(
            ["keepassxc-cli", "clip", self.database_path, entry.path,
             str(self.clip_timeout), "-q"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            process.stdin.write(password + "\n")
            process.stdin.flush()
            process.stdin.close()
        except BrokenPipeError:
            pass

        try:
            process.wait(timeout=CLIP_EXIT_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            # Still running past the grace window == clipboard is set;
            # let it hold/clear on its own schedule and reap it here.
            GLib.idle_add(self._on_copy_result, entry, user_label, True, "")
            process.wait()
            return

        stderr = process.stderr.read() if process.stderr else ""
        GLib.idle_add(self._on_copy_result, entry, user_label, False, stderr.strip())

    def _on_copy_result(self, entry, user_label, ok, error):
        self._busy_paths.discard(entry.path)
        if self._closing:
            return GLib.SOURCE_REMOVE
        if not ok:
            print(f"keepass-popup: copy {entry.path!r} failed: {error or 'unknown error'}",
                  flush=True)
            return GLib.SOURCE_REMOVE
        original = entry.username or "—"
        user_label.set_text("Copied!")
        user_label.get_style_context().add_class("copied-label")
        GLib.timeout_add(
            int(COPIED_LABEL_HOLD_SECONDS * 1000),
            self._restore_user_label, user_label, original,
        )
        return GLib.SOURCE_REMOVE

    def _restore_user_label(self, user_label, original):
        if self._closing:
            return GLib.SOURCE_REMOVE
        user_label.get_style_context().remove_class("copied-label")
        user_label.set_text(original)
        return GLib.SOURCE_REMOVE


def main():
    args = parse_args()
    win = KeepassPopup(args)
    signal.signal(signal.SIGTERM, lambda *_: GLib.idle_add(win.close))
    signal.signal(signal.SIGINT, lambda *_: GLib.idle_add(win.close))
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
