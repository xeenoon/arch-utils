#!/usr/bin/env python3
import argparse
import ast
import configparser
import difflib
import json
import math
import os
import shlex
import signal
import subprocess
import threading
import time
import urllib.parse
from dataclasses import dataclass

import cairo
import gi

import openrouter_client

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
gi.require_version("Pango", "1.0")

from gi.repository import Gdk, GLib, Gtk, GtkLayerShell, Pango

GLib.set_prgname("waybar-launcher")


BODY_WIDTH = 360
BODY_HEIGHT_PAD = 12
SIDE_INSET = 24
SHOULDER_H = 22
OUTER_R = 15
BOTTOM_R = OUTER_R / 2
FILLET_R = 10
BAR_HEIGHT = 30
WINDOW_WIDTH = BODY_WIDTH + SIDE_INSET * 2
MIN_CONTENT_HEIGHT = 58
MAX_CONTENT_HEIGHT = 220
MIN_WINDOW_HEIGHT = MIN_CONTENT_HEIGHT + BODY_HEIGHT_PAD + SHOULDER_H
MAX_WINDOW_HEIGHT = MAX_CONTENT_HEIGHT + BODY_HEIGHT_PAD + SHOULDER_H
CONTENT_INSET_X = 6
CONTENT_INSET_Y = 6
TEXT_INSET_X = 8
TEXT_INSET_Y = 8
TEXT_FONT_PT = 8.5
INPUT_PLACEHOLDER = "  "
BAR_ID = "mainbar"
ACTIVE_FILE = f"{os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')}/waybar-popup-active"
POPUP_NAME = "launcher"
# WINDOW_TITLE is what waybar's sway/window module shows when focused.
WINDOW_TITLE = "searchbar"
DAEMON_PID_FILE = f"{os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')}/launcher-popup-daemon.pid"
SHELL_R, SHELL_G, SHELL_B = 0x49 / 255.0, 0x4D / 255.0, 0x64 / 255.0
GOOGLE_SEARCH = "https://www.google.com/search?q="
APP_DIR = os.path.dirname(os.path.abspath(__file__))
# The session-checkpoint Chromium wrapper is only used when the experimental
# session-restore stack was opted into at build time (./build.sh
# --session-restore writes this sentinel). Otherwise launch plain Chromium so
# the launcher does not load the checkpoint extension or accumulate captures.
_STATE_ROOT = os.path.join(
    os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"),
    "desktop-manager",
)
_SESSION_RESTORE_FLAG = os.path.join(_STATE_ROOT, "session-restore.enabled")
if os.path.exists(_SESSION_RESTORE_FLAG):
    CHROMIUM_SESSION_LAUNCHER = os.path.join(
        APP_DIR, "chromium_session", "bin", "chromium-with-session"
    )
else:
    CHROMIUM_SESSION_LAUNCHER = "chromium"
ICON_SEARCH_PATHS = [
    os.path.expanduser("~/.local/share/applications"),
    "/usr/local/share/applications",
    "/usr/share/applications",
]


@dataclass(frozen=True)
class DesktopApp:
    desktop_id: str
    name: str
    icon: str
    exec_line: str
    aliases: tuple[str, ...]


class TrieNode:
    def __init__(self):
        self.children: dict[str, "TrieNode"] = {}
        self.app_ids: set[str] = set()


class PrefixTrie:
    def __init__(self):
        self.root = TrieNode()

    def insert(self, alias: str, app_id: str):
        node = self.root
        for ch in alias:
            node = node.children.setdefault(ch, TrieNode())
            node.app_ids.add(app_id)

    def search_prefix(self, prefix: str) -> set[str]:
        node = self.root
        for ch in prefix:
            node = node.children.get(ch)
            if node is None:
                return set()
        return set(node.app_ids)


SAFE_BINOPS = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
    ast.FloorDiv: lambda a, b: a // b,
    ast.Mod: lambda a, b: a % b,
    ast.Pow: lambda a, b: a**b,
}
SAFE_UNARYOPS = {
    ast.UAdd: lambda a: +a,
    ast.USub: lambda a: -a,
}
SAFE_FUNCS = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sum": sum,
    "pow": pow,
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "log": math.log,
    "log10": math.log10,
    "exp": math.exp,
    "ceil": math.ceil,
    "floor": math.floor,
}
SAFE_NAMES = {
    "pi": math.pi,
    "e": math.e,
    "tau": math.tau,
}


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--x", type=int)
    parser.add_argument("--y", type=int)
    parser.add_argument("--center-bar", action="store_true")
    parser.add_argument("--hosted", action="store_true",
                        help="Window is hosted by popupd; never quit the GTK main loop.")
    parser.add_argument("--daemon", action="store_true",
                        help="Stay running in background; SIGUSR1 toggles visibility.")
    parser.add_argument("--start-hidden", action="store_true",
                        help="With --daemon: don't show the window on start.")
    return parser.parse_args()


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


def sway_set_focus_follows_mouse(enabled: bool):
    # Suspended while the box is visible so hovering another window doesn't
    # yank keyboard focus (and with it ctrl+c/v, enters...) away mid-typing.
    # Explicit clicks still move focus — sway only consults this on hover.
    subprocess.run(
        ["swaymsg", f"focus_follows_mouse {'yes' if enabled else 'no'}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


def sway_bar_show():
    subprocess.run(
        ["swaymsg", f"bar {BAR_ID} hidden_state show"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


def sway_bar_hide():
    subprocess.run(
        ["swaymsg", f"bar {BAR_ID} hidden_state hide"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


def normalize_alias(value: str) -> str:
    return "".join(ch for ch in value.lower() if ch.isalnum())


def load_desktop_apps():
    apps: dict[str, DesktopApp] = {}
    for base in ICON_SEARCH_PATHS:
        if not os.path.isdir(base):
            continue
        for root, _dirs, files in os.walk(base):
            for filename in files:
                if not filename.endswith(".desktop"):
                    continue
                desktop_id = filename
                path = os.path.join(root, filename)
                parser = configparser.ConfigParser(interpolation=None, strict=False)
                try:
                    parser.read(path, encoding="utf-8")
                except Exception:
                    continue
                if "Desktop Entry" not in parser:
                    continue
                entry = parser["Desktop Entry"]
                if entry.get("Type", "Application") != "Application":
                    continue
                if entry.get("Hidden", "").lower() == "true":
                    continue
                if entry.get("NoDisplay", "").lower() == "true":
                    continue
                name = entry.get("Name", "").strip()
                if not name:
                    continue
                icon = entry.get("Icon", "").strip()
                exec_line = entry.get("Exec", "").strip()
                stem = os.path.splitext(filename)[0]
                aliases = {
                    normalize_alias(name),
                    normalize_alias(stem),
                }
                generic_name = entry.get("GenericName", "").strip()
                if generic_name:
                    aliases.add(normalize_alias(generic_name))
                if exec_line:
                    try:
                        exec_first = shlex.split(exec_line)[0]
                        aliases.add(normalize_alias(os.path.basename(exec_first)))
                    except Exception:
                        pass
                aliases = tuple(sorted(alias for alias in aliases if alias))
                if not aliases:
                    continue
                apps[desktop_id] = DesktopApp(
                    desktop_id=desktop_id,
                    name=name,
                    icon=icon,
                    exec_line=exec_line,
                    aliases=aliases,
                )
    return apps


def build_trie(apps: dict[str, DesktopApp]):
    trie = PrefixTrie()
    for app in apps.values():
        for alias in app.aliases:
            trie.insert(alias, app.desktop_id)
    return trie


def app_rank(app: DesktopApp, query: str):
    query_len = len(query)
    exact = query in app.aliases
    shortest_prefix = min((len(alias) for alias in app.aliases if alias.startswith(query)), default=9999)
    starts_name = normalize_alias(app.name).startswith(query)
    return (
        0 if exact else 1,
        0 if starts_name else 1,
        shortest_prefix - query_len,
        len(app.name),
        app.name.lower(),
    )


def launch_desktop_app(app: DesktopApp):
    # gtk-launch would bypass the checkpoint extension for Chromium. Preserve
    # the desktop entry's arguments but replace only its executable.
    if "chromium" in app.desktop_id.casefold() or "chromium" in app.exec_line.casefold():
        try:
            parts = [part for part in shlex.split(app.exec_line) if not part.startswith("%")]
            cmd = [CHROMIUM_SESSION_LAUNCHER, *parts[1:]]
            subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True, ""
        except Exception as exc:
            return False, str(exc)
    result = subprocess.run(
        ["gtk-launch", app.desktop_id],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        return True, ""
    if app.exec_line:
        try:
            cmd = [part for part in shlex.split(app.exec_line) if not part.startswith("%")]
            subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True, ""
        except Exception as exc:
            return False, str(exc)
    return False, result.stderr.strip() or result.stdout.strip() or "launch failed"


def open_google_search(query: str):
    url = GOOGLE_SEARCH + urllib.parse.quote_plus(query)
    # Detach instead of subprocess.run: if chromium isn't already running,
    # run() blocks the GTK main loop until the browser EXITS, leaving the
    # popup and waybar stuck on screen the whole time.
    try:
        subprocess.Popen(
            [CHROMIUM_SESSION_LAUNCHER, "--new-window", url],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True, ""
    except OSError as exc:
        return False, str(exc)


def safe_eval(expr: str):
    tree = ast.parse(expr, mode="eval")

    def eval_node(node):
        if isinstance(node, ast.Expression):
            return eval_node(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float)):
                return node.value
            raise ValueError("unsupported constant")
        if isinstance(node, ast.BinOp) and type(node.op) in SAFE_BINOPS:
            return SAFE_BINOPS[type(node.op)](eval_node(node.left), eval_node(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in SAFE_UNARYOPS:
            return SAFE_UNARYOPS[type(node.op)](eval_node(node.operand))
        if isinstance(node, ast.Name) and node.id in SAFE_NAMES:
            return SAFE_NAMES[node.id]
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in SAFE_FUNCS:
            return SAFE_FUNCS[node.func.id](*(eval_node(arg) for arg in node.args))
        if isinstance(node, ast.List):
            return [eval_node(elt) for elt in node.elts]
        if isinstance(node, ast.Tuple):
            return tuple(eval_node(elt) for elt in node.elts)
        raise ValueError("unsupported expression")

    return eval_node(tree)


def maybe_eval_math(text: str):
    stripped = text.strip()
    if not stripped:
        return None
    if any(ch.isalpha() for ch in stripped):
        allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_")
        tokens = {token for token in stripped if token in allowed}
        if not tokens:
            return None
    try:
        value = safe_eval(stripped)
    except Exception:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value)


def rounded_rect(cr, x, y, w, h, tl, tr, br, bl):
    cr.new_sub_path()
    cr.arc(x + w - tr, y + tr, tr, -math.pi / 2, 0)
    cr.arc(x + w - br, y + h - br, br, 0, math.pi / 2)
    cr.arc(x + bl, y + h - bl, bl, math.pi / 2, math.pi)
    cr.arc(x + tl, y + tl, tl, math.pi, 3 * math.pi / 2)
    cr.close_path()


def set_scroller_content_height(scroller, height: int) -> None:
    """Set equal min/max content heights without violating GTK's invariant."""
    # Clear the old upper bound first. Growing the minimum above the old
    # maximum (or shrinking the maximum below the old minimum) makes GTK
    # reject the update and leaves the scroller with stale constraints.
    scroller.set_max_content_height(-1)
    scroller.set_min_content_height(height)
    scroller.set_max_content_height(height)
    scroller.set_size_request(-1, height)


class WrappingTextView(Gtk.TextView):
    """A text view whose contents cannot widen the fixed launcher shell.

    Gtk.TextView reports a content-dependent minimum width even with
    WORD_CHAR wrapping enabled.  GtkOverlay honors that minimum ahead of the
    overlay child's end margin, which moves the scroller past the shell's
    right edge for a long unbroken query.  The launcher supplies the width;
    returning no intrinsic width here lets GTK allocate that fixed width and
    wrap the buffer inside it.
    """

    def do_get_preferred_width(self):
        return 0, 0

    def do_get_preferred_width_for_height(self, _height):
        return 0, 0


class LauncherPopup(Gtk.Window):
    def __init__(self, args):
        super().__init__(title=WINDOW_TITLE)
        self.args = args
        self._hosted = bool(args.hosted)
        self._daemon = bool(args.daemon)
        self._closing = False
        self._loading = False
        self._loading_tick = 0
        self._loading_timeout_id = None
        self._ai_thread = None
        self._stream_answer = ""
        self._answer_mode = False
        self._suspend_changed = False
        self._last_query = ""
        self._input_placeholder_active = True
        self.last_height = MIN_WINDOW_HEIGHT
        self._shell_height = MIN_WINDOW_HEIGHT
        self.apps = load_desktop_apps()
        self.trie = build_trie(self.apps)
        self.pending_suggestion: DesktopApp | None = None

        self.set_decorated(False)
        self.set_resizable(False)
        self.set_app_paintable(True)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        # The surface is allocated at MAX height permanently. sway 1.12 drops
        # keyboard focus from non-EXCLUSIVE layer surfaces on every layer
        # re-arrange, and resizing the surface triggers one — so growing the
        # box on shift+enter used to send the next keystroke to whatever
        # window the pointer was over. Instead the shell is DRAWN at the
        # current height and the leftover area is transparent+click-through.
        self.set_default_size(WINDOW_WIDTH, MAX_WINDOW_HEIGHT)
        self.set_size_request(WINDOW_WIDTH, MAX_WINDOW_HEIGHT)
        self.set_type_hint(Gdk.WindowTypeHint.POPUP_MENU)
        self.connect("destroy", self.on_destroy)
        self.connect("key-press-event", self.on_window_key_press)
        self.connect("map-event", self.on_map_event)

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)

        # Same layer setup as the wifi/bluetooth/volume popups: TOP layer so
        # the waybar (overlay layer, and hide-mode bars are hoisted to overlay)
        # always draws over our shoulder — the popup blends out from under the
        # bar. ON_DEMAND keyboard (not EXCLUSIVE) so the launcher is non-modal:
        # you can click another window to move focus away and the launcher just
        # persists in the background rather than trapping the keyboard. The cost
        # is that a keyboard-opened launcher ($mod+space) doesn't auto-focus —
        # sway won't hand keyboard focus to a layer surface without a click on
        # it, and EXCLUSIVE (the only mode that would) makes it modal. So you
        # click the box once to start typing. focus_follows_mouse stays
        # suspended while visible (see show_window) so hover can't steal typing.
        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.TOP)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.ON_DEMAND)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.TOP, True)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.LEFT, True)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_hhomogeneous(False)
        self.stack.set_vhomogeneous(False)

        self.input_view = WrappingTextView()
        self.input_view.set_name("launcher-input")
        self.input_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.input_view.set_justification(Gtk.Justification.CENTER)
        self.input_view.set_accepts_tab(False)
        self.input_view.modify_font(Pango.FontDescription(f"Ubuntu {TEXT_FONT_PT}"))
        self.input_view.set_left_margin(TEXT_INSET_X)
        self.input_view.set_right_margin(TEXT_INSET_X)
        self.input_view.set_top_margin(TEXT_INSET_Y)
        self.input_view.set_bottom_margin(TEXT_INSET_Y)
        self.input_view.set_hexpand(True)
        self.input_view.set_vexpand(True)
        white = Gdk.RGBA(1.0, 1.0, 1.0, 1.0)
        self.input_view.override_color(Gtk.StateFlags.NORMAL, white)
        self.input_view.override_color(Gtk.StateFlags.ACTIVE, white)
        self.input_view.override_color(Gtk.StateFlags.PRELIGHT, white)
        self.input_view.override_color(Gtk.StateFlags.SELECTED, white)
        self.input_view.override_color(Gtk.StateFlags.INSENSITIVE, white)
        self.input_view.override_color(Gtk.StateFlags.BACKDROP, white)
        self.input_view.set_cursor_visible(True)
        self.input_view.connect("key-press-event", self.on_input_key_press)
        self.input_view.connect("button-press-event", self.on_input_button_press)
        # Pasting while the placeholder is live must not append after the
        # placeholder spaces — clear it before the default paste handler runs.
        self.input_view.connect(
            "paste-clipboard", lambda *_: self.clear_placeholder_if_needed())
        self.input_buffer = self.input_view.get_buffer()
        self.input_buffer.connect("changed", self.on_buffer_changed)

        self.answer_view = WrappingTextView()
        self.answer_view.set_name("answer-view")
        self.answer_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.answer_view.set_editable(True)
        self.answer_view.set_cursor_visible(True)
        self.answer_view.set_accepts_tab(False)
        self.answer_view.set_left_margin(TEXT_INSET_X)
        self.answer_view.set_right_margin(TEXT_INSET_X)
        self.answer_view.set_top_margin(TEXT_INSET_Y)
        self.answer_view.set_bottom_margin(TEXT_INSET_Y)
        self.answer_view.set_monospace(True)
        self.answer_view.modify_font(Pango.FontDescription(f"Adwaita Mono {TEXT_FONT_PT}"))
        white = Gdk.RGBA(1.0, 1.0, 1.0, 1.0)
        self.answer_view.override_color(Gtk.StateFlags.NORMAL, white)
        self.answer_view.override_color(Gtk.StateFlags.ACTIVE, white)
        self.answer_view.override_color(Gtk.StateFlags.PRELIGHT, white)
        self.answer_view.override_color(Gtk.StateFlags.SELECTED, white)
        self.answer_view.override_color(Gtk.StateFlags.INSENSITIVE, white)
        self.answer_view.override_color(Gtk.StateFlags.BACKDROP, white)
        self.answer_view.connect("key-press-event", self.on_answer_key_press)
        self.answer_view.connect("button-press-event", self.on_answer_button_press)
        self.answer_buffer = self.answer_view.get_buffer()
        self.answer_tags = self._create_answer_tags()

        self.input_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        # The TextView must receive the height measured for its wrapped text.
        # CENTER keeps the box at its one-line natural height and vertically
        # clips the additional display lines inside the taller stack.
        self.input_box.set_valign(Gtk.Align.FILL)
        self.input_box.pack_start(self.input_view, True, True, 0)
        self.answer_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.answer_box.pack_start(self.answer_view, True, True, 0)

        self.stack.add_named(self.input_box, "input")
        self.stack.add_named(self.answer_box, "answer")
        self.stack.set_visible_child_name("input")

        self.scroller = Gtk.ScrolledWindow()
        self.scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        # Persistent (non-overlay) scrollbar: GTK's default overlay scrollbar
        # fades out when idle, so an overflowing query would look like it just
        # spilled past the box with no scrollbar at all. This also matches the
        # styled `scrollbar slider` rule in the popup CSS.
        self.scroller.set_overlay_scrolling(False)
        self.scroller.set_min_content_height(MIN_CONTENT_HEIGHT)
        self.scroller.set_max_content_height(MIN_CONTENT_HEIGHT)
        self.scroller.set_size_request(-1, MIN_CONTENT_HEIGHT)
        self.scroller.add(self.stack)
        self.scroller.get_style_context().add_class("popup-scroller")

        self.status_label = Gtk.Label()
        self.status_label.set_name("status-label")
        self.status_label.set_xalign(0.5)
        self.status_label.set_yalign(0.5)
        self.status_label.set_line_wrap(True)
        self.status_label.set_no_show_all(True)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        # The window is permanently MAX_WINDOW_HEIGHT tall (see above); the
        # content must hug the top of the drawn shell, not float in the
        # middle of the oversized surface.
        content.set_valign(Gtk.Align.START)
        content.set_margin_top(SHOULDER_H + CONTENT_INSET_Y)
        content.set_margin_bottom(CONTENT_INSET_Y)
        content.set_margin_start(SIDE_INSET + CONTENT_INSET_X)
        content.set_margin_end(SIDE_INSET + CONTENT_INSET_X)
        content.pack_start(self.scroller, False, False, 0)
        content.pack_start(self.status_label, False, False, 0)

        self.shell = Gtk.DrawingArea()
        self.shell.set_size_request(WINDOW_WIDTH, MAX_WINDOW_HEIGHT)
        self.shell.connect("draw", self.on_shell_draw)

        overlay = Gtk.Overlay()
        overlay.add(self.shell)
        overlay.add_overlay(content)
        overlay.set_overlay_pass_through(content, False)
        self.add(overlay)

        self.apply_css()
        self.set_placeholder_state()
        self.resize_to_mode()

        self.position_window()
        self._logical_visible = False

        if self._daemon:
            # Daemon keeps the GTK main loop alive across shows; visibility is
            # a plain map/unmap of the layer surface — position is pinned by
            # the layer-shell margins, so there's no re-centering race.
            if not self.args.start_hidden:
                GLib.idle_add(self.show_window)
        else:
            self.show_all()
            self.status_label.hide()
            self._logical_visible = True
            self.start_bar_watch()

    def position_window(self):
        x, y = self.compute_position()
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.LEFT, max(x, 0))
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, max(y, 0))

    def show_window(self):
        # We also show the waybar so the launcher isn't stranded alone; the
        # daemon owns bar visibility because only it knows which side of the
        # toggle we're on (popupctl can't tell over a stateless SIGUSR1).
        self.set_placeholder_state()
        # Re-anchor in case the focused output changed since the last show.
        self.position_window()
        sway_bar_show()
        sway_set_focus_follows_mouse(False)
        self.show_all()
        self.status_label.hide()
        self.input_view.grab_focus()
        if self._input_placeholder_active:
            self.input_buffer.place_cursor(
                self.input_buffer.get_iter_at_offset(1))
        self._logical_visible = True
        return False

    def hide_window(self, hide_bar=True):
        # Reset transient state so a re-show starts clean, then hide the
        # window. Bar visibility depends on WHY we're hiding:
        #   hide_bar=True (default): Escape / focus-out / launch-successful /
        #                            explicit close — user is dismissing.
        #   hide_bar=False: another popup is taking over — keep the bar up so
        #                   the incoming popup doesn't have to bar_show and
        #                   we avoid a hide/show flash.
        if self._answer_mode:
            self.switch_to_input(clear=True)
        self.set_placeholder_state()
        self.status_label.hide()
        self.hide()
        sway_set_focus_follows_mouse(True)
        if hide_bar:
            sway_bar_hide()
        self._logical_visible = False

    def toggle_visibility(self):
        if self._daemon:
            if self._logical_visible:
                self.hide_window()
            else:
                self.show_window()
        else:
            # Non-daemon fallback (unused by popupctl but kept for one-shot).
            if self.get_visible():
                self.hide()
            else:
                self.show_all()

    def dismiss(self):
        # Escape / successful action: daemon hides, one-shot quits.
        if self._daemon:
            self.hide_window()
        else:
            self.close()

    def on_map_event(self, *_args):
        # Fires on every map (each daemon show remaps the layer surface).
        # Route GTK focus into the input widget so that, once the surface has
        # keyboard focus, typing goes to the box.
        self._apply_input_shape()
        self.input_view.grab_focus()
        if self._input_placeholder_active:
            self.input_buffer.place_cursor(
                self.input_buffer.get_iter_at_offset(1))
        return False

    def focus_input(self):
        self.input_view.grab_focus()
        if self._input_placeholder_active:
            iter_ = self.input_buffer.get_iter_at_offset(1)
            self.input_buffer.place_cursor(iter_)
        else:
            self.input_buffer.place_cursor(self.input_buffer.get_end_iter())
        return False

    def _create_answer_tags(self):
        table = self.answer_buffer.get_tag_table()
        tags = {}
        tags["base"] = self.answer_buffer.create_tag(
            "base",
            foreground="#ffffff",
            family="Adwaita Mono",
            size_points=TEXT_FONT_PT,
        )
        tags["bold"] = self.answer_buffer.create_tag(
            "bold",
            foreground="#ffffff",
            family="Adwaita Mono",
            weight=Pango.Weight.BOLD,
            size_points=TEXT_FONT_PT,
        )
        tags["italic"] = self.answer_buffer.create_tag(
            "italic",
            foreground="#ffffff",
            family="Adwaita Mono",
            style=Pango.Style.ITALIC,
            size_points=TEXT_FONT_PT,
        )
        tags["code"] = self.answer_buffer.create_tag(
            "code",
            foreground="#f5e0dc",
            family="Adwaita Mono",
            paragraph_background="#11131c",
            size_points=TEXT_FONT_PT,
        )
        tags["muted"] = self.answer_buffer.create_tag(
            "muted",
            foreground="#bac2de",
            family="Adwaita Mono",
            size_points=TEXT_FONT_PT,
        )
        return tags

    def set_placeholder_state(self):
        self._suspend_changed = True
        self._input_placeholder_active = True
        self.input_buffer.set_text(INPUT_PLACEHOLDER)
        self._suspend_changed = False
        self.resize_to_mode()

    def clear_placeholder_if_needed(self):
        if not self._input_placeholder_active:
            return
        self._suspend_changed = True
        self._input_placeholder_active = False
        self.input_buffer.set_text("")
        self._suspend_changed = False

    def on_destroy(self, *_args):
        self._closing = True
        if self._logical_visible:
            # Don't strand the compositor with hover-focus disabled.
            sway_set_focus_follows_mouse(True)
        if self._loading_timeout_id is not None:
            GLib.source_remove(self._loading_timeout_id)
            self._loading_timeout_id = None
        if not self._hosted:
            Gtk.main_quit()

    def on_shell_draw(self, widget, cr):
        alloc = widget.get_allocation()
        w = float(alloc.width)

        cr.save()
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.restore()

        # Draw at the logical height only; the rest of the fixed-size
        # surface stays transparent (and click-through via input shape).
        self._path_shell(cr, w, float(self._shell_height))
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
        * {
            font-family: "Ubuntu";
            color: #d9e0ee;
        }
        textview, textview text, #launcher-input, #launcher-input text {
            background: transparent;
            color: #ffffff;
            font-size: 8.5pt;
        }
        textview, #launcher-input {
            caret-color: #ffffff;
            -GtkWidget-cursor-color: #ffffff;
            -GtkWidget-secondary-cursor-color: #ffffff;
        }
        #launcher-input text {
            caret-color: #ffffff;
            -GtkWidget-cursor-color: #ffffff;
            -GtkWidget-secondary-cursor-color: #ffffff;
        }
        #answer-view, #answer-view text {
            background: transparent;
            color: #ffffff;
            font-size: 8.5pt;
        }
        #answer-view, #answer-view text {
            caret-color: #ffffff;
            -GtkWidget-cursor-color: #ffffff;
            -GtkWidget-secondary-cursor-color: #ffffff;
        }
        #answer-label {
            font-size: 8.5pt;
            color: #ffffff;
        }
        #status-label {
            font-size: 8.5pt;
            color: #bac2de;
        }
        scrolledwindow.popup-scroller {
            background: #1f2230;
            border-radius: 12px;
            padding: 0;
        }
        scrolledwindow.popup-scroller viewport {
            background: transparent;
        }
        scrolledwindow.popup-scroller scrollbar slider {
            min-width: 6px;
            background: #7f849c;
            border-radius: 999px;
        }
        scrolledwindow.popup-scroller scrollbar trough {
            background: transparent;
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

    def compute_position(self):
        if self.args.x is not None and self.args.y is not None:
            x, y = self.args.x, self.args.y
        elif self.args.center_bar:
            rect = get_focused_output_rect()
            if rect:
                ox, oy, ow, _oh = rect
                x = ox + (ow - WINDOW_WIDTH) // 2
                y = oy + BAR_HEIGHT - 10
            else:
                px, py = current_pointer_position()
                x = px - WINDOW_WIDTH // 2
                y = py + 2
        else:
            px, py = current_pointer_position()
            x = px - WINDOW_WIDTH // 2
            y = py + 2
        return max(0, x), max(0, y)

    def start_bar_watch(self):
        def worker():
            while not self._closing:
                active_popup = ""
                if os.path.exists(ACTIVE_FILE):
                    try:
                        active_popup = open(ACTIVE_FILE, "r", encoding="utf-8").read().strip()
                    except OSError:
                        active_popup = ""
                if active_popup and active_popup != POPUP_NAME:
                    GLib.idle_add(self.destroy)
                    return
                if not bar_is_visible():
                    GLib.idle_add(self.destroy)
                    return
                time.sleep(0.1)

        threading.Thread(target=worker, daemon=True).start()

    def resize_to_mode(self):
        # NEVER resize the mapped layer surface (see the comment in
        # __init__): only the drawn shell height and the input region change.
        target = self.measure_visible_child_height()
        content_height = max(MIN_CONTENT_HEIGHT, min(MAX_CONTENT_HEIGHT, target))
        window_height = content_height + BODY_HEIGHT_PAD + SHOULDER_H
        set_scroller_content_height(self.scroller, content_height)
        # AUTOMATIC in both modes: the search input can also outgrow
        # MAX_CONTENT_HEIGHT (long/many-line query), and it must scroll rather
        # than spill past the padding at the bottom of the shell.
        self.scroller.set_policy(
            Gtk.PolicyType.NEVER,
            Gtk.PolicyType.AUTOMATIC,
        )
        self._shell_height = window_height
        self.last_height = window_height
        self.shell.queue_draw()
        self._apply_input_shape()

    def _apply_input_shape(self):
        # Clicks below the drawn shell must fall through to the windows
        # underneath — the surface itself extends to MAX_WINDOW_HEIGHT.
        gdk_window = self.get_window()
        if gdk_window is None:
            return
        region = cairo.Region(
            cairo.RectangleInt(0, 0, WINDOW_WIDTH, self._shell_height))
        gdk_window.input_shape_combine_region(region, 0, 0)

    def measure_visible_child_height(self):
        width_px = BODY_WIDTH - (CONTENT_INSET_X * 2) - (TEXT_INSET_X * 2)
        if self._answer_mode:
            text = self.get_answer_text() or " "
            layout = self.answer_view.create_pango_layout(text)
        else:
            text = ("" if self._input_placeholder_active else self.get_input_text()) or " "
            layout = self.input_view.create_pango_layout(text)
        layout.set_width(width_px * Pango.SCALE)
        layout.set_wrap(Pango.WrapMode.WORD_CHAR)
        _w, h = layout.get_pixel_size()
        return max(MIN_CONTENT_HEIGHT, min(MAX_CONTENT_HEIGHT, h + (TEXT_INSET_Y * 2)))

    def get_input_text(self):
        start, end = self.input_buffer.get_bounds()
        text = self.input_buffer.get_text(start, end, True)
        if self._input_placeholder_active and text == INPUT_PLACEHOLDER:
            return ""
        return text

    def set_input_text(self, text: str):
        if not text:
            self.set_placeholder_state()
            return
        self._suspend_changed = True
        self._input_placeholder_active = False
        self.input_buffer.set_text(text)
        self._suspend_changed = False
        end = self.input_buffer.get_end_iter()
        self.input_buffer.place_cursor(end)
        self.resize_to_mode()

    def get_answer_text(self):
        start, end = self.answer_buffer.get_bounds()
        return self.answer_buffer.get_text(start, end, True)

    def on_buffer_changed(self, _buffer):
        if self._suspend_changed:
            return
        if self._answer_mode:
            self.switch_to_input(clear=False)
        self.clear_status()
        self.clear_suggestion()
        self.resize_to_mode()

    def on_input_key_press(self, _widget, event):
        keyval = event.keyval
        state = event.state
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)

        if keyval == Gdk.KEY_Escape:
            self.dismiss()
            return True
        # Shifted keys (capital letters!) must clear the placeholder too —
        # only chords like ctrl+c/ctrl+v leave it alone.
        printable = Gdk.keyval_to_unicode(keyval)
        if printable and not ctrl:
            self.clear_placeholder_if_needed()
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            if shift:
                return False
            if ctrl:
                self.submit_to_ai()
            else:
                self.submit_query()
            return True
        return False

    def on_input_button_press(self, *_args):
        self.input_view.grab_focus()
        return False

    def on_window_key_press(self, _widget, event):
        if not self._answer_mode:
            return False
        keyval = event.keyval
        if keyval == Gdk.KEY_Escape:
            self.dismiss()
            return True
        return False

    def on_answer_key_press(self, _widget, event):
        keyval = event.keyval
        state = event.state
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
        if keyval == Gdk.KEY_Escape:
            self.dismiss()
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            if shift:
                return False
            if ctrl:
                self.submit_to_ai(self.get_answer_text().strip())
            else:
                self.submit_query(self.get_answer_text().strip())
            return True
        return False

    def on_answer_button_press(self, *_args):
        self.answer_view.grab_focus()
        return False

    def seed_input_character(self, text: str):
        self.set_input_text(text)
        self.input_view.grab_focus()
        return False

    def clear_status(self):
        self.status_label.set_text("")
        self.status_label.hide()

    def set_status(self, text: str):
        self.status_label.set_text(text)
        self.status_label.show()

    def clear_suggestion(self):
        self.pending_suggestion = None

    def show_answer(self, text: str):
        self.render_answer_markdown(text)
        self._answer_mode = True
        self.stack.set_visible_child_name("answer")
        self.clear_suggestion()
        self.resize_to_mode()
        self.answer_view.grab_focus()
        self.answer_buffer.place_cursor(self.answer_buffer.get_end_iter())

    def focus_answer(self):
        self.answer_view.grab_focus()
        self.answer_buffer.place_cursor(self.answer_buffer.get_end_iter())
        return False

    def switch_to_input(self, clear: bool):
        self._answer_mode = False
        self.stack.set_visible_child_name("input")
        if clear:
            self.set_input_text("")
        self.resize_to_mode()
        self.input_view.grab_focus()

    def pick_prefix_match(self, query: str):
        normalized = normalize_alias(query)
        if not normalized:
            return None
        matches = self.trie.search_prefix(normalized)
        if not matches:
            return None
        ranked = sorted((self.apps[app_id] for app_id in matches), key=lambda app: app_rank(app, normalized))
        return ranked[0] if ranked else None

    def pick_typo_suggestion(self, query: str):
        normalized = normalize_alias(query)
        if len(normalized) < 3:
            return None
        best_score = 0.0
        best_app = None
        for app in self.apps.values():
            for alias in app.aliases:
                if len(alias) < len(normalized):
                    continue
                candidate = alias[: len(normalized)]
                score = difflib.SequenceMatcher(None, normalized, candidate).ratio()
                if score > best_score:
                    best_score = score
                    best_app = app
        if best_score >= 0.74:
            return best_app
        return None

    def launch_app(self, app: DesktopApp):
        ok, message = launch_desktop_app(app)
        if ok:
            self.dismiss()
        else:
            self.set_status(f"Failed to launch {app.name}: {message}")

    def submit_query(self, text: str | None = None):
        if self._loading:
            return
        if text is None:
            text = self.get_input_text().strip()
        if not text:
            return
        if self.pending_suggestion and self._last_query == text:
            self.launch_app(self.pending_suggestion)
            return

        math_result = maybe_eval_math(text)
        if math_result is not None:
            self.show_answer(math_result)
            return

        prefix_match = self.pick_prefix_match(text)
        if prefix_match is not None:
            self.launch_app(prefix_match)
            return

        suggestion = self.pick_typo_suggestion(text)
        if suggestion is not None:
            self.pending_suggestion = suggestion
            self._last_query = text
            self.set_status(f"Did you mean {suggestion.name}? Press Enter to launch.")
            return

        ok, message = open_google_search(text)
        if ok:
            self.dismiss()
        else:
            self.set_status(f"Failed to open Chromium: {message}")

    def loading_frame(self):
        return f"Thinking{'.' * ((self._loading_tick % 3) + 1)}"

    def _insert_answer(self, text: str, *tag_names: str):
        end = self.answer_buffer.get_end_iter()
        tags = [self.answer_tags[name] for name in (tag_names or ("base",))]
        self.answer_buffer.insert_with_tags(end, text, *tags)

    def render_answer_markdown(self, text: str):
        self.answer_buffer.set_text("")
        lines = text.splitlines()
        in_code = False
        for index, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("```"):
                in_code = not in_code
                continue
            if in_code:
                self._insert_answer(line, "code")
            else:
                self._render_markdown_line(line)
            if index < len(lines) - 1:
                self._insert_answer("\n", "base")

    def _render_markdown_line(self, line: str):
        if not line:
            self._insert_answer("", "base")
            return
        if line.lstrip().startswith(("- ", "* ", "+ ")):
            self._insert_answer("• ", "muted")
            self._render_inline_markdown(line.lstrip()[2:])
            return
        if line.lstrip().startswith(tuple(f"{i}. " for i in range(1, 10))):
            self._render_inline_markdown(line)
            return
        if line.startswith(">"):
            self._insert_answer("│ ", "muted")
            self._render_inline_markdown(line[1:].lstrip())
            return
        if line.startswith("#"):
            self._render_inline_markdown(line.lstrip("#").strip(), default_tag="bold")
            return
        self._render_inline_markdown(line)

    def _render_inline_markdown(self, text: str, default_tag: str = "base"):
        i = 0
        while i < len(text):
            if text.startswith("**", i):
                end = text.find("**", i + 2)
                if end != -1:
                    self._insert_answer(text[i + 2:end], "bold")
                    i = end + 2
                    continue
            if text.startswith("`", i):
                end = text.find("`", i + 1)
                if end != -1:
                    self._insert_answer(text[i + 1:end], "code")
                    i = end + 1
                    continue
            if text.startswith("*", i):
                end = text.find("*", i + 1)
                if end != -1:
                    self._insert_answer(text[i + 1:end], "italic")
                    i = end + 1
                    continue
            next_mark = len(text)
            for token in ("**", "`", "*"):
                pos = text.find(token, i)
                if pos != -1:
                    next_mark = min(next_mark, pos)
            if next_mark == i:
                self._insert_answer(text[i], default_tag)
                i += 1
                continue
            self._insert_answer(text[i:next_mark], default_tag)
            i = next_mark

    def start_loading(self):
        self._loading = True
        self._loading_tick = 0
        self.clear_status()
        self.clear_suggestion()
        self.show_answer(self.loading_frame())
        if self._loading_timeout_id is not None:
            GLib.source_remove(self._loading_timeout_id)
        self._loading_timeout_id = GLib.timeout_add(300, self.on_loading_tick)

    def stop_loading(self):
        self._loading = False
        if self._loading_timeout_id is not None:
            GLib.source_remove(self._loading_timeout_id)
            self._loading_timeout_id = None

    def on_loading_tick(self):
        if self._closing or not self._loading:
            return False
        self._loading_tick += 1
        self.render_answer_markdown(self.loading_frame())
        self.resize_to_mode()
        return True

    def submit_to_ai(self, text: str | None = None):
        if self._loading:
            return
        if text is None:
            text = self.get_input_text().strip()
        if not text:
            return
        self._last_query = text
        self.set_input_text("")
        self._stream_answer = ""
        self.start_loading()

        def worker():
            try:
                answer = openrouter_client.query(
                    text,
                    on_delta=lambda delta: GLib.idle_add(self.on_ai_delta, delta),
                )
                GLib.idle_add(self.on_ai_answer, answer)
            except Exception as exc:
                GLib.idle_add(self.on_ai_error, str(exc))

        self._ai_thread = threading.Thread(target=worker, daemon=True)
        self._ai_thread.start()

    def on_ai_delta(self, delta: str):
        # First delta: stop the loading animation, but leave
        # self._loading set so re-submits stay blocked until the turn ends.
        if self._loading_timeout_id is not None:
            GLib.source_remove(self._loading_timeout_id)
            self._loading_timeout_id = None
        if not self._answer_mode:
            return False  # dismissed mid-stream; drop stale deltas
        self._stream_answer += delta
        self.render_answer_markdown(self._stream_answer)
        self.resize_to_mode()
        return False

    def on_ai_answer(self, answer: str):
        self.stop_loading()
        self.show_answer(answer)
        return False

    def on_ai_error(self, error: str):
        self.stop_loading()
        self.show_answer(f"Qwen error:\n{error}")
        return False


def main():
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    signal.signal(signal.SIGTERM, lambda *_args: GLib.idle_add(Gtk.main_quit))
    args = parse_args()
    win = LauncherPopup(args)

    if args.daemon:
        # SIGUSR1 toggles visibility (user pressed the shortcut / clicked the
        # search button). SIGUSR2 = hide because ANOTHER popup is taking over
        # — keep the bar up so the incoming popup doesn't have to bar_show
        # and we avoid a flicker. GLib.idle_add hops back to the GTK main
        # thread (signal handlers can't touch GTK directly).
        signal.signal(
            signal.SIGUSR1,
            lambda *_args: GLib.idle_add(win.toggle_visibility),
        )
        signal.signal(
            signal.SIGUSR2,
            lambda *_args: GLib.idle_add(win.hide_window, False),
        )
        try:
            with open(DAEMON_PID_FILE, "w", encoding="utf-8") as fh:
                fh.write(f"{os.getpid()}\n")
        except OSError:
            pass
        try:
            Gtk.main()
        finally:
            try:
                if os.path.exists(DAEMON_PID_FILE):
                    with open(DAEMON_PID_FILE, "r", encoding="utf-8") as fh:
                        if fh.read().strip() == str(os.getpid()):
                            os.remove(DAEMON_PID_FILE)
            except OSError:
                pass
    else:
        win.show_all()
        Gtk.main()


if __name__ == "__main__":
    main()
