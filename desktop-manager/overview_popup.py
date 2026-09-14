#!/usr/bin/env python3
"""$mod+Tab: the desktop zooms out into a carousel of desktops.

Each item on the wheel is one workspace drawn as its actual tiling grid —
every window a tile in its real split geometry, nested splits and floating
windows included. The carousel steps between desktops; the windows inside
the centred desktop are picked with up/down.

Opening it does not cut to a new screen. The workspace you are on is
already filling it, 1:1, and then scales down into the centre of the wheel
while its neighbours slide in either side. The tile gutters and corner
rounding animate up from zero, so the first frame is a seamless image of
your desktop that visibly comes apart into its splits as it pulls back.

A tile is filled one of two ways, decided per window, never per workspace:

  - from the workspace's cached screenshot, clipped to that window's own
    rect, when a shot exists (see workspace_shots.py for why the shot is
    remembered rather than live, and why a settled screen's cache still
    matches it exactly);
  - otherwise from the app's icon and title, which needs no compositor,
    no screenshot tool and no prior visit to that workspace.

That second path is the one that runs when grim is missing, when the icon
theme is thin, on a workspace you have not opened this session, or on the
very first run before any cache exists. It is the normal case, not an
error case, so it is drawn to look deliberate.

Rust-port notes: every geometry decision is a free function of (distance,
output size, animation t) with no widget state, so the view is a pure fn
of (workspaces, offset, open_t, selection) plus one blit per tile.
"""

from __future__ import annotations

import argparse
import math
import signal
import subprocess
import threading
import time

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("GtkLayerShell", "0.1")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import (Gdk, GdkPixbuf, Gio, GLib, Gtk, GtkLayerShell,
                           Pango, PangoCairo)

import workspace_shots
from workspace_shots import ShotCache, Window, Workspace

# -- palette (Catppuccin Mocha, same surfaces as the other popups) ------
SCRIM_RGB = (0x11 / 255, 0x11 / 255, 0x1b / 255)
SCRIM_ALPHA = 0.97
CARD_RGB = (0x18 / 255, 0x18 / 255, 0x25 / 255)
TILE_RGB = (0x1e / 255, 0x1e / 255, 0x2e / 255)
BORDER_RGB = (0x45 / 255, 0x47 / 255, 0x5a / 255)
ACCENT_RGB = (0xcb / 255, 0xa6 / 255, 0xf7 / 255)
LIVE_RGB = (0xa6 / 255, 0xe3 / 255, 0xa1 / 255)
TEXT_RGB = (0xcd / 255, 0xd6 / 255, 0xf4 / 255)
MUTED_RGB = (0x7f / 255, 0x84 / 255, 0x9c / 255)

# -- carousel geometry, all fractions of the output ---------------------
CENTER_W_FRAC = 0.50
# Cards spread by an exponential that asymptotes to SPREAD_FRAC of the
# output width rather than by a fixed step. A fixed step is a filmstrip:
# the third card either flies off the screen or the first two are squeezed
# to nothing. Compressing outward is what makes a wheel — distant desktops
# pile up at the edges, still visible, each tucked behind its neighbour.
SPREAD_FRAC = 0.42
SPREAD_DECAY = 1.1
SCALE_FALLOFF = 0.24
MIN_SCALE = 0.42
ALPHA_FALLOFF = 0.34
MIN_ALPHA = 0.16
ARC_DROP_FRAC = 0.018    # side cards sink slightly: the curve of the wheel
CULL_DISTANCE = 3.4

HEADER_HEIGHT = 56
LABEL_HEIGHT = 24
CARD_RADIUS = 10
TILE_RADIUS = 6
TILE_GAP = 3             # gutter between window tiles, at full zoom-out

# -- animation ----------------------------------------------------------
OPEN_S = 0.26            # desktop-to-carousel zoom out
WHEEL_TAU = 0.075        # exponential time constant for wheel travel
ENTRY_SLIDE_FRAC = 0.22  # how far out neighbours start, as a frac of width
ENTRY_GROW = 1.06        # scale the centre card enters at when not zooming

# -- scrolling ----------------------------------------------------------
# Scroll units per desktop, per device. These cannot be one number: a
# mouse wheel notch arrives as a smooth delta of exactly 1.0, so its rate
# has to be 1.0 for one notch to mean one desktop, and anything larger
# makes the first notch of every gesture do nothing. A trackpad sends a
# dense stream of fractions that add up far faster than anyone can aim,
# so it gets its own, slower rate.
WHEEL_UNITS_PER_DESKTOP = 1.0
TRACKPAD_UNITS_PER_DESKTOP = 3.0
# GDK_SMOOTH_SCROLL_MASK delivers smooth events *in addition to* the
# legacy up/down/left/right ones, so a single wheel notch arrives twice.
# Once any smooth event is seen, discrete ones are ignored for this long
# — they are the same physical motion counted a second time.
DISCRETE_SUPPRESS_S = 0.5
# A pause this long starts a fresh gesture, so leftover fractions from an
# earlier swipe cannot add up into a surprise step later.
SCROLL_IDLE_RESET_S = 0.3

# -- icon fallback ------------------------------------------------------
ICON_LOAD_PX = 128       # loaded once at this size, scaled down per tile
ICON_TILE_FRAC = 0.34    # icon edge as a fraction of the tile's short side
ICON_MAX_PX = 64
GENERIC_ICON = "application-x-executable"


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dummy", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--hosted", action="store_true")
    parser.add_argument("--x", type=int)
    parser.add_argument("--y", type=int)
    parser.add_argument("--center-bar", action="store_true")
    return parser.parse_args()


DUMMY_WORKSPACES = [
    Workspace("1", 1, "eDP-1", (0, 0, 1280, 800), False, False, [
        Window(11, "firefox", "Redesign Waybar Workflow", (9, 9, 1262, 782), False)]),
    Workspace("2", 2, "eDP-1", (0, 0, 1280, 800), False, False, [
        Window(21, "foot", "~/repos/desktop-manager", (9, 9, 627, 386), False),
        Window(22, "code", "overview_popup.py", (9, 405, 627, 386), False),
        Window(23, "chromium", "Sway IPC docs", (645, 9, 626, 782), False)]),
    Workspace("3", 3, "eDP-1", (0, 0, 1280, 800), True, True, [
        Window(31, "foot", "gameport", (9, 9, 1262, 782), True)]),
    Workspace("4", 4, "eDP-1", (0, 0, 1280, 800), False, False, []),
    Workspace("5", 5, "eDP-1", (0, 0, 1280, 800), False, False, [
        Window(51, "chromium", "VGA USB Adapter Advice", (9, 9, 1262, 782), False)]),
]


# -- pure geometry ------------------------------------------------------

def ease_out_cubic(t: float) -> float:
    t = min(1.0, max(0.0, t))
    return 1 - (1 - t) ** 3


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def card_scale(distance: float) -> float:
    return max(MIN_SCALE, 1.0 - SCALE_FALLOFF * abs(distance))


def card_alpha(distance: float) -> float:
    return max(MIN_ALPHA, 1.0 - ALPHA_FALLOFF * abs(distance))


def spread(distance: float, out_w: int) -> float:
    """Horizontal offset from the wheel centre, compressing outward.

    Approaches SPREAD_FRAC * out_w as |distance| grows, so every card
    stays on screen however far round the wheel it is, and the gaps
    between them shrink with distance the way a real wheel's would."""
    reach = out_w * SPREAD_FRAC
    return math.copysign(reach * (1 - math.exp(-abs(distance) / SPREAD_DECAY)),
                         distance)


def settled_slot(distance: float, out_w: int, out_h: int) -> tuple:
    """Where a card sits on the wheel once the open animation is done.

    `distance` is how far it is from the centre in desktops, as a float —
    mid-travel it is fractional, which is what makes the whole wheel glide
    as one instead of cards teleporting between slots. Returns the card
    rect (x, y, w, h); the label sits under it.
    """
    center_w = out_w * CENTER_W_FRAC
    center_h = center_w * (out_h / out_w if out_w else 0.625)
    scale = card_scale(distance)
    w, h = center_w * scale, center_h * scale
    cx = out_w / 2 + spread(distance, out_w)
    cy = HEADER_HEIGHT + (out_h - HEADER_HEIGHT) / 2 - LABEL_HEIGHT / 2
    cy += abs(distance) * out_h * ARC_DROP_FRAC
    return (cx - w / 2, cy - h / 2, w, h)


def opening_slot(distance: float, out_w: int, out_h: int, t: float,
                 from_desktop: bool = True) -> tuple:
    """The card's rect part-way through the open animation.

    At t=0 the centre card covers the whole output — the frame that has to
    be indistinguishable from the live desktop — and the neighbours are
    parked offscreen. At t=1 everything is on its settled slot.

    `from_desktop` is False when the workspace you are on is not on the
    wheel at all (the ytmcli player sits on workspace 0, which the
    overview does not list). There is then no desktop to zoom out of, so
    the centre card must not claim to be one: it scales in like a card
    instead, which is honest about showing you somewhere else.
    """
    eased = ease_out_cubic(t)
    x, y, w, h = settled_slot(distance, out_w, out_h)
    if abs(distance) < 0.001:
        if from_desktop:
            return (lerp(0, x, eased), lerp(0, y, eased),
                    lerp(out_w, w, eased), lerp(out_h, h, eased))
        grow = lerp(ENTRY_GROW, 1.0, eased)
        return (x + w * (1 - grow) / 2, y + h * (1 - grow) / 2, w * grow, h * grow)
    slide = math.copysign(out_w * ENTRY_SLIDE_FRAC, distance)
    return (x + slide * (1 - eased), y, w, h)


def opening_alpha(distance: float, t: float, from_desktop: bool = True) -> float:
    """The centre card is fully opaque from the first frame — it *is* the
    desktop. The neighbours fade in behind it, and so does the centre when
    there was no desktop to zoom out of."""
    if abs(distance) < 0.001:
        return 1.0 if from_desktop else ease_out_cubic(t)
    return card_alpha(distance) * ease_out_cubic(t)


def wheel_distance(index: int, offset: float, count: int) -> float:
    """Signed distance from the wheel centre, taking the short way round.

    The carousel wraps, so from the last desktop the next one is the first
    — travelling forwards, not all the way back through the middle."""
    if count <= 0:
        return 0.0
    raw = (index - offset) % count
    return raw - count if raw > count / 2 else raw


def shortest_step(current: float, target: int, count: int) -> float:
    """Offset that reaches `target` by the shorter arc, which may mean
    running past the ends and letting the wrap in wheel_distance do the
    rest."""
    if count <= 0:
        return float(target)
    delta = (target - current) % count
    if delta > count / 2:
        delta -= count
    return current + delta


def map_rect(win_rect: tuple, out_rect: tuple, area: tuple) -> tuple:
    """Window geometry -> card coords. Both rects are in the same logical
    output space, so this is a straight proportional map, and the tiling
    (including nested splits) survives it unchanged."""
    ox, oy, ow, oh = out_rect
    ax, ay, aw, ah = area
    if ow <= 0 or oh <= 0:
        return area
    wx, wy, ww, wh = win_rect
    return (ax + (wx - ox) / ow * aw, ay + (wy - oy) / oh * ah,
            max(2.0, ww / ow * aw), max(2.0, wh / oh * ah))


def scroll_units(is_touchpad, delta: float) -> float:
    """How much scrolling makes one desktop, for the device in hand.

    `is_touchpad` is None when GDK cannot name the source device. The
    fallback then leans on the shape of the data: a wheel notch is
    delivered as exactly 1.0, while a touchpad emits fractions, so a
    whole-unit delta is treated as a wheel.
    """
    if is_touchpad is None:
        is_touchpad = abs(delta) < 1.0
    return TRACKPAD_UNITS_PER_DESKTOP if is_touchpad else WHEEL_UNITS_PER_DESKTOP


def accumulate_scroll(carry: float, dx: float, dy: float, since_last: float,
                      units: float = WHEEL_UNITS_PER_DESKTOP) -> tuple:
    """Fold one smooth-scroll event into a pending desktop step count.

    Returns (whole desktops to move, carry to keep). Both axes drive the
    same wheel — a trackpad swiped sideways and one swiped down mean the
    same thing here — so the larger component wins rather than the two
    summing, which would make a diagonal swipe travel twice as far.

    A pause longer than SCROLL_IDLE_RESET_S starts a fresh gesture, and so
    does a reversal, so the wheel turns back the instant you push the
    other way instead of first paying off the carry you had built up.
    """
    delta = dx if abs(dx) > abs(dy) else dy
    if since_last > SCROLL_IDLE_RESET_S or (carry and delta and
                                            (carry > 0) != (delta > 0)):
        carry = 0.0
    carry += delta
    steps = int(carry / units) if units else 0
    return steps, carry - steps * units


def humanize_age(seconds: float) -> str:
    """Card footer text for how stale a preview is."""
    if seconds == float("inf"):
        return "no preview"
    if seconds < 45:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)}m ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h ago"
    return "older"


def icon_candidates(app_id: str) -> list:
    """Icon names to try for a sway app_id, best first.

    An app_id is not an icon name. Chromium reports "chromium" and that
    happens to work, but a GTK app reports a reverse-DNS id like
    "dev.ytmcli.gui.hybrid" whose icon may be installed under the whole
    id, its last segment, or a lowercased spelling of either. These are
    all cheap theme lookups, so try the plausible ones rather than
    dropping straight to a generic glyph.
    """
    if not app_id or app_id == "?":
        return [GENERIC_ICON]
    seen, names = set(), []
    for name in (app_id, app_id.lower(), app_id.split(".")[-1],
                 app_id.split(".")[-1].lower(), app_id.split("-")[0].lower(),
                 GENERIC_ICON):
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return names


_icon_cache = {}


def load_icon(app_id: str, size: int = ICON_LOAD_PX):
    """Best icon for an app_id, or None. Never raises: a thin icon theme
    is an expected condition, and the tile falls back to text."""
    if app_id in _icon_cache:
        return _icon_cache[app_id]
    pixbuf = None
    try:
        theme = Gtk.IconTheme.get_default()
    except Exception:
        theme = None
    if theme is not None:
        for name in icon_candidates(app_id):
            try:
                if theme.has_icon(name):
                    pixbuf = theme.load_icon(name, size,
                                             Gtk.IconLookupFlags.FORCE_SIZE)
                    if pixbuf is not None:
                        break
            except (GLib.Error, OSError):
                continue
    if pixbuf is None and theme is not None:
        # The desktop entry can name an icon unrelated to the app_id.
        for entry in (f"{app_id}.desktop", f"{app_id.lower()}.desktop"):
            try:
                info = Gio.DesktopAppInfo.new(entry)
                icon = info.get_icon() if info is not None else None
                names = icon.get_names() if hasattr(icon, "get_names") else []
                for name in names:
                    if theme.has_icon(name):
                        pixbuf = theme.load_icon(name, size,
                                                 Gtk.IconLookupFlags.FORCE_SIZE)
                        break
            except (GLib.Error, OSError, TypeError):
                continue
            if pixbuf is not None:
                break
    _icon_cache[app_id] = pixbuf
    return pixbuf


# A 1px round trip: net displacement zero, invisible on screen, but it is
# motion as far as the compositor is concerned. Both commands go in one
# swaymsg so they cannot be reordered by process scheduling.
POINTER_NUDGE = "seat - cursor move 1 0, seat - cursor move -1 0"
# Nudging inside the map handler is too early — sway finds nothing under
# the cursor until the surface has committed a buffer. Measured: 0ms
# never works, 16ms onwards always does, so 50ms is the margin.
POINTER_NUDGE_MS = 50
# ...and if the first one still lands early on a loaded machine, try once
# more. A silently dead trackpad is a bad thing to leave to timing.
POINTER_NUDGE_RETRY_MS = 250


def nudge_pointer() -> None:
    """Make sway hand the freshly-mapped overlay pointer focus.

    A Wayland surface only receives scroll events while the pointer is
    over it, and the pointer is only *over* it once the compositor has
    sent wl_pointer.enter. sway sends that when the cursor moves — so a
    surface that maps under a stationary cursor gets nothing, and the
    overview ignores the trackpad until you happen to jog the mouse.

    Re-committing the layer surface (exclusive zone, keyboard mode) does
    not make sway rebase; measured, only actual cursor motion does. So
    the overlay asks for a motion it cannot perceive.
    """
    try:
        subprocess.Popen(["swaymsg", POINTER_NUDGE],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def rounded_rect(cr, x, y, w, h, r) -> None:
    r = max(0.0, min(r, w / 2, h / 2))
    if r <= 0.01:
        cr.rectangle(x, y, w, h)
        return
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def draw_text(cr, text, x, y, w, size, rgb, alpha=1.0, bold=False, center=False):
    """One ellipsized line, clipped to w. Returns the drawn width."""
    if w <= 0 or not text or alpha <= 0.01:
        return 0
    layout = PangoCairo.create_layout(cr)
    layout.set_font_description(Pango.FontDescription(
        f"Adwaita Sans {'Bold ' if bold else ''}{size}px"))
    layout.set_text(text, -1)
    layout.set_width(int(w * Pango.SCALE))
    layout.set_ellipsize(Pango.EllipsizeMode.END)
    if center:
        layout.set_alignment(Pango.Alignment.CENTER)
    cr.set_source_rgba(*rgb, alpha)
    cr.move_to(x, y)
    PangoCairo.show_layout(cr, layout)
    return layout.get_pixel_size().width


class OverviewPopup(Gtk.Window):
    def __init__(self, args):
        super().__init__(title="Overview")
        self.args = args
        self._hosted = bool(args.hosted)
        self._closing = False
        self._pixbufs = {}     # workspace name -> decoded GdkPixbuf or None
        self._decoding = set()  # names with a shot on disk, not yet decoded
        self._scroll_accum = 0.0
        self._scroll_at = 0.0
        self._smooth_at = 0.0
        self._have_pointer = False
        self._hover = None
        self._slots = []       # last painted (ws_index, rect, alpha, distance)
        self._cache = None if args.dummy else ShotCache()
        self._last_tick = None
        self.open_t = 0.0

        self.set_decorated(False)
        self.set_app_paintable(True)
        self.connect("destroy", self.on_destroy)
        self.connect("key-press-event", self.on_key_press)
        self.connect("map-event", self.on_map)
        visual = self.get_screen().get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)

        GtkLayerShell.init_for_window(self)
        # OVERLAY, not TOP: this covers waybar rather than tucking under it.
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.EXCLUSIVE)
        for edge in (GtkLayerShell.Edge.TOP, GtkLayerShell.Edge.BOTTOM,
                     GtkLayerShell.Edge.LEFT, GtkLayerShell.Edge.RIGHT):
            GtkLayerShell.set_anchor(self, edge, True)
        # waybar is an OVERLAY surface with an exclusive zone, so a plain
        # four-edge anchor gets laid out *under* the bar and the top of
        # the overview is clipped away. -1 opts out of everyone else's
        # exclusive zones and spans the whole output, which is the only
        # way the first frame can line up with the unclipped desktop.
        GtkLayerShell.set_exclusive_zone(self, -1)

        self.workspaces = self.load_workspaces()
        # The wheel centres on the desktop you are actually on, so frame
        # one lines up with the live screen and Tab moves away from it.
        # If you are somewhere the overview does not list, there is no
        # such desktop and the zoom-out is skipped.
        here = next((i for i, ws in enumerate(self.workspaces) if ws.visible), None)
        self._from_desktop = here is not None
        self.ws_index = here or 0
        self.win_index = self.focused_window_index(self.ws_index)
        self.offset = float(self.ws_index)
        self.target_offset = float(self.ws_index)

        self.canvas = Gtk.DrawingArea()
        self.canvas.add_events(Gdk.EventMask.BUTTON_PRESS_MASK
                               | Gdk.EventMask.POINTER_MOTION_MASK
                               | Gdk.EventMask.ENTER_NOTIFY_MASK
                               | Gdk.EventMask.SCROLL_MASK
                               | Gdk.EventMask.SMOOTH_SCROLL_MASK)
        self.canvas.connect("enter-notify-event", self.on_pointer_entered)
        self.canvas.connect("draw", self.on_draw)
        self.canvas.connect("button-press-event", self.on_click)
        self.canvas.connect("motion-notify-event", self.on_motion)
        self.canvas.connect("scroll-event", self.on_scroll)
        self.add(self.canvas)

        self.apply_css()
        self.start_decoding()
        self.canvas.add_tick_callback(self.on_tick)

    # -- data ------------------------------------------------------------

    def load_workspaces(self) -> list:
        if self.args.dummy:
            return list(DUMMY_WORKSPACES)
        workspaces = workspace_shots.get_workspaces()
        if self._cache is None or not self._cache.available:
            return workspaces
        # Only stop to re-grim if the screen has actually moved since the
        # last capture — otherwise the cached shot *is* the live desktop
        # and the zoom-out can start on the very next frame.
        watcher = workspace_shots.active_watcher()
        pending = watcher.pending() if watcher is not None else None
        for ws in workspaces:
            if ws.visible and workspace_shots.needs_fresh_shot(
                    ws.name, workspace_shots.shot_age(ws.name), pending):
                self._cache.capture(ws, force=True)
        return workspaces

    def focused_window_index(self, ws_index: int):
        if not (0 <= ws_index < len(self.workspaces)):
            return None
        windows = self.workspaces[ws_index].windows
        if not windows:
            return None
        return next((i for i, w in enumerate(windows) if w.focused), 0)

    def output_size(self) -> tuple:
        alloc = self.canvas.get_allocation()
        if alloc.width > 1 and alloc.height > 1:
            return alloc.width, alloc.height
        if self.workspaces:
            _x, _y, w, h = self.workspaces[0].rect
            if w and h:
                return w, h
        screen = self.get_screen()
        if screen is not None:
            return screen.get_width(), screen.get_height()
        return 1920, 1080

    def decode_shot(self, ws: Workspace):
        """Decode one workspace's shot. A missing or truncated file is an
        expected result, not an error."""
        pixbuf = None
        try:
            if not self.args.dummy and ws.shot.exists():
                pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(ws.shot))
        except (GLib.Error, OSError):
            pixbuf = None
        if pixbuf is not None and (pixbuf.get_width() < 1 or pixbuf.get_height() < 1):
            pixbuf = None
        return pixbuf

    def start_decoding(self):
        """Native-resolution shots cost ~13ms each to decode, so decoding
        all of them on the frame the window maps would eat a chunk of the
        open animation. The centred card is decoded synchronously — it is
        the frame that has to pass for the live desktop — and the rest
        arrive on a worker thread. Neighbours fade in from nothing, so
        pixels landing a few frames late are invisible.
        """
        if not self.workspaces:
            return
        centre = self.workspaces[self.ws_index]
        self._pixbufs[centre.name] = self.decode_shot(centre)
        rest = [ws for i, ws in enumerate(self.workspaces) if i != self.ws_index]
        if not rest:
            return
        # Nearest first: those are the ones that become visible soonest.
        rest.sort(key=lambda ws: abs(wheel_distance(
            self.workspaces.index(ws), float(self.ws_index), len(self.workspaces))))
        self._decoding = {ws.name for ws in rest
                          if self.args.dummy is False and ws.shot.exists()}

        def worker():
            for ws in rest:
                if self._closing:
                    return
                pixbuf = self.decode_shot(ws)
                GLib.idle_add(self._publish_pixbuf, ws.name, pixbuf)

        threading.Thread(target=worker, daemon=True).start()

    def _publish_pixbuf(self, name: str, pixbuf):
        self._pixbufs[name] = pixbuf
        self._decoding.discard(name)
        if not self._closing:
            self.canvas.queue_draw()
        return GLib.SOURCE_REMOVE

    def pixbuf_for(self, ws: Workspace):
        """The decoded shot, or None. Cards change size every frame, so the
        full-size pixbuf is kept and scaling happens in cairo."""
        return self._pixbufs.get(ws.name)

    def shot_pending(self, ws: Workspace) -> bool:
        """A shot exists but has not been decoded yet. The tile draws bare
        for a frame or two rather than flashing the icon fallback and then
        popping to a photo."""
        return ws.name in self._decoding

    def apply_css(self):
        provider = Gtk.CssProvider()
        provider.load_from_data(b"window { background: transparent; }")
        self.css_provider = provider
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    # -- animation -------------------------------------------------------

    def on_tick(self, widget, frame_clock):
        if self._closing:
            return GLib.SOURCE_REMOVE
        now = frame_clock.get_frame_time() / 1e6
        if self._last_tick is None:
            self._last_tick = now
        dt = min(0.05, max(0.0, now - self._last_tick))
        self._last_tick = now

        moved = False
        if self.open_t < 1.0:
            self.open_t = min(1.0, self.open_t + (dt / OPEN_S if OPEN_S else 1.0))
            moved = True
        delta = self.target_offset - self.offset
        if abs(delta) > 0.0005:
            # Exponential approach: frame-rate independent, and it never
            # overshoots when the target moves again mid-travel.
            self.offset += delta * (1 - math.exp(-dt / WHEEL_TAU))
            moved = True
        elif delta:
            self.offset = self.target_offset
            moved = True

        if moved:
            widget.queue_draw()
        return GLib.SOURCE_CONTINUE

    def slots(self) -> list:
        """(ws_index, rect, alpha, distance) for every drawn card, furthest
        first so painting in order puts the centre on top."""
        out_w, out_h = self.output_size()
        count = len(self.workspaces)
        entries = []
        for index in range(count):
            distance = wheel_distance(index, self.offset, count)
            if abs(distance) > CULL_DISTANCE:
                continue
            entries.append((index,
                            opening_slot(distance, out_w, out_h, self.open_t,
                                         self._from_desktop),
                            opening_alpha(distance, self.open_t,
                                          self._from_desktop),
                            distance))
        entries.sort(key=lambda item: -abs(item[3]))
        return entries

    # -- drawing ---------------------------------------------------------

    def on_draw(self, widget, cr):
        out_w = widget.get_allocated_width()
        eased = ease_out_cubic(self.open_t)

        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(*SCRIM_RGB, SCRIM_ALPHA * eased)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)

        self._slots = self.slots()
        for index, rect, alpha, distance in self._slots:
            self.draw_card(cr, index, rect, alpha, distance, eased)
        self.draw_header(cr, out_w, eased)
        if not self.workspaces:
            self.draw_empty(cr, eased)
        return False

    def draw_empty(self, cr, eased: float):
        out_w, out_h = self.output_size()
        draw_text(cr, "No workspaces to show", 0, out_h / 2 - 10, out_w, 15,
                  MUTED_RGB, eased, bold=True, center=True)

    def draw_header(self, cr, width: int, eased: float):
        title, subtitle = "No workspaces", ""
        ws = self.current_workspace()
        if ws is not None:
            win = self.current_window()
            if win is None:
                title = f"Workspace {ws.name}"
                subtitle = "empty" if not ws.windows else f"{len(ws.windows)} windows"
            else:
                title = win.title or win.app_id
                subtitle = f"{win.app_id}  ·  workspace {ws.name}"
        margin = 36
        inner = max(1, width - 2 * margin)
        draw_text(cr, title, margin, 8, inner * 0.62, 17, TEXT_RGB, eased, bold=True)
        draw_text(cr, subtitle, margin, 31, inner * 0.62, 11, MUTED_RGB, eased)
        hint = "↹ ← →  desktop     ↑ ↓  window     1-9  spin to     ⏎  focus     esc"
        draw_text(cr, hint, margin + inner * 0.64, 20, inner * 0.36, 10,
                  MUTED_RGB, eased * 0.8)

    def draw_card(self, cr, index: int, rect: tuple, alpha: float,
                  distance: float, eased: float):
        ws = self.workspaces[index]
        x, y, w, h = rect
        if w < 2 or h < 2 or alpha <= 0.02:
            return
        centred = abs(distance) < 0.5
        out_w = self.output_size()[0]
        # Square corners while the card still fills the screen, rounding in
        # as it pulls back — frame one must not show rounded corners over
        # what is meant to look like your live desktop.
        shrink = min(1.0, w / (out_w * 0.8)) if out_w else 1.0
        radius = CARD_RADIUS * eased * shrink

        cr.save()
        rounded_rect(cr, x, y, w, h, radius)
        cr.clip()
        cr.set_source_rgba(*CARD_RGB, alpha)
        cr.paint()
        if ws.windows:
            pixbuf = self.pixbuf_for(ws)
            pending = self.shot_pending(ws)
            for w_index, win in enumerate(ws.windows):
                self.draw_tile(cr, ws, index, w_index, win, rect, pixbuf,
                               alpha, eased, centred, pending)
        else:
            draw_text(cr, "empty", x, y + h / 2 - 8, w, 11, MUTED_RGB, alpha,
                      center=True)
        cr.restore()

        rounded_rect(cr, x + 0.5, y + 0.5, w - 1, h - 1, radius)
        if index == self.ws_index and centred:
            cr.set_source_rgba(*ACCENT_RGB, alpha * eased)
            cr.set_line_width(2)
        else:
            cr.set_source_rgba(*BORDER_RGB, alpha * eased)
            cr.set_line_width(1)
        cr.stroke()
        self.draw_label(cr, ws, rect, alpha * eased)

    def draw_tile(self, cr, ws: Workspace, index: int, w_index: int,
                  win: Window, card: tuple, pixbuf, alpha: float,
                  eased: float, centred: bool, pending: bool = False):
        """One window, in its real place in the workspace's split layout.

        The gutter and corner rounding scale with the zoom, so at t=0 the
        tiles butt together into one seamless image (the live desktop) and
        only separate into a grid as the card pulls back."""
        tx, ty, tw, th = map_rect(win.rect, ws.rect, card)
        gap = TILE_GAP * eased
        tx, ty = tx + gap, ty + gap
        tw, th = max(2.0, tw - 2 * gap), max(2.0, th - 2 * gap)
        radius = TILE_RADIUS * eased
        selected = centred and index == self.ws_index and w_index == self.win_index
        hovered = self._hover == (index, w_index)

        cr.save()
        rounded_rect(cr, tx, ty, tw, th, radius)
        cr.clip()
        if pixbuf is not None:
            # Draw the whole shot positioned over the card and let the clip
            # take this window's slice — no per-tile sub-pixbuf allocation.
            cx, cy, cw, ch = card
            pw, ph = pixbuf.get_width(), pixbuf.get_height()
            cr.save()
            cr.translate(cx, cy)
            cr.scale(cw / pw, ch / ph)
            Gdk.cairo_set_source_pixbuf(cr, pixbuf, 0, 0)
            cr.get_source().set_filter(cairo.FILTER_BILINEAR)
            cr.paint_with_alpha(alpha)
            cr.restore()
        elif not pending:
            self.draw_icon_tile(cr, win, (tx, ty, tw, th), alpha)
        if centred and not selected:
            # Push unpicked windows back so the selection reads at a glance.
            cr.set_source_rgba(*CARD_RGB, alpha * eased * (0.18 if hovered else 0.42))
            cr.paint()
        cr.restore()

        rounded_rect(cr, tx + 0.5, ty + 0.5, tw - 1, th - 1, radius)
        if selected:
            cr.set_source_rgba(*ACCENT_RGB, alpha * eased)
            cr.set_line_width(2)
        elif hovered:
            cr.set_source_rgba(*TEXT_RGB, alpha * eased)
            cr.set_line_width(1.5)
        else:
            cr.set_source_rgba(*BORDER_RGB, alpha * eased * 0.85)
            cr.set_line_width(1)
        cr.stroke()

    def draw_icon_tile(self, cr, win: Window, tile: tuple, alpha: float):
        """No pixels for this window — show what it *is* instead: the app
        icon over its title. This is the first-run and no-grim path, so it
        is a designed state rather than a placeholder."""
        tx, ty, tw, th = tile
        cr.set_source_rgba(*TILE_RGB, alpha)
        cr.paint()
        icon_px = min(ICON_MAX_PX, min(tw, th) * ICON_TILE_FRAC)
        pixbuf = load_icon(win.app_id) if icon_px >= 16 else None
        cx, cy = tx + tw / 2, ty + th / 2
        text_top = cy + (icon_px / 2) + 6 if pixbuf is not None else cy - 16
        if pixbuf is not None:
            pw, ph = pixbuf.get_width(), pixbuf.get_height()
            if pw > 0 and ph > 0:
                cr.save()
                cr.translate(cx - icon_px / 2, cy - icon_px / 2 - 6)
                cr.scale(icon_px / pw, icon_px / ph)
                Gdk.cairo_set_source_pixbuf(cr, pixbuf, 0, 0)
                cr.get_source().set_filter(cairo.FILTER_BILINEAR)
                cr.paint_with_alpha(alpha)
                cr.restore()
        if th < 40 or tw < 60:
            return
        draw_text(cr, win.app_id, tx + 6, text_top, tw - 12, 11, TEXT_RGB,
                  alpha, bold=True, center=True)
        if th > 76 and win.title:
            draw_text(cr, win.title, tx + 6, text_top + 15, tw - 12, 10,
                      MUTED_RGB, alpha * 0.9, center=True)

    def draw_label(self, cr, ws: Workspace, rect: tuple, alpha: float):
        if alpha <= 0.02:
            return
        x, y, w, h = rect
        top = y + h + 5
        name = ws.name if ws.num < 0 else str(ws.num)
        count = len(ws.windows)
        used = draw_text(cr, name, x + 2, top, w * 0.4, 12, TEXT_RGB, alpha, bold=True)
        draw_text(cr, f"{count} window{'' if count == 1 else 's'}",
                  x + 8 + used, top + 1, w * 0.45, 10, MUTED_RGB, alpha)
        if ws.visible:
            cr.set_source_rgba(*LIVE_RGB, alpha)
            cr.arc(x + w - 30, top + 8, 3.5, 0, 2 * math.pi)
            cr.fill()
            draw_text(cr, "live", x + w - 22, top + 1, 24, 10, LIVE_RGB, alpha)
        else:
            age = humanize_age(float("inf") if self.args.dummy
                               else workspace_shots.shot_age(ws.name))
            draw_text(cr, age, x + w - 76, top + 1, 74, 10, MUTED_RGB, alpha)

    # -- selection -------------------------------------------------------

    def current_workspace(self):
        if not self.workspaces:
            return None
        return self.workspaces[self.ws_index % len(self.workspaces)]

    def current_window(self):
        ws = self.current_workspace()
        if ws is None or self.win_index is None or not ws.windows:
            return None
        return ws.windows[self.win_index % len(ws.windows)]

    def spin_to(self, ws_index: int):
        """Move the wheel to a desktop, keeping its focused window picked."""
        if not self.workspaces:
            return
        self.ws_index = ws_index % len(self.workspaces)
        self.win_index = self.focused_window_index(self.ws_index)
        self.target_offset = shortest_step(self.offset, self.ws_index,
                                           len(self.workspaces))
        self.canvas.queue_draw()

    def step_desktop(self, delta: int):
        if self.workspaces:
            self.spin_to(self.ws_index + delta)

    def step_window(self, delta: int):
        """Up/down walk the windows of the centred desktop, in layout
        order — which is reading order across the splits."""
        ws = self.current_workspace()
        if ws is None or not ws.windows:
            return
        if self.win_index is None:
            self.win_index = 0
        else:
            self.win_index = (self.win_index + delta) % len(ws.windows)
        self.canvas.queue_draw()

    # -- input -----------------------------------------------------------

    def on_key_press(self, _widget, event):
        key = event.keyval
        shift = bool(event.state & Gdk.ModifierType.SHIFT_MASK)
        if key == Gdk.KEY_Escape:
            self.close()
        elif key in (Gdk.KEY_Tab, Gdk.KEY_Right, Gdk.KEY_l):
            self.step_desktop(-1 if (shift and key == Gdk.KEY_Tab) else 1)
        elif key in (Gdk.KEY_ISO_Left_Tab, Gdk.KEY_Left, Gdk.KEY_h):
            self.step_desktop(-1)
        elif key in (Gdk.KEY_Down, Gdk.KEY_j):
            self.step_window(1)
        elif key in (Gdk.KEY_Up, Gdk.KEY_k):
            self.step_window(-1)
        elif key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space):
            self.activate()
        elif Gdk.KEY_1 <= key <= Gdk.KEY_9:
            self.jump_to_number(key - Gdk.KEY_0)
        elif key == Gdk.KEY_0:
            self.jump_to_number(10)
        else:
            return False
        return True

    def jump_to_number(self, number: int):
        """A digit spins the wheel to that desktop and selects it — it does
        not switch, so you still see where you are going. Enter, or the
        same digit again, commits."""
        match = next((i for i, ws in enumerate(self.workspaces)
                      if ws.num == number), None)
        if match is None:
            return
        settled = abs(self.target_offset - self.offset) < 0.01
        if match == self.ws_index and settled:
            self.activate()
            return
        self.spin_to(match)

    def on_scroll(self, _widget, event):
        """Every axis drives the one wheel: up/left spin towards the
        previous desktop, down/right towards the next. A mouse wheel sends
        discrete notches and steps exactly one each; a trackpad sends a
        stream of fractions, which accumulate until they add up to a
        desktop."""
        direction = event.direction
        now = time.monotonic()
        if direction != Gdk.ScrollDirection.SMOOTH:
            if now - self._smooth_at < DISCRETE_SUPPRESS_S:
                return True      # already counted as a smooth event
            if direction in (Gdk.ScrollDirection.UP, Gdk.ScrollDirection.LEFT):
                self._scroll_accum = 0.0
                self.step_desktop(-1)
            elif direction in (Gdk.ScrollDirection.DOWN, Gdk.ScrollDirection.RIGHT):
                self._scroll_accum = 0.0
                self.step_desktop(1)
            return True

        self._smooth_at = now
        ok, dx, dy = event.get_scroll_deltas()
        if not ok:
            return True
        if hasattr(event, "is_stop") and event.is_stop:
            self._scroll_accum = 0.0   # end of a touchpad fling
            return True
        units = scroll_units(self.event_is_touchpad(event),
                             dx if abs(dx) > abs(dy) else dy)
        steps, self._scroll_accum = accumulate_scroll(
            self._scroll_accum, dx, dy, now - self._scroll_at, units)
        self._scroll_at = now
        if steps:
            self.step_desktop(steps)
        return True

    @staticmethod
    def event_is_touchpad(event):
        """True/False for the source device, or None when GDK will not
        say — which it does for synthesised and some remote events."""
        try:
            device = event.get_source_device()
            if device is None:
                return None
            return device.get_source() == Gdk.InputSource.TOUCHPAD
        except (AttributeError, TypeError):
            return None

    def hit_test(self, x: float, y: float):
        """What is under the pointer: (ws_index, w_index) for a window on
        the centred card, (ws_index, None) for any card's body, or None for
        the scrim. Nearest card first, since the centre overlaps its
        neighbours."""
        for index, rect, _alpha, distance in reversed(self._slots):
            rx, ry, rw, rh = rect
            if not (rx <= x <= rx + rw and ry <= y <= ry + rh):
                continue
            ws = self.workspaces[index]
            if abs(distance) < 0.5:
                for w_index in reversed(range(len(ws.windows))):
                    wx, wy, ww, wh = map_rect(ws.windows[w_index].rect, ws.rect, rect)
                    if wx <= x <= wx + ww and wy <= y <= wy + wh:
                        return (index, w_index)
            return (index, None)
        return None

    def on_motion(self, _widget, event):
        hit = self.hit_test(event.x, event.y)
        hover = hit if (hit is not None and hit[1] is not None) else None
        if hover != self._hover:
            self._hover = hover
            self.canvas.queue_draw()
        return False

    def on_click(self, _widget, event):
        hit = self.hit_test(event.x, event.y)
        if hit is None:
            self.close()
            return True
        index, w_index = hit
        if index != self.ws_index:
            self.spin_to(index)      # off-centre card: bring it round first
        elif w_index is None:
            self.activate()
        else:
            self.win_index = w_index
            self.activate()
        return True

    # -- activation ------------------------------------------------------

    def activate(self):
        ws = self.current_workspace()
        if ws is None:
            self.close()
            return
        win = self.current_window()
        if win is None:
            command = ["swaymsg", "workspace", ws.name]
        else:
            # con_id focus switches workspace on the way, so this is one
            # call whether or not the window is on the current workspace.
            command = ["swaymsg", f"[con_id={win.con_id}]", "focus"]
        if not self.args.dummy:
            try:
                subprocess.Popen(command, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
            except OSError:
                pass
        self.close()

    def on_pointer_entered(self, *_args):
        self._have_pointer = True
        return False

    def on_map(self, *_args):
        """Claim the pointer once the surface is really up, so the trackpad
        works on the first scroll rather than the first one after a mouse
        jog."""
        if self.args.dummy:
            return False
        GLib.timeout_add(POINTER_NUDGE_MS, self.claim_pointer)
        GLib.timeout_add(POINTER_NUDGE_RETRY_MS, self.claim_pointer)
        return False

    def claim_pointer(self):
        if not self._closing and not self._have_pointer:
            nudge_pointer()
        return GLib.SOURCE_REMOVE

    def on_destroy(self, *_args):
        self._closing = True
        if not self._hosted:
            Gtk.main_quit()


def main():
    args = parse_args()
    win = OverviewPopup(args)
    signal.signal(signal.SIGTERM, lambda *_: GLib.idle_add(win.close))
    signal.signal(signal.SIGINT, lambda *_: GLib.idle_add(win.close))
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
