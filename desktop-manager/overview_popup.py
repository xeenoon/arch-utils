#!/usr/bin/env python3
"""$mod+Tab: the desktop zooms out onto a sphere of workspaces.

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
from dataclasses import dataclass
import math
import os
import signal
import subprocess
import sys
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

import desktops as desktops_model
import sphere_gl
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

# Cards tile the sphere rather than overlapping it: a card's angular size
# is its step, less a hair of gutter. That ties card size to how many fit
# round the sphere — bigger cards mean fewer visible, which is simply what
# "no overlap" means on a closed surface.
TILE_GUTTER = 0.04

# -- sphere geometry ---------------------------------------------------
# Cards live on a unit sphere and are projected through a camera sitting
# VIEW_DISTANCE radii out. FOCAL is fixed so the card facing the camera
# lands at scale 1.0, which is what lets the open animation hand off from
# a full-screen desktop without a jump.
VIEW_DISTANCE = 2.0
# How many cards span the visible cap of the sphere. Tiling fixes card
# size to spacing, so this — not a card width — is the real control: ask
# for fewer and each one is bigger. The radius is then solved so the
# facing card comes out the size we want.
VISIBLE_ACROSS = 3.6
# The facing card's width, as a fraction of the output. With a single
# desktop the meridian is unused, so there is no reason to hold room
# above and below for rows that do not exist — the card takes it back.
CARD_W_FRAC = 0.375
CARD_W_FRAC_SOLO = 0.475
# Cards on another desktop's row are pushed back beyond what depth alone
# does, so the row you are actually on reads as the live one rather than
# competing with a fuller neighbour.
OFF_ROW_DIM = 0.45
# Wrapping an axis of two is not a loop, it is a coin toss: "up" and
# "down" reach the same place, and the short way round is a tie the
# maths has to break arbitrarily. Below this many, the axis is a line
# with ends.
MIN_WRAP_ITEMS = 3
# Nudge the sphere's centre below the midline so cards curving over the
# pole do not climb into the header.
SPHERE_Y_BIAS = 10
# Behind the horizon, and past this far around, cards are not drawn.
CULL_Z = 0.08
# Depth over which a card fades out as it reaches the horizon.
HORIZON_FADE_Z = 0.16
MAX_LON_STEPS = 3
# Deep enough that a row leaving the bottom is already drawn at the top
# for a step before it retires, the same as the equator does.
MAX_LAT_STEPS = 3
# A card is a patch of the sphere's surface, not a tile sitting on a
# tangent plane: its four corners are each projected in their own right,
# so an off-centre card comes out as a tapered quad the way a face of a
# sphere should. Its angular size comes from half_angles(), which ties it
# to the spacing so the cards tile.
#
# Headroom over the largest a card is ever drawn, so its texture is always
# minified rather than magnified. Measured in *device* pixels: a
# logical-sized face on a 2x display is magnified two-to-one and the
# window titles inside it turn to mush.
# The new-desktop seat's plus and label, as fractions of the card's
# height. Fixed pixel sizes would be right at exactly one card size.
ADD_GLYPH_FRAC = 0.24
ADD_LABEL_FRAC = 0.075
# Faces are rendered in cairo and uploaded, which is the most expensive
# thing a frame can do. Build at most this many per frame so a burst of
# newly decoded screenshots cannot stall the zoom-out.
FACE_BUILD_BUDGET = 2
# During the zoom-out, cards fainter than this wait their turn.
FAINT_FACE_ALPHA = 0.55
# How near the front a non-facing card can get mid-spin. Its face is
# sized for this rather than for the front card's size.
NEAR_CARD_STEPS = 0.5
FACE_OVERSAMPLE = 1.15
FACE_MAX_PX = 2048
MIN_ALPHA = 0.16
# Below this a card costs a warp and shows almost nothing. Set low enough
# to keep the far duplicates that make the wrap continuous.
MIN_DRAW_ALPHA = 0.10
# Labels only on cards near the front. A far copy or a card round the
# side is too small to read, and with every card labelled the foot of the
# sphere turns into a pile of overlapping text. Text is also the most
# expensive thing on the canvas, so this pays twice.
# The label lives inside the card's own face, in a band below the
# workspace picture, so it is part of the texture and curves onto the
# sphere with everything else instead of floating in front of it on a
# flat screen-space quad. It also means every card carries its label —
# there is no longer a separate pass to gate on how visible a card is.
LABEL_BAND = 0.10

# Set OVERVIEW_DEBUG=1 to have every navigation keypress log where the
# wheel thinks it is.
DEBUG = bool(os.environ.get("OVERVIEW_DEBUG"))
# OVERVIEW_TRACE=1 records a timestamped event per phase, per face build,
# per texture upload and per frame, then prints the whole opening as a
# table once it settles. Zero cost when off.
TRACE = bool(os.environ.get("OVERVIEW_TRACE"))
_trace = []
_trace_origin = [0.0]


def trace(event: str, **fields) -> None:
    if TRACE:
        _trace.append((time.perf_counter(), event, fields))


def trace_begin() -> None:
    if TRACE:
        _trace.clear()
        _trace_origin[0] = time.perf_counter()


def trace_dump(label: str) -> None:
    """Print the opening as a frame-by-frame table."""
    if not TRACE or not _trace:
        return
    origin = _trace_origin[0]
    out = [f"=== overview trace: {label} ==="]
    out.append(f"{'t(ms)':>8} {'dt':>7}  event")
    previous = origin
    for when, event, fields in _trace:
        detail = " ".join(f"{k}={v}" for k, v in fields.items())
        out.append(f"{(when - origin) * 1000:8.2f} {(when - previous) * 1000:7.2f}"
                   f"  {event} {detail}")
        previous = when
    span = (_trace[-1][0] - origin) * 1000
    frames = [f for _t, e, f in _trace if e == "frame"]
    if frames:
        worst = max(f.get("ms", 0) for f in frames)
        out.append(f"--- {len(frames)} frames over {span:.0f} ms, worst {worst:.1f} ms")
    print("\n".join(out), file=sys.stderr, flush=True)
    _trace.clear()

HEADER_HEIGHT = 56
LABEL_HEIGHT = 24
CARD_RADIUS = 10
TILE_RADIUS = 6
TILE_GAP = 3             # gutter between window tiles, at full zoom-out

# -- animation ----------------------------------------------------------
OPEN_S = 0.26            # desktop-to-carousel zoom out
WHEEL_TAU = 0.075        # exponential time constant for wheel travel
ENTRY_PUSH = 0.28        # how far past its slot a card starts, as a fraction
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


def wraps(count: int) -> bool:
    """Whether an axis of this many items should loop round."""
    return count >= MIN_WRAP_ITEMS


def axis_distance(index: int, offset: float, count: int) -> float:
    """Signed distance along an axis, looping only if it is long enough
    to loop unambiguously. Picks a single representative copy, so it is
    for navigation, not drawing — see axis_copies for why."""
    if wraps(count):
        return wheel_distance(index, offset, count)
    return float(index) - offset


def axis_copies(index: int, offset: float, count: int, reach: float) -> list:
    """Every position within `reach` at which this item should be drawn.

    A wrapping axis repeats, so one workspace can legitimately be at more
    than one place on the wheel at once. Choosing a single representative
    (as axis_distance does) means that as the offset slides, the chosen
    copy flips from one side to the other the moment it passes the
    halfway point — the card teleports across the screen mid-scroll.

    Emitting every copy instead means nothing ever moves discontinuously:
    a second copy appears at the far side while the first is still there,
    at full strength, and the first retires on its own a step later when
    it passes behind the sphere. The card really is in two places for
    that step — which is the point, not an artefact to be hidden.
    """
    if count <= 0:
        return []
    if not wraps(count):
        distance = float(index) - offset
        return [distance] if abs(distance) <= reach else []
    base = (index - offset) % count
    first = math.ceil((-reach - base) / count)
    copies = []
    step = first
    while base + step * count <= reach:
        distance = base + step * count
        if distance >= -reach:
            copies.append(distance)
        step += 1
    return copies



def axis_target(current: float, target: int, count: int) -> float:
    """Where to animate to for a step along an axis."""
    if wraps(count):
        return shortest_step(current, target, count)
    return float(target)


def travel_target(current: float, delta: int, count: int,
                  landed: int) -> float:
    """Where to animate to after stepping `delta` along an axis.

    A step is a *distance travelled*, not a destination. Asking for the
    shortest arc to the index you land on is right for a jump but wrong
    for a step: scrolling three to the right on a wheel of five would
    travel two to the LEFT, because that is the shorter way to the same
    card. A flick would visibly rebound the way it came.

    Off a wrapping axis there is nowhere to travel to but the index,
    which may be short of `delta` because it stopped at the end.
    """
    if wraps(count):
        return current + delta
    return float(landed)


def axis_step(position: int, delta: int, count: int) -> int:
    """The next index along an axis: wrapping, or stopping at the ends."""
    if count <= 0:
        return 0
    if wraps(count):
        return (position + delta) % count
    return max(0, min(count - 1, position + delta))


def visible_cap() -> float:
    """Half-angle of the sphere you can actually see from the camera.
    Past this the surface has turned away over the limb."""
    return math.acos(min(0.999, 1.0 / VIEW_DISTANCE))


def half_angles(out_w: int, out_h: int, card_frac: float) -> tuple:
    """Angular half-size of a card. Set by the spacing, so cards tile."""
    aspect = (out_h / out_w) if out_w else 0.625
    lon_step = 2 * visible_cap() / VISIBLE_ACROSS
    half_lon = lon_step / (2 * (1.0 + TILE_GUTTER))
    # Taller by the label band it now carries, so the spacing that keeps
    # cards tiling accounts for it too.
    return half_lon, half_lon * aspect * (1.0 + LABEL_BAND)


def sphere_radius(out_w: int, out_h: int, card_frac: float) -> float:
    """Radius that makes the facing card `card_frac` of the output wide.

    Card size and spacing are locked together once the cards tile, so the
    only remaining freedom is how big the sphere is — a bigger sphere
    seen from the same relative distance shows the same number of cards,
    each larger.
    """
    half_lon, half_lat = half_angles(out_w, out_h, card_frac)
    z = math.cos(half_lat) * math.cos(half_lon)
    scale = (VIEW_DISTANCE - 1.0) / (VIEW_DISTANCE - z)
    span = 2 * math.cos(half_lat) * math.sin(half_lon) * scale
    return (out_w * card_frac / span) if span > 1e-6 else out_w


def sphere_steps(out_w: int, out_h: int, card_frac: float) -> tuple:
    """Angular spacing between cards: their size plus a gutter, which is
    what makes them tile instead of overlap."""
    half_lon, half_lat = half_angles(out_w, out_h, card_frac)
    gutter = 1.0 + TILE_GUTTER
    return 2 * half_lon * gutter, 2 * half_lat * gutter


def card_quad(d_col: float, d_row: float, out_w: int, out_h: int,
              card_frac: float = CARD_W_FRAC) -> tuple:
    """The card's four projected corners, and its depth.

    Returns ((tl, tr, br, bl), z, point(u, v)). Each corner is a point on
    the sphere in
    its own right, so the card comes out as a quad that tapers towards
    whichever edge has turned away — a face of the sphere rather than a
    rectangle pasted onto the tangent plane at its centre. The card facing
    the camera projects to an exact rectangle, which is what lets the
    zoom-out hand off from a flat full-screen desktop without a seam.
    """
    radius = sphere_radius(out_w, out_h, card_frac)
    half_lon, half_lat = half_angles(out_w, out_h, card_frac)
    lon_step, lat_step = sphere_steps(out_w, out_h, card_frac)
    centre_y = sphere_center_y(out_h)

    def point(u: float, v: float) -> tuple:
        lon = d_col * lon_step + (u - 0.5) * 2 * half_lon
        lat = d_row * lat_step + (v - 0.5) * 2 * half_lat
        cos_lat, cos_lon = math.cos(lat), math.cos(lon)
        x, y = cos_lat * math.sin(lon), math.sin(lat)
        z = cos_lat * cos_lon
        scale = (VIEW_DISTANCE - 1.0) / (VIEW_DISTANCE - max(z, -0.9))
        return (out_w / 2 + x * scale * radius, centre_y + y * scale * radius)

    corners = tuple(point(u, v) for u, v in ((0, 0), (1, 0), (1, 1), (0, 1)))
    lat_c, lon_c = d_row * lat_step, d_col * lon_step
    return corners, math.cos(lat_c) * math.cos(lon_c), point


def quad_is_rectangular(corners, tolerance: float = 1.5) -> bool:
    """True when the quad has no taper worth warping for — the facing
    card, and anything close to it."""
    (tlx, tly), (trx, try_), (brx, bry), (blx, bly) = corners
    return (abs((trx - tlx) - (brx - blx)) <= tolerance
            and abs((bly - tly) - (bry - try_)) <= tolerance)


def sphere_slot(d_col: float, d_row: float, out_w: int, out_h: int,
                card_frac: float = CARD_W_FRAC) -> tuple:
    """Project a card at (d_col, d_row) steps from the facing one.

    Returns (x, y, w, h, z). The card sits on a unit sphere at longitude
    d_col*LON_STEP_RAD and latitude d_row*LAT_STEP_RAD, seen through a
    camera VIEW_DISTANCE radii away.

    Three separate things make this read as a sphere rather than a
    cylinder, and all three are needed:

      - The horizontal position carries a cos(latitude) factor, so cards
        converge toward the vertical axis as they climb. On a cylinder
        that factor is absent and the columns stay in straight lines.
      - The card narrows by cos(longitude) as it turns away from the
        camera, and flattens by cos(latitude) as it tips over the top.
        Those are the projections of its own tangent vectors, so it is
        genuinely lying on the surface rather than facing the viewer.
      - Perspective shrinks it with depth, which a flat projection of a
        sphere would miss.
    """
    corners, z, _point = card_quad(d_col, d_row, out_w, out_h, card_frac)
    xs = [c[0] for c in corners]
    ys = [c[1] for c in corners]
    x, y = min(xs), min(ys)
    return (x, y, max(xs) - x, max(ys) - y, z)


def sphere_center_y(out_h: int) -> float:
    return HEADER_HEIGHT + (out_h - HEADER_HEIGHT) / 2 + SPHERE_Y_BIAS


def depth_alpha(z: float) -> float:
    """Fade with depth, so the far side of the sphere recedes instead of
    competing with the card you are looking at.

    The last stretch before the horizon tapers to nothing, so a card
    going round the back slips away instead of blinking out at a third
    opacity. That is the limb of the sphere, not the wrap seam: a
    duplicated copy still appears at full strength and only dims once it
    is genuinely edge-on.
    """
    if z <= CULL_Z:
        return 0.0
    depth = MIN_ALPHA + (1.0 - MIN_ALPHA) * min(1.0, z) ** 0.8
    return depth * min(1.0, (z - CULL_Z) / HORIZON_FADE_Z)


def opening_slot(d_col: float, d_row: float, out_w: int, out_h: int,
                 t: float, from_desktop: bool = True,
                 card_frac: float = CARD_W_FRAC) -> tuple:
    """The card's rect part-way through the open animation.

    At t=0 the facing card covers the whole output — the frame that has to
    be indistinguishable from the live desktop — and everything else is
    pushed out beyond its slot, drawing inward as the sphere forms.

    `from_desktop` is False when the workspace you are on is not on the
    sphere at all (the ytmcli player sits on workspace 0, which the
    overview does not list). There is then no desktop to zoom out of, so
    the facing card must not claim to be one: it scales in like a card
    instead, which is honest about showing you somewhere else.
    """
    eased = ease_out_cubic(t)
    x, y, w, h, z = sphere_slot(d_col, d_row, out_w, out_h, card_frac)
    facing = abs(d_col) < 0.001 and abs(d_row) < 0.001
    if facing:
        if from_desktop:
            return (lerp(0, x, eased), lerp(0, y, eased),
                    lerp(out_w, w, eased), lerp(out_h, h, eased), z)
        grow = lerp(ENTRY_GROW, 1.0, eased)
        return (x + w * (1 - grow) / 2, y + h * (1 - grow) / 2,
                w * grow, h * grow, z)
    # Everything else starts pushed further out along its own radius and
    # settles inward, so the sphere appears to swell into place.
    push = 1.0 + ENTRY_PUSH * (1 - eased)
    ccx, ccy = out_w / 2, sphere_center_y(out_h)
    cx, cy = x + w / 2, y + h / 2
    px, py = ccx + (cx - ccx) * push, ccy + (cy - ccy) * push
    return (px - w / 2, py - h / 2, w, h, z)


def opening_alpha(d_col: float, d_row: float, t: float,
                  from_desktop: bool = True) -> float:
    """The facing card is fully opaque from the first frame — it *is* the
    desktop. Everything else fades in behind it, and so does the facing
    card when there was no desktop to zoom out of."""
    _x, _y, _w, _h, z = 0, 0, 0, 0, None
    if abs(d_col) < 0.001 and abs(d_row) < 0.001:
        return 1.0 if from_desktop else ease_out_cubic(t)
    depth = depth_alpha(sphere_slot(d_col, d_row, 1000, 625)[4])
    off_row = 1.0 - OFF_ROW_DIM * min(1.0, abs(d_row))
    return depth * off_row * ease_out_cubic(t)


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


def accumulate_axis(carry: float, delta: float, since_last: float,
                    units: float) -> tuple:
    """Fold one smooth-scroll delta into a pending step count for one axis.

    Returns (whole steps to move, carry to keep). A pause longer than
    SCROLL_IDLE_RESET_S starts a fresh gesture, and so does a reversal, so
    the sphere turns back the instant you push the other way instead of
    first paying off the carry you had built up.
    """
    if since_last > SCROLL_IDLE_RESET_S or (carry and delta and
                                            (carry > 0) != (delta > 0)):
        carry = 0.0
    carry += delta
    steps = int(carry / units) if units else 0
    return steps, carry - steps * units


def wheel_distance(index: int, offset: float, count: int) -> float:
    """Signed distance from the centre, taking the short way round.

    Both axes wrap: past the last workspace is the first one, and past
    the bottom desktop is the top. Travelling forwards, not all the way
    back through the middle.
    """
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

# popupd throws the overview away and rebuilds it on every open, so
# anything kept on the instance is recomputed each time — the decode of
# every screenshot and the cairo render of every card face. Both are
# expensive and neither depends on the window, so they live here instead
# and outlast it. Keyed by the shot's mtime, so a workspace that has been
# recaptured since is rebuilt and everything else is free.
_shot_cache = {}
_face_cache = {}
# Bounded by bytes rather than by count, because the entries differ by
# more than an order of magnitude: a neighbour's face is ~2MB and the
# facing card's is ~9MB.
#
# Screenshots are what make the overview open already drawn — decoding
# twelve of them is the slow part, and they are kept. Rendered faces are
# not: on the GL path each is released the moment it becomes a texture,
# so this budget only bounds the CPU fallback renderer, which has no
# textures to fall back on.
# Only what is on screen the moment the overview opens is worth keeping
# between opens — that is what has to be ready instantly. Everything
# further round the sphere is built in the background once the animation
# is done and then let go, because by the time you have spun to it you
# have waited long enough for it to have been drawn anyway.
# Everything on the sphere is worth keeping between opens — scoping it to
# the visible cards was measured and saved nothing, because the cost is
# dominated by the GPU copies, which are rebuilt each open regardless.
RETAIN_STEPS = 99.0
# Resolution for every card except the one the zoom-out starts from, as a
# multiple of the output's logical size.
SMALL_SHOT_SCALE = 0.75
SHOT_CACHE_BYTES = 32 << 20
FACE_CACHE_BYTES = 24 << 20


def image_bytes(image) -> int:
    try:
        return image.get_stride() * image.get_height()
    except AttributeError:
        pass
    try:
        return image.get_rowstride() * image.get_height()
    except AttributeError:
        return 0


def cache_put(store: dict, key, value, budget: int):
    """Insert, evicting oldest-first until the store fits its budget.

    The key identifies *what* is cached, never which version of it, and
    the version travels with the value. Folding the screenshot's mtime
    into the key instead meant every recapture added an entry beside the
    one it superseded, so the cache grew by one dead copy per open and
    only ever shed them by running out of room.
    """
    store[key] = value
    if not budget:
        return value
    total = sum(image_bytes(v[1]) for v in store.values() if v[1] is not None)
    while total > budget and len(store) > 1:
        victim = next(iter(store))
        total -= image_bytes(store.pop(victim)[1])
    return value


def precache_shot(workspace) -> None:
    """Decode a freshly captured screenshot before anyone opens the
    overview.

    Called from the capture watcher's own thread. The workspace you are
    on is recaptured whenever anything moves, so without this its shot is
    new on every open and the facing card — the one that has to be there
    instantly — pays a full decode before the window can appear.
    """
    try:
        # Full resolution, matching the key the zoom card will look up:
        # the workspace being captured is the one you are on, so it is
        # the one the overview will open facing.
        version = workspace.shot.stat().st_mtime_ns
    except OSError:
        return
    ident = (workspace.name, True)
    cached = _shot_cache.get(ident)
    if cached is not None and cached[0] == version:
        return
    try:
        pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(workspace.shot))
    except (GLib.Error, OSError):
        return
    cache_put(_shot_cache, ident, (version, pixbuf), SHOT_CACHE_BYTES)


def clear_caches() -> None:
    _shot_cache.clear()
    _face_cache.clear()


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


def blend_to_sphere(sphere_point, rect: tuple, t: float):
    """A face's surface coordinates, part-way through the zoom-out.

    At t=0 the card is the flat rectangle the zoom hands over from — the
    live desktop, which must not be curved. At t=1 it is its patch of the
    sphere. Blending between the two means the taper grows in with the
    zoom instead of snapping on the frame the animation ends.
    """
    x, y, w, h = rect

    def point(u: float, v: float) -> tuple:
        sx, sy = sphere_point(u, v)
        return (lerp(x + u * w, sx, t), lerp(y + v * h, sy, t))

    return point


def warp_cells(distance: float) -> int:
    """How finely to subdivide a face. Cairo has only affine transforms,
    so a projective warp is approximated by a grid of small affine
    patches — and the further round the sphere a card is, the more
    curvature there is per patch to approximate."""
    return int(max(2, min(3, 2 + 1.2 * abs(distance))))


def warp_blit(cr, surface, point, cells: int, alpha: float) -> None:
    """Paint a flat card surface onto its patch of the sphere.

    `point(u, v)` projects the face's own coordinates, so each grid cell
    is placed by where its corners actually land. Within a cell the
    mapping is affine, which is exact enough once the cell is small — the
    curvature the affine cannot express is what the subdivision removes.
    """
    src_w, src_h = surface.get_width(), surface.get_height()
    if src_w < 1 or src_h < 1:
        return
    step = 1.0 / cells
    grid = [[point(i * step, j * step) for j in range(cells + 1)]
            for i in range(cells + 1)]
    for i in range(cells):
        for j in range(cells):
            p00, p10 = grid[i][j], grid[i + 1][j]
            p01, p11 = grid[i][j + 1], grid[i + 1][j + 1]
            cell_w, cell_h = step * src_w, step * src_h
            xx = (p10[0] - p00[0]) / cell_w
            yx = (p10[1] - p00[1]) / cell_w
            xy = (p01[0] - p00[0]) / cell_h
            yy = (p01[1] - p00[1]) / cell_h
            if abs(xx * yy - xy * yx) < 1e-9:
                continue                      # degenerate, edge-on
            ox, oy = i * cell_w, j * cell_h
            cr.save()
            cr.move_to(*p00)
            cr.line_to(*p10)
            cr.line_to(*p11)
            cr.line_to(*p01)
            cr.close_path()
            # Bleed a hair past the cell so neighbouring patches do not
            # leave hairline seams where their edges meet.
            cr.clip_preserve()
            cr.new_path()
            cr.transform(cairo.Matrix(xx, yx, xy, yy,
                                      p00[0] - xx * ox - xy * oy,
                                      p00[1] - yx * ox - yy * oy))
            cr.set_source_surface(surface, 0, 0)
            cr.get_source().set_filter(cairo.FILTER_BILINEAR)
            cr.get_source().set_extend(cairo.EXTEND_PAD)
            cr.paint_with_alpha(alpha)
            cr.restore()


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


def text_surface(text: str, size: float, rgb: tuple, bold: bool = False,
                 scale: float = 1.0):
    """One line of text on its own little surface, ready to be a texture.

    Drawn at the device scale so it stays crisp when the GPU blits it
    back at logical size."""
    if not text:
        return None
    probe = cairo.Context(cairo.ImageSurface(cairo.FORMAT_ARGB32, 1, 1))
    font = Pango.FontDescription(
        f"Adwaita Sans {'Bold ' if bold else ''}{size * scale:.1f}px")
    layout = PangoCairo.create_layout(probe)
    layout.set_font_description(font)
    layout.set_text(text, -1)
    width, height = layout.get_pixel_size()
    if width < 1 or height < 1:
        return None
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
    cr = cairo.Context(surface)
    layout = PangoCairo.create_layout(cr)
    layout.set_font_description(font)
    layout.set_text(text, -1)
    cr.set_source_rgb(*rgb)
    cr.move_to(0, 0)
    PangoCairo.show_layout(cr, layout)
    surface.flush()
    return surface, width / scale, height / scale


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


@dataclass(frozen=True)
class Slot:
    """One card: a sway workspace, or a seat reserved for one.

    `name` is what sway calls it (a band number like "13"); `local` is
    what it is called inside its desktop (3). The overview only ever shows
    `local`, which is the point of the banding.

    `workspace` is None for a slot sway has not materialised yet — a fresh
    desktop's first workspace exists only as a number until you go there,
    because sway will not keep an empty workspace alive."""
    name: str
    num: int
    desktop: int
    local: int
    workspace: object = None
    is_add: bool = False

    @property
    def windows(self) -> list:
        return self.workspace.windows if self.workspace is not None else []

    @property
    def visible(self) -> bool:
        return self.workspace is not None and self.workspace.visible


def build_rows(workspaces: list, reserved=()) -> list:
    """One row per desktop, each holding that desktop's workspaces in
    local order, with a reserved slot for a desktop that has none yet."""
    live = {}
    for ws in workspaces:
        if ws.num < 1:
            continue
        live.setdefault(desktops_model.desktop_of(ws.num), []).append(ws)
    rows = []
    for desktop in desktops_model.visible_desktops(
            [ws.num for ws in workspaces if ws.num >= 1], reserved):
        band = sorted(live.get(desktop, []), key=lambda ws: ws.num)
        row = [Slot(ws.name, ws.num, desktop,
                    desktops_model.local_of(ws.num), ws) for ws in band]
        if not row:
            # An empty desktop still needs somewhere to land, so it shows
            # the slot sway will create the moment you go there.
            num = desktops_model.sway_num(desktop, 1)
            row = [Slot(str(num), num, desktop, 1, None)]
        rows.append(row)
    # A card-sized "new desktop" seat, in the meridian slot past the last
    # desktop. On a wrapping wheel that gap is a single place reached
    # both by going down from the bottom and up from the top, so one row
    # gives the button above *and* below the carousel.
    rows.append([Slot("+", 0, 0, 0, None, is_add=True)])
    return rows



class OverviewPopup(Gtk.Window):
    def __init__(self, args):
        super().__init__(title="Overview")
        self.args = args
        self._hosted = bool(args.hosted)
        self._closing = False
        self._pixbufs = {}
        self._faces = {}
        self._textures = {}
        self._text_cache = {}
        self._stale_textures = []
        self._face_budget = 0
        self._face_pending = False
        self._held_pixbufs = {}
        self._decoding = set()
        self._hover = None
        self._zoom_slot = None
        self._stamps = {}
        self._hover_add = False
        self._cards = []
        self._cache = None if args.dummy else ShotCache()
        self._last_tick = None
        self._acc_x = self._acc_y = 0.0
        self._scroll_axis = None
        self._scroll_at = self._smooth_at = 0.0
        self._have_pointer = False
        self._reported = False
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

        self.reload()

        # GL where it is available: the sphere is a curved surface, and a
        # curve on the CPU means cairo faking a projective warp with a
        # grid of affine blits — coarse enough to look faceted and slow
        # enough to drop frames. In a vertex shader it is just maths.
        self.gl = None
        self.canvas = Gtk.GLArea()
        self.canvas.set_has_alpha(True)
        self.canvas.connect("realize", self.on_gl_realize)
        self.canvas.connect("render", self.on_gl_render)
        self.canvas.connect("unrealize", self.on_gl_unrealize)
        self.canvas.add_events(Gdk.EventMask.BUTTON_PRESS_MASK
                               | Gdk.EventMask.POINTER_MOTION_MASK
                               | Gdk.EventMask.ENTER_NOTIFY_MASK
                               | Gdk.EventMask.SCROLL_MASK
                               | Gdk.EventMask.SMOOTH_SCROLL_MASK)
        self.canvas.connect("button-press-event", self.on_click)
        self.canvas.connect("motion-notify-event", self.on_motion)
        self.canvas.connect("scroll-event", self.on_scroll)
        self.canvas.connect("enter-notify-event", self.on_pointer_entered)
        self.add(self.canvas)

        self.apply_css()
        self.start_decoding()
        self.canvas.add_tick_callback(self.on_tick)

    # -- model -----------------------------------------------------------

    def reload(self) -> None:
        """Read the world and put the wheel back at the start.

        Everything here is per-opening; the caches and the GL context are
        deliberately left alone, which is the whole point of the window
        staying alive between opens."""
        self.workspaces = self.load_workspaces()
        self.load_layout()
        self.locate_current()
        self.open_t = 0.0
        self._last_tick = None
        self._hover = None
        self._hover_add = False
        self._reported = False
        self._face_pending = False
        self._held_pixbufs = {}
        self._acc_x = self._acc_y = 0.0
        self._scroll_axis = None
        self._scroll_at = self._smooth_at = 0.0
        self._have_pointer = False
        self._pixbufs = {}
        self._faces = {}
        self._stamps = {}

    def reopen(self) -> None:
        """Called each time the overview is shown again. The caches, the
        GL context and its textures all survive; only what describes this
        particular opening is rebuilt."""
        trace_begin()
        trace("reopen:start", shots=len(_shot_cache), faces=len(_face_cache))
        self.reload()
        trace("reopen:reloaded")
        self.start_decoding()
        trace("reopen:decoding-started")
        self.redraw()

    def load_workspaces(self) -> list:
        trace("load_workspaces:start")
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
                trace("capture:forced", ws=ws.name)
                self._cache.capture(ws, force=True)
                trace("capture:done", ws=ws.name)
        trace("load_workspaces:end", n=len(workspaces))
        return workspaces

    def load_layout(self):
        """Which desktops have rows: those holding workspaces, plus any
        reserved while still empty."""
        self.reserved = [] if self.args.dummy else desktops_model.load()
        self.rows = build_rows(self.workspaces, self.reserved)

    def desktop_rows(self) -> int:
        """Rows that are real desktops, excluding the new-desktop seat."""
        return sum(1 for row in self.rows if not row[0].is_add)

    def card_frac(self) -> float:
        """With one desktop the meridian is barely used, so the facing
        card takes back the room otherwise held for rows above and
        below."""
        return CARD_W_FRAC_SOLO if self.desktop_rows() < 2 else CARD_W_FRAC

    def locate_current(self):
        """Centre the sphere on the workspace that is actually on screen,
        so frame one lines up with the live desktop. If you are somewhere
        the overview does not list, there is nothing to zoom out of."""
        here = None
        for r, row in enumerate(self.rows):
            for c, slot in enumerate(row):
                if slot.visible:
                    here = (r, c)
                    break
            if here:
                break
        self._from_desktop = here is not None
        self.row, self.col = here or (0, 0)
        self.row = min(self.row, len(self.rows) - 1)
        self.col = min(self.col, max(0, len(self.rows[self.row]) - 1))
        self.win_index = self.focused_window_index(self.row, self.col)
        # Each desktop remembers two things: which workspace is selected
        # on it, and exactly where its wheel was left standing. The second
        # has to be the continuous offset, not the column — a row left
        # mid-spin is somewhere between two columns, and rounding it to
        # the nearest one snaps every card on that row as you page away.
        self.row_cols = {self.row: self.col}
        self.row_offsets = {self.row: float(self.col)}
        self.off_x, self.off_y = float(self.col), float(self.row)
        self.target_x, self.target_y = self.off_x, self.off_y

    def focused_window_index(self, row: int, col: int):
        windows = self.slot_at(row, col).windows if self.rows else []
        if not windows:
            return None
        return next((i for i, w in enumerate(windows) if w.focused), 0)

    def slot_at(self, row: int, col: int):
        band = self.rows[row % len(self.rows)]
        return band[col % len(band)] if band else None

    def current_slot(self):
        return self.slot_at(self.row, self.col) if self.rows else None

    def current_window(self):
        slot = self.current_slot()
        if slot is None or self.win_index is None or not slot.windows:
            return None
        return slot.windows[self.win_index % len(slot.windows)]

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

    # -- shot decoding ---------------------------------------------------

    def near_centre(self, row: int, col: int) -> bool:
        """Is this card part of what you see as the sphere unfolds?"""
        rows = len(self.rows)
        band = len(self.rows[row]) if rows else 0
        if not band:
            return False
        d_row = axis_distance(row, self.off_y, rows)
        d_col = axis_distance(col, self.row_center(row), band)
        return max(abs(d_row), abs(d_col)) <= RETAIN_STEPS + 0.01

    def shot_stamp(self, slot: Slot, full: bool = False):
        """(name, mtime, resolution) — what a cached render depends on.

        Memoised for the length of one opening. This is reached from
        face_key, which runs for every card on every frame, and the mtime
        behind it comes from a stat(): left unmemoised that was a
        filesystem call per card per frame — some thirteen hundred a
        second — and it dominated the frame time by an order of
        magnitude over the drawing itself.
        """
        key = (slot.name, full)
        found = self._stamps.get(key)
        if found is not None:
            return found
        if slot.workspace is None:
            found = (slot.name, None, full)
        else:
            try:
                found = (slot.name, slot.workspace.shot.stat().st_mtime_ns,
                         full)
            except OSError:
                found = (slot.name, None, full)
        self._stamps[key] = found
        return found

    def decode_shot(self, slot: Slot, retain: bool = False,
                    full: bool = False):
        """Decode a workspace screenshot.

        Only the card facing the camera when the overview opens is ever
        drawn at full size — it fills the screen for the first frame of
        the zoom. Every other card tops out around a quarter of the
        width, so decoding those at half resolution costs nothing
        visible, takes a quarter of the memory, and is faster besides:
        libjpeg scales during decode rather than after.
        """
        name, version, _full = self.shot_stamp(slot, full)
        ident = (name, full)
        cached = _shot_cache.get(ident)
        if cached is not None and cached[0] == version:
            trace("decode:hit", ws=name, full=full)
            return cached[1]
        trace("decode:miss", ws=name, full=full)
        pixbuf = None
        try:
            if not self.args.dummy and slot.workspace is not None \
                    and slot.workspace.shot.exists():
                path = str(slot.workspace.shot)
                if full:
                    pixbuf = GdkPixbuf.Pixbuf.new_from_file(path)
                else:
                    _x, _y, ow, oh = slot.workspace.rect
                    pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                        path, max(160, int(ow * SMALL_SHOT_SCALE)),
                        max(100, int(oh * SMALL_SHOT_SCALE)), True)
        except (GLib.Error, OSError):
            pixbuf = None
        if pixbuf is not None and (pixbuf.get_width() < 1 or pixbuf.get_height() < 1):
            pixbuf = None
        trace("decode:done", ws=name, full=full)
        if not retain:
            return pixbuf
        cache_put(_shot_cache, ident, (version, pixbuf), SHOT_CACHE_BYTES)
        return pixbuf

    def start_decoding(self):
        """Native-resolution shots cost ~13ms each to decode, so decoding
        every one on the frame the window maps would eat a chunk of the
        open animation. The facing card is decoded synchronously — it is
        the frame that has to pass for the live desktop — and the rest
        arrive on a worker thread. They fade in from nothing, so pixels
        landing a few frames late are invisible."""
        facing = self.current_slot()
        if facing is None:
            return
        # This one fills the screen on the first frame, so it alone is
        # decoded at the screenshot's own resolution.
        self._zoom_slot = facing.name
        self._pixbufs[facing.name] = self.decode_shot(facing, retain=True,
                                                      full=True)
        # Draw its face now, before the window is mapped. Otherwise the
        # first frame of the animation carries a full-resolution cairo
        # render as well as the upload, and starts by dropping frames.
        self.face_surface(facing, self.row, self.col, retain=True)

        rest = [slot for row in self.rows for slot in row
                if slot.name != facing.name]
        # Anything already decoded on a previous open is taken straight
        # from the cache. Marking it "decoding" would make its card wait
        # for a worker that has nothing to do, which is what left the
        # sphere assembling itself a card at a time on every open.
        pending = []
        for slot in rest:
            name, version, _full = self.shot_stamp(slot)
            cached = _shot_cache.get((name, False))
            if cached is not None and cached[0] == version:
                self._pixbufs[slot.name] = cached[1]
            elif slot.workspace is not None and slot.workspace.shot.exists():
                pending.append(slot)
        self._decoding = {s.name for s in pending}
        rest = pending
        if not rest:
            return

        def worker():
            for slot in rest:
                if self._closing:
                    return
                # retain: every decoded screenshot is kept, so the next
                # open finds it rather than decoding the whole sphere
                # again one workspace at a time.
                GLib.idle_add(self._publish_pixbuf, slot.name,
                              self.decode_shot(slot, retain=True))

        threading.Thread(target=worker, daemon=True).start()

    def _publish_pixbuf(self, name: str, pixbuf):
        if self.open_t < 1.0:
            # A decode landing mid zoom-out invalidates that card's face
            # and costs a rebuild right when the animation can least
            # afford one. A dozen of them arrive across those few hundred
            # milliseconds, which is most of the stutter. Hold them.
            self._held_pixbufs[name] = pixbuf
            self._face_pending = True
            return GLib.SOURCE_REMOVE
        self.apply_pixbuf(name, pixbuf)
        return GLib.SOURCE_REMOVE

    def apply_pixbuf(self, name: str, pixbuf) -> None:
        # The shot behind this card is new, so its memoised stamp is not.
        self._stamps.pop((name, False), None)
        self._stamps.pop((name, True), None)
        self._pixbufs[name] = pixbuf
        self._decoding.discard(name)
        # The face now has real pixels in it, so every cached rendering of
        # it is out of date.
        self.drop_textures(name)

    def release_held_pixbufs(self) -> None:
        """Apply everything that decoded while the sphere was still
        unfolding."""
        held, self._held_pixbufs = self._held_pixbufs, {}
        for name, pixbuf in held.items():
            self.apply_pixbuf(name, pixbuf)
        if held:
            self._face_pending = True
        if not self._closing:
            self.redraw()
        return GLib.SOURCE_REMOVE

    def pixbuf_for(self, slot: Slot):
        return self._pixbufs.get(slot.name)

    def shot_pending(self, slot: Slot) -> bool:
        return slot.name in self._decoding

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
        # Exponential approach on both axes: frame-rate independent, and
        # it never overshoots when the target moves again mid-travel.
        settle = 1 - math.exp(-dt / WHEEL_TAU)
        for axis in ("x", "y"):
            current = getattr(self, f"off_{axis}")
            target = getattr(self, f"target_{axis}")
            delta = target - current
            if abs(delta) > 0.0005:
                setattr(self, f"off_{axis}", current + delta * settle)
                moved = True
            elif delta:
                setattr(self, f"off_{axis}", target)
                moved = True
        if moved:
            self.redraw()
        return GLib.SOURCE_CONTINUE

    def row_center(self, row: int) -> float:
        """The column a row is centred on.

        Only the highlighted row follows the scroll; every other desktop
        stays where you left it. Sharing one offset meant scrolling the
        equator dragged all the other rows sideways too, which made the
        sphere feel like it was sliding under you rather than turning.
        """
        count = len(self.rows[row])
        if count <= 1:
            return 0.0
        if row == self.row:
            # Not clamped. Wrapping runs the offset past the last column
            # on purpose and axis_distance takes it modulo the row;
            # clamping it here froze the wheel after one lap round until
            # the offset wandered back into range.
            return float(self.off_x)
        # Where this row was left standing. Not clamped either, for the
        # same reason: a row left mid-wrap is legitimately past its end.
        return float(self.row_offsets.get(row, self.row_cols.get(row, 0)))

    def cards(self) -> list:
        """(row, col, slot, rect, alpha, z) for every drawn card, furthest
        first so painting in order puts the facing one on top."""
        out_w, out_h = self.output_size()
        rows, frac = len(self.rows), self.card_frac()
        eased = ease_out_cubic(self.open_t)
        found = []
        for r, band in enumerate(self.rows):
            for d_row in axis_copies(r, self.off_y, rows, MAX_LAT_STEPS + 0.5):
                centre = self.row_center(r)
                for c, slot in enumerate(band):
                    for d_col in axis_copies(c, centre, len(band),
                                             MAX_LON_STEPS + 0.5):
                        alpha = opening_alpha(d_col, d_row, self.open_t,
                                              self._from_desktop)
                        if alpha <= MIN_DRAW_ALPHA:
                            continue
                        rect = opening_slot(d_col, d_row, out_w, out_h,
                                            self.open_t, self._from_desktop,
                                            frac)
                        if rect[4] <= CULL_Z:
                            continue
                        _corners, _z, sphere_point = card_quad(
                            d_col, d_row, out_w, out_h, frac)
                        point = blend_to_sphere(sphere_point, rect[:4], eased)
                        quad = tuple(point(u, v) for u, v in
                                     ((0, 0), (1, 0), (1, 1), (0, 1)))
                        found.append((r, c, slot, rect[:4], alpha, rect[4],
                                      d_col, d_row, quad, point))
        found.sort(key=lambda item: item[5])
        return found

    # -- GPU drawing -----------------------------------------------------

    def on_gl_realize(self, area):
        area.make_current()
        if area.get_error() is not None:
            self.gl = None
            return
        try:
            self.gl = sphere_gl.SphereRenderer()
            print("overview: GL renderer up", file=sys.stderr, flush=True)
        except Exception as exc:       # no GL, or a driver that says no
            self.gl = None
            print(f"overview: GL renderer failed: {exc}",
                  file=sys.stderr, flush=True)
        if self.gl is None:
            GLib.idle_add(self.fall_back_to_cpu)

    def fall_back_to_cpu(self):
        """Swap the GL area for a plain drawing area.

        The cairo renderer is still here and still correct — it just
        approximates the curve with a grid of affine patches instead of
        evaluating it per vertex. Better a faceted sphere than none.
        """
        if self.gl is not None or self._closing:
            return GLib.SOURCE_REMOVE
        print("overview: no GL context, drawing on the CPU",
              file=sys.stderr, flush=True)
        events = self.canvas.get_events()
        self.remove(self.canvas)
        self.canvas = Gtk.DrawingArea()
        self.canvas.add_events(events)
        self.canvas.connect("draw", self.on_draw)
        self.canvas.connect("button-press-event", self.on_click)
        self.canvas.connect("motion-notify-event", self.on_motion)
        self.canvas.connect("scroll-event", self.on_scroll)
        self.canvas.connect("enter-notify-event", self.on_pointer_entered)
        self.add(self.canvas)
        self.canvas.show_all()
        self.canvas.add_tick_callback(self.on_tick)
        return GLib.SOURCE_REMOVE

    def on_gl_unrealize(self, area):
        """Hand the textures back before the context goes.

        Dropping the Python references is not enough: the names belong to
        the GL context, and popupd builds a fresh overview — and so a
        fresh context — on every open. Left undeleted they accumulated
        tens of megabytes per open for the life of the daemon.
        """
        try:
            area.make_current()
            if area.get_error() is None:
                from OpenGL import GL
                doomed = [v[1] for v in self._textures.values() if v and v[1]]
                doomed += [t for t, _w, _h in self._text_cache.values()
                           if isinstance(t, int) and t]
                doomed += self._stale_textures
                if doomed:
                    GL.glDeleteTextures(doomed)
        except Exception:
            pass
        self._stale_textures = []
        self.gl = None
        self._textures.clear()
        self._text_cache.clear()

    def drop_textures(self, name: str = None) -> None:
        """Retire cached faces. Deleting a texture needs a current GL
        context, so it is deferred to the next render rather than done
        here.

        `name` scopes it to one workspace. Dropping everything each time
        a screenshot finished decoding meant every card was rebuilt once
        per decode — thirteen faces times a dozen decodes, landing in the
        middle of the zoom-out.
        """
        for ident in [k for k in self._textures
                      if name is None or k[0] == name]:
            held = self._textures.pop(ident, None)
            if held and held[1]:
                self._stale_textures.append(held[1])
        for key in [k for k in self._faces if name is None or k[1] == name]:
            self._faces.pop(key, None)

    def redraw(self) -> None:
        """One entry point, because a GLArea wants queue_render and a
        DrawingArea wants queue_draw."""
        if self.gl is not None:
            self.canvas.queue_render()
        else:
            self.canvas.queue_draw()

    def device_scale(self) -> float:
        try:
            return float(self.canvas.get_scale_factor() or 1)
        except (AttributeError, TypeError):
            return 1.0

    def face_texture(self, slot: Slot, row: int, col: int,
                     alpha: float = 1.0):
        """The card's flat face, on the GPU.

        Keyed by identity with the screenshot's version alongside, so a
        recaptured workspace replaces its texture rather than adding one
        next to it. Keying by version meant a fresh texture on every open
        and no way to notice the old one had become unreachable.
        """
        key = self.face_key(slot, row, col)
        version, ident = key[0], key[1:]
        held = self._textures.get(ident)
        if held is not None and held[0] == version:
            return held[1]
        trace("texture:need", ws=slot.name)
        cached = _face_cache.get(key[1:])
        if (self.open_t < 1.0 and alpha < FAINT_FACE_ALPHA
                and (cached is None or cached[0] != key[0])):
            # Mid zoom-out this card is barely there. Building its face
            # now costs a frame of the animation to show something you
            # cannot see yet; it can wait until the sphere has settled.
            self._face_pending = True
            return None
        if self.shot_pending(slot):
            # Its screenshot is still decoding, so a face built now would
            # be an empty card that is thrown away moments later. Wait
            # for the pixels — the card is fading in regardless.
            self._face_pending = True
            return None
        shared = _face_cache.get(ident)
        fresh = shared is None or shared[0] != version
        if fresh and self._face_budget <= 0:
            # Out of budget for this frame. Only *rendering* a face is
            # expensive; one already drawn on a previous open costs an
            # upload, so it never waits.
            self._face_pending = True
            return None
        if fresh:
            self._face_budget -= 1
        # retain=False: the surface is wanted only long enough to become
        # a texture. The window is resident now, so its GL context — and
        # everything uploaded into it — outlives an opening; keeping the
        # cairo copy as well was ~40MB of the same pixels held twice, to
        # rebuild textures that never need rebuilding.
        surface = self.face_surface(slot, row, col, retain=False)
        if surface is None:
            return None
        try:
            texture = sphere_gl.upload_surface(surface)
        except Exception:
            texture = None
        trace("texture:uploaded", ws=slot.name)
        # Let the pixels go. The window is resident, so its GL context —
        # and everything uploaded into it — outlives an opening; holding
        # the cairo copy as well was the same pixels stored twice, to
        # rebuild textures that never need rebuilding. Measured at ~40MB.
        #
        # A face that must be drawn again — the selection moved, or the
        # screenshot changed — is re-rendered from the screenshot, which
        # is still cached. Measured across repeated navigation runs that
        # costs nothing detectable: median and p90 frame times are within
        # noise of keeping it, and the occasional slow frame occurs
        # either way.
        #
        # This covers the facing card's face too. It is drawn before the
        # window maps so the first frame does not have to, and once that
        # frame has uploaded it there is nothing left for it to do.
        self._faces.pop(key, None)
        _face_cache.pop(ident, None)
        # Retire the texture this one replaces, and store under the same
        # identity the lookup above uses. Storing under the full key —
        # which leads with the screenshot's version — meant the lookup
        # never matched, so every card re-uploaded its face on every
        # frame and leaked the one before it.
        if held is not None and held[1]:
            self._stale_textures.append(held[1])
        self._textures[ident] = (version, texture)
        self.prune_faces(ident)
        return texture

    def prune_faces(self, keep: tuple) -> None:
        """The facing card's face is rendered at full screenshot
        resolution, which is nine megabytes. Only one card is facing at a
        time, so retire the others rather than accumulating one per card
        ever selected.

        Only ever called for a facing key: building an ordinary card's
        face must not evict the facing one, or it would be re-rendered at
        full resolution every frame.
        """
        # ident is (name, is_add, facing, ...)
        if not keep[2]:
            return
        for ident in [k for k in self._textures if k[2] and k != keep]:
            held = self._textures.pop(ident, None)
            if held and held[1]:
                self._stale_textures.append(held[1])

    def text_texture(self, text: str, size: float, rgb: tuple,
                     bold: bool = False):
        """(texture, width, height) for a line of text, cached by content.
        Positions move every frame; the glyphs do not."""
        key = (text, size, rgb, bold)
        if key in self._text_cache:
            return self._text_cache[key]
        made = text_surface(text, size, rgb, bold, self.device_scale())
        entry = None
        if made is not None:
            surface, width, height = made
            try:
                entry = (sphere_gl.upload_surface(surface), width, height)
            except Exception:
                entry = None
        self._text_cache[key] = entry
        return entry

    def gl_text(self, text: str, x: float, y: float, size: float, rgb: tuple,
                alpha: float, bold: bool = False, width: float = None):
        entry = self.text_texture(text, size, rgb, bold)
        if entry is None or entry[0] is None or alpha <= 0.01:
            return 0.0
        texture, tw, th = entry
        if width is not None and tw > width:
            return 0.0                 # would not fit; better to say nothing
        out_w, out_h = self.output_size()
        self.gl.blit(out_w, out_h, (x, y, tw, th), texture, alpha)
        return tw

    def on_gl_render(self, area, _context):
        if self.gl is None:
            return False
        frame_started = time.perf_counter()
        out_w, out_h = self.output_size()
        scale = self.device_scale()
        if self._stale_textures:
            try:
                from OpenGL import GL
                GL.glDeleteTextures(self._stale_textures)
            except Exception:
                pass
            self._stale_textures = []
        self._face_budget = FACE_BUILD_BUDGET
        self._face_pending = False
        if self._held_pixbufs and self.open_t >= 1.0:
            self.release_held_pixbufs()
        self.gl.begin(int(out_w * scale), int(out_h * scale))
        eased = ease_out_cubic(self.open_t)

        self.gl.fill(out_w, out_h, (0.0, 0.0, float(out_w), float(out_h)),
                     (*SCRIM_RGB, SCRIM_ALPHA * eased))

        t_cards = time.perf_counter()
        self._cards = self.cards()
        t_geom = time.perf_counter()
        radius = sphere_radius(out_w, out_h, self.card_frac())
        lon_step, lat_step = sphere_steps(out_w, out_h, self.card_frac())
        half_lon, half_lat = half_angles(out_w, out_h, self.card_frac())
        sphere = sphere_gl.Sphere(
            centre=(out_w / 2, sphere_center_y(out_h)), radius=radius,
            view_distance=VIEW_DISTANCE, step_rad=(lon_step, lat_step),
            half_rad=(half_lon, half_lat), curve=eased)

        batch = []
        for (row, col, slot, rect, alpha, z, d_col, d_row,
             _quad, _point) in self._cards:
            texture = self.face_texture(slot, row, col, alpha)
            if texture is None:
                continue
            facing = (row == self.row and col == self.col
                      and abs(d_col) < 0.5 and abs(d_row) < 0.5)
            batch.append(sphere_gl.Card(
                texture=texture, d_col=d_col, d_row=d_row,
                flat_rect=tuple(float(v) for v in rect), alpha=alpha, z=z,
                tint=(0.0, 0.0, 0.0, 0.0) if facing else (0.0, 0.0, 0.0, 0.0)))
        t_tex = time.perf_counter()
        self.gl.draw_cards(out_w, out_h, sphere, batch)
        t_draw = time.perf_counter()
        if not self._reported and self.open_t >= 1.0:
            self._reported = True
            GLib.timeout_add(400, lambda: (trace_dump("open"),
                                           GLib.SOURCE_REMOVE)[-1])
            print(f"overview: settled curve={eased:.2f} cards={len(batch)} "
                  f"rows={len(self.rows)} out={out_w}x{out_h} "
                  f"scale={scale} radius={radius:.0f}",
                  file=sys.stderr, flush=True)

        self.gl_header(out_w, eased)
        now = time.perf_counter()
        trace("frame", open_t=round(self.open_t, 3), cards=len(batch),
              ms=round((now - frame_started) * 1000, 2),
              geom=round((t_geom - t_cards) * 1000, 2),
              tex=round((t_tex - t_geom) * 1000, 2),
              draw=round((t_draw - t_tex) * 1000, 2),
              text=round((now - t_draw) * 1000, 2),
              pending=self._face_pending)
        if self._face_pending:
            # Something was deferred; come back for it.
            GLib.idle_add(self.redraw)
        return True


    def gl_header(self, width: int, eased: float):
        title, subtitle = self.header_text()
        margin = 36
        self.gl_text(title, margin, 8, 17, TEXT_RGB, eased, bold=True)
        self.gl_text(subtitle, margin, 31, 11, MUTED_RGB, eased)
        hint = ("↹ ← →  workspace    ↑ ↓  desktop    ⇧← →  window"
                "    ⏎  focus    esc")
        entry = self.text_texture(hint, 10, MUTED_RGB, False)
        if entry is not None and entry[0] is not None:
            self.gl_text(hint, width - margin - entry[1], 20, 10, MUTED_RGB,
                         eased * 0.8)

    def header_text(self) -> tuple:
        slot = self.current_slot()
        if slot is None:
            return "No workspaces", ""
        win = self.current_window()
        where = f"desktop {slot.desktop}  ·  workspace {slot.local}"
        if slot.is_add:
            return "New desktop", "⏎ or click to make one and go there"
        if slot.workspace is None:
            return f"Workspace {slot.local}", f"{where}  ·  not created yet"
        if win is None:
            return f"Workspace {slot.local}", f"{where}  ·  empty"
        return (win.title or win.app_id), f"{win.app_id}  ·  {where}"

    # -- CPU drawing (fallback when GL is unavailable) --------------------

    def on_draw(self, widget, cr):
        out_w = widget.get_allocated_width()
        eased = ease_out_cubic(self.open_t)

        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(*SCRIM_RGB, SCRIM_ALPHA * eased)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)

        t_cards = time.perf_counter()
        self._cards = self.cards()
        t_geom = time.perf_counter()
        for (row, col, slot, rect, alpha, _z, d_col, d_row,
             quad, point) in self._cards:
            self.draw_card(cr, row, col, slot, rect, alpha, eased,
                           facing=(row == self.row and col == self.col
                                   and abs(d_col) < 0.5 and abs(d_row) < 0.5),
                           quad=quad, point=point,
                           distance=max(abs(d_col), abs(d_row)))
        self.draw_header(cr, out_w, eased)
        return False

    def draw_header(self, cr, width: int, eased: float):
        slot = self.current_slot()
        title, subtitle = "No workspaces", ""
        if slot is not None:
            win = self.current_window()
            where = f"desktop {slot.desktop}  ·  workspace {slot.local}"
            if slot.is_add:
                title = "New desktop"
                subtitle = "⏎ or click to make one and go there"
            elif slot.workspace is None:
                title = f"Workspace {slot.local}"
                subtitle = f"{where}  ·  not created yet"
            elif win is None:
                title = f"Workspace {slot.local}"
                subtitle = f"{where}  ·  empty"
            else:
                title = win.title or win.app_id
                subtitle = f"{win.app_id}  ·  {where}"
        margin = 36
        inner = max(1, width - 2 * margin)
        draw_text(cr, title, margin, 8, inner * 0.34, 17, TEXT_RGB, eased, bold=True)
        draw_text(cr, subtitle, margin, 31, inner * 0.34, 11, MUTED_RGB, eased)
        hint = ("↹ ← →  workspace    ↑ ↓  desktop    ⇧← →  window"
                "    ⏎  focus    esc")
        draw_text(cr, hint, margin + inner * 0.62, 20, inner * 0.38, 10,
                  MUTED_RGB, eased * 0.8)

    def draw_card(self, cr, row: int, col: int, slot: Slot, rect: tuple,
                  alpha: float, eased: float, facing: bool = False,
                  quad=None, point=None, distance: float = 0.0):
        x, y, w, h = rect
        if w < 2 or h < 2 or alpha <= 0.02:
            return
        out_w = self.output_size()[0]
        shrink = min(1.0, w / (out_w * 0.8)) if out_w else 1.0
        radius = CARD_RADIUS * eased * shrink

        if slot.is_add:
            self.draw_add_card(cr, rect, alpha, eased, facing, radius)
            return

        # A card that projects to a rectangle — the facing one, and the
        # full-screen desktop during the zoom-out — is painted straight
        # onto the canvas at full resolution. Only a card with real taper
        # takes the warp, and those are small, so the expensive path is
        # never the one carrying the detail you are actually reading.
        if point is not None and quad is not None and not quad_is_rectangular(quad):
            surface = self.face_surface(slot, row, col)
            if surface is not None:
                warp_blit(cr, surface, point, warp_cells(distance), alpha)
                return

        self.paint_face(cr, row, col, slot, rect, alpha, eased, facing,
                        radius)

    def zooming_from(self, slot: Slot) -> bool:
        """True only for the card the current zoom-out started from,
        while that zoom is still running."""
        return slot.name == self._zoom_slot and self.open_t < 1.0

    def face_key(self, slot: Slot, row: int, col: int) -> tuple:
        """(version, identity...). The version leads so the shared cache
        can key on identity alone and keep one entry per card, replacing
        it when the screenshot behind it changes."""
        facing = row == self.row and col == self.col
        _name, version, _full = self.shot_stamp(slot)
        return (version, slot.name, slot.is_add, facing,
                facing and self.zooming_from(slot),
                self.win_index if facing else None,
                self._hover if facing else None,
                slot.workspace is not None,
                tuple(w.con_id for w in slot.windows),
                self.pixbuf_for(slot) is not None, self.shot_pending(slot),
                self.label_text(slot))

    def face_surface(self, slot: Slot, row: int, col: int,
                     retain: bool = False):
        """The card painted flat, cached, ready to be warped onto the
        sphere. Size is fixed rather than following the on-screen card, so
        spinning the wheel costs no re-rendering — only the warp, which is
        a handful of blits."""
        key = self.face_key(slot, row, col)
        cached = self._faces.get(key)
        if cached is not None:
            return cached
        ident, version = key[1:], key[0]
        shared = _face_cache.get(ident)
        if shared is not None and shared[0] == version:
            trace("face:hit", ws=slot.name, facing=ident[2])
            self._faces[key] = shared[1]
            return shared[1]
        trace("face:miss", ws=slot.name, facing=ident[2],
              had=shared is not None)
        out_w, out_h = self.output_size()
        facing = row == self.row and col == self.col
        if facing and self.zooming_from(slot):
            # The card the zoom-out starts from, and only that one. It
            # fills the screen on the first frame, so it is rendered at
            # its screenshot's own resolution: resampled once on the way
            # to the screen rather than squeezed through an intermediate
            # texture and resampled twice.
            pixbuf = self.pixbuf_for(slot)
            width = pixbuf.get_width() if pixbuf is not None else int(out_w)
            width = max(64, min(FACE_MAX_PX, width))
        elif facing:
            # Any other card at the front is only ever drawn at the
            # facing card's size, so rendering it at the screenshot's
            # full size would be four times the work for pixels nothing
            # can show — and that work lands mid-navigation.
            pixbuf = self.pixbuf_for(slot)
            want = out_w * CARD_W_FRAC * self.device_scale() * FACE_OVERSAMPLE
            if pixbuf is not None:
                want = min(want, pixbuf.get_width())
            width = max(64, min(FACE_MAX_PX, int(want)))
        else:
            # Sized for the card this actually is, not for the facing one.
            # A neighbour is barely half the width of the card at the
            # front, so sizing every face for the front meant rendering
            # roughly six times the pixels needed — and face rendering is
            # the most expensive thing in a frame.
            widest = (sphere_slot(NEAR_CARD_STEPS, 0, out_w, out_h,
                                  self.card_frac())[2] * self.device_scale())
            width = max(64, min(FACE_MAX_PX, int(widest * FACE_OVERSAMPLE)))
        height = max(40, int(width * (out_h / out_w if out_w else 0.625)
                             * (1.0 + LABEL_BAND)))
        try:
            surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
        except (MemoryError, cairo.Error):
            return None
        face = cairo.Context(surface)
        rect = (0.0, 0.0, float(width), float(height))
        # A face is rendered far larger than the card is drawn, so
        # anything sized in pixels — text, gutters, corner radii, icons —
        # has to be scaled by the same factor or it arrives on screen a
        # fifth of the size it was written as.
        ui = width / max(1.0, out_w * self.card_frac())
        if slot.is_add:
            self.draw_add_card(face, rect, 1.0, 1.0, facing,
                               CARD_RADIUS * ui, ui, slot)
        else:
            self.paint_face(face, row, col, slot, rect, 1.0, 1.0, facing,
                            CARD_RADIUS * ui, ui)
        surface.flush()
        trace("face:rendered", ws=slot.name, px=f"{width}x{height}")
        self._faces[key] = surface
        if retain:
            cache_put(_face_cache, key[1:], (key[0], surface),
                      FACE_CACHE_BYTES)
        return surface

    @staticmethod
    def split_face(rect: tuple) -> tuple:
        """(picture, label band). The band is part of the card's surface,
        not something drawn over the top of it."""
        x, y, w, h = rect
        band = h * LABEL_BAND / (1.0 + LABEL_BAND)
        return (x, y, w, h - band), (x, y + h - band, w, band)

    def paint_face(self, cr, row: int, col: int, slot: Slot, rect: tuple,
                   alpha: float, eased: float, facing: bool, radius: float,
                   ui: float = 1.0):
        """Everything on a card's surface: ground, window tiles, border,
        and the label band along the bottom."""
        whole = rect
        rect, band = self.split_face(rect)
        x, y, w, h = rect
        cr.save()
        rounded_rect(cr, x, y, w, h, radius)
        cr.clip()
        cr.set_source_rgba(*CARD_RGB, alpha)
        cr.paint()
        if slot.windows:
            pixbuf = self.pixbuf_for(slot)
            pending = self.shot_pending(slot)
            for w_index, win in enumerate(slot.windows):
                self.draw_tile(cr, slot, row, col, w_index, win, rect, pixbuf,
                               alpha, eased, facing, pending, ui)
        else:
            label = "new" if slot.workspace is None else "empty"
            draw_text(cr, label, x, y + h / 2 - 8 * ui, w, 11 * ui, MUTED_RGB,
                      alpha, center=True)
        cr.restore()

        rounded_rect(cr, x + 0.5, y + 0.5, w - 1, h - 1, radius)
        if facing:
            cr.set_source_rgba(*ACCENT_RGB, alpha * eased)
            cr.set_line_width(2 * ui)
        else:
            cr.set_source_rgba(*BORDER_RGB, alpha * eased)
            cr.set_line_width(1 * ui)
        cr.stroke()
        self.draw_label(cr, slot, band, alpha * eased, ui)

    def draw_add_card(self, cr, rect: tuple, alpha: float, eased: float,
                      facing: bool, radius: float, ui: float = 1.0,
                      slot: Slot = None):
        """The new-desktop seat: a card-shaped dashed outline with a plus,
        so it reads as "a desktop could go here" rather than as a control
        bolted onto the chrome."""
        whole = rect
        rect, band = self.split_face(rect)
        x, y, w, h = rect
        hovered = self._hover_add
        accent = facing or hovered
        cr.save()
        rounded_rect(cr, x + 1, y + 1, w - 2, h - 2, radius)
        cr.set_source_rgba(*CARD_RGB, alpha * (0.85 if accent else 0.55))
        cr.fill()
        cr.set_dash([7.0 * ui, 6.0 * ui])
        cr.set_line_width((2 if accent else 1.5) * ui)
        cr.set_source_rgba(*(ACCENT_RGB if accent else BORDER_RGB),
                           alpha * eased)
        rounded_rect(cr, x + 1.5 * ui, y + 1.5 * ui, w - 3 * ui, h - 3 * ui,
                     radius)
        cr.stroke()
        cr.restore()
        # Sized against the card rather than in fixed pixels, so it reads
        # at the same weight whatever the card is drawn at.
        glyph = h * ADD_GLYPH_FRAC
        if glyph >= 8:
            draw_text(cr, "+", x, y + h / 2 - glyph * 0.86, w, glyph,
                      ACCENT_RGB if accent else MUTED_RGB, alpha * eased,
                      bold=True, center=True)
        label = h * ADD_LABEL_FRAC
        if h > 60 * ui and label >= 7:
            draw_text(cr, "New desktop", x, y + h / 2 + glyph * 0.34, w,
                      label, TEXT_RGB if accent else MUTED_RGB, alpha * eased,
                      bold=True, center=True)
        if slot is not None:
            self.draw_label(cr, slot, band, alpha * eased, ui)

    def draw_tile(self, cr, slot: Slot, row: int, col: int, w_index: int,
                  win: Window, card: tuple, pixbuf, alpha: float,
                  eased: float, facing: bool, pending: bool = False,
                  ui: float = 1.0):
        """One window, in its real place in the workspace's split layout.

        The gutter and corner rounding scale with the zoom, so at t=0 the
        tiles butt together into one seamless image (the live desktop) and
        only separate into a grid as the card pulls back."""
        ws_rect = slot.workspace.rect if slot.workspace is not None else (0, 0, 1, 1)
        tx, ty, tw, th = map_rect(win.rect, ws_rect, card)
        gap = TILE_GAP * eased * ui
        tx, ty = tx + gap, ty + gap
        tw, th = max(2.0, tw - 2 * gap), max(2.0, th - 2 * gap)
        radius = TILE_RADIUS * eased * ui
        selected = facing and w_index == self.win_index
        hovered = self._hover == (row, col, w_index)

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
            self.draw_icon_tile(cr, win, (tx, ty, tw, th), alpha, ui)
        if facing and not selected:
            # Push unpicked windows back so the selection reads at a glance.
            cr.set_source_rgba(*CARD_RGB, alpha * eased * (0.18 if hovered else 0.42))
            cr.paint()
        cr.restore()

        rounded_rect(cr, tx + 0.5, ty + 0.5, tw - 1, th - 1, radius)
        if selected:
            cr.set_source_rgba(*ACCENT_RGB, alpha * eased)
            cr.set_line_width(2 * ui)
        elif hovered:
            cr.set_source_rgba(*TEXT_RGB, alpha * eased)
            cr.set_line_width(1.5 * ui)
        else:
            cr.set_source_rgba(*BORDER_RGB, alpha * eased * 0.85)
            cr.set_line_width(1 * ui)
        cr.stroke()
        if selected and tw > 70 * ui and th > 28 * ui:
            chip = min(tw - 10 * ui, (14 + len(win.app_id) * 7) * ui)
            cr.set_source_rgba(*ACCENT_RGB, alpha * 0.92)
            rounded_rect(cr, tx + 6 * ui, ty + 6 * ui, chip, 17 * ui, 4 * ui)
            cr.fill()
            draw_text(cr, win.app_id, tx + 11 * ui, ty + 7 * ui,
                      chip - 10 * ui, 10 * ui, (0.09, 0.09, 0.13), alpha,
                      bold=True)

    def draw_icon_tile(self, cr, win: Window, tile: tuple, alpha: float,
                       ui: float = 1.0):
        """No pixels for this window — show what it *is* instead: the app
        icon over its title. This is the first-run and no-grim path, so it
        is a designed state rather than a placeholder."""
        tx, ty, tw, th = tile
        cr.set_source_rgba(*TILE_RGB, alpha)
        cr.paint()
        icon_px = min(ICON_MAX_PX * ui, min(tw, th) * ICON_TILE_FRAC)
        pixbuf = load_icon(win.app_id) if icon_px >= 16 else None
        cx, cy = tx + tw / 2, ty + th / 2
        text_top = (cy + (icon_px / 2) + 6 * ui if pixbuf is not None
                    else cy - 16 * ui)
        if pixbuf is not None:
            pw, ph = pixbuf.get_width(), pixbuf.get_height()
            if pw > 0 and ph > 0:
                cr.save()
                cr.translate(cx - icon_px / 2, cy - icon_px / 2 - 6 * ui)
                cr.scale(icon_px / pw, icon_px / ph)
                Gdk.cairo_set_source_pixbuf(cr, pixbuf, 0, 0)
                cr.get_source().set_filter(cairo.FILTER_BILINEAR)
                cr.paint_with_alpha(alpha)
                cr.restore()
        if th < 40 * ui or tw < 60 * ui:
            return
        draw_text(cr, win.app_id, tx + 6 * ui, text_top, tw - 12 * ui,
                  11 * ui, TEXT_RGB, alpha, bold=True, center=True)
        if th > 76 * ui and win.title:
            draw_text(cr, win.title, tx + 6 * ui, text_top + 15 * ui,
                      tw - 12 * ui, 10 * ui, MUTED_RGB, alpha * 0.9,
                      center=True)

    def label_text(self, slot: Slot) -> tuple:
        """(left, right) label text for a card."""
        if slot.is_add:
            return "add a desktop here", ""
        count = len(slot.windows)
        left = f"{slot.local}   {count} window{'' if count == 1 else 's'}"
        if slot.workspace is None:
            return left, "reserved"
        if slot.visible:
            return left, "live"
        return left, humanize_age(float("inf") if self.args.dummy
                                  else workspace_shots.shot_age(slot.name))

    def draw_label(self, cr, slot: Slot, band: tuple, alpha: float,
                   ui: float = 1.0):
        """The card's caption, painted into the band at the foot of its
        own surface so it curves with the card."""
        if alpha <= 0.02:
            return
        x, y, w, h = band
        left, right = self.label_text(slot)
        size = h * 0.46
        if size < 4:
            return
        baseline = y + h * 0.22
        draw_text(cr, left, x + 6 * ui, baseline, w * 0.62, size, TEXT_RGB,
                  alpha, bold=True)
        if not right:
            return
        colour = LIVE_RGB if right == "live" else MUTED_RGB
        entry = draw_text(cr, right, x + w * 0.60, baseline, w * 0.38 - 6 * ui,
                          size * 0.86, colour, alpha)


    def step_workspace(self, delta: int):
        band = self.rows[self.row]
        if not band:
            return
        self.col = axis_step(self.col, delta, len(band))
        self.row_cols[self.row] = self.col
        self.win_index = self.focused_window_index(self.row, self.col)
        # Travel from where the wheel is *going*, not from where it has
        # got to. Basing each step on the live offset inherits however
        # far the animation is still behind, and that shortfall compounds
        # over a run of quick presses until the selected card is visibly
        # off centre.
        self.target_x = travel_target(self.target_x, delta, len(band), self.col)
        self.row_offsets[self.row] = self.target_x
        # Nothing here touches the vertical axis. Re-aiming it at the
        # bare row index would undo any wrapping it has done: after four
        # pages up the offset is four laps along, and float(row) is not
        # that position — it is the same desktop a whole lap back, so a
        # sideways step would spin the sphere all the way round to it.
        self.redraw()

    def step_desktop(self, delta: int):
        """Up and down the meridian. Desktops hold different numbers of
        workspaces, so the column is pulled back into range rather than
        landing you on nothing."""
        if len(self.rows) < 1:
            return
        # Leave the row at the position its selected column actually
        # names — its in-flight destination, not wherever the animation
        # had got to. Storing the mid-flight offset instead keeps a
        # fractional discrepancy between the wheel and the selection
        # that survives every later step, so the highlighted card sits
        # permanently off centre and paging appears to land somewhere
        # you did not ask for.
        self.row_offsets[self.row] = self.target_x
        self.row = axis_step(self.row, delta, len(self.rows))
        band = self.rows[self.row]
        self.col = min(self.row_cols.get(self.row, 0), max(0, len(band) - 1))
        self.row_cols[self.row] = self.col
        self.win_index = self.focused_window_index(self.row, self.col)
        self.target_y = travel_target(self.target_y, delta, len(self.rows),
                                      self.row)
        # Resume the arriving row where it was left, not at a column
        # index: the two differ by a whole lap once either has wrapped.
        self.off_x = self.target_x = float(
            self.row_offsets.get(self.row, float(self.col)))
        self.redraw()

    def step_window(self, delta: int):
        slot = self.current_slot()
        if slot is None or not slot.windows:
            return
        if self.win_index is None:
            self.win_index = 0
        else:
            self.win_index = (self.win_index + delta) % len(slot.windows)
        self.redraw()

    def go_to(self, row: int, col: int):
        changed_row = row % len(self.rows) != self.row
        if changed_row:
            self.row_offsets[self.row] = self.target_x
        self.row = row % len(self.rows)
        band = self.rows[self.row]
        self.col = col % len(band) if band else 0
        self.row_cols[self.row] = self.col
        if changed_row:
            self.off_x = float(self.row_offsets.get(self.row, float(self.col)))
        self.win_index = self.focused_window_index(self.row, self.col)
        self.target_x = axis_target(self.off_x, self.col, max(1, len(band)))
        self.target_y = axis_target(self.off_y, self.row, len(self.rows))
        self.row_offsets[self.row] = self.target_x
        self.redraw()

    def find_workspace(self, number: int):
        """A digit means a local slot on the desktop you are looking at,
        the same as `$mod+N` does outside the overview."""
        band = self.rows[self.row]
        for c, slot in enumerate(band):
            if slot.local == number:
                return (self.row, c)
        return None

    # -- new desktop -----------------------------------------------------

    def add_desktop(self, focus: bool = False):
        """Insert a desktop directly below this one, holding one workspace.

        The workspace is a reserved name, not a live sway workspace: sway
        destroys an empty workspace the moment you leave it, so one cannot
        be made to sit and wait. It becomes real the first time you go
        there, which from here is indistinguishable.

        `focus` goes there rather than staying to look at it: that is what
        picking the seat means, the same as picking any other card. `n`
        keeps the other reading — make one and carry on browsing."""
        if self.args.dummy:
            return
        existing = [row[0].desktop for row in self.rows if not row[0].is_add]
        fresh = desktops_model.next_desktop(existing)
        self.reserved = sorted(set(self.reserved) | {fresh})
        desktops_model.save(self.reserved)
        self.rows = build_rows(self.workspaces, self.reserved)
        self._hover_add = False
        if focus:
            self.switch_to(desktops_model.sway_num(fresh, 1))
            self.dismiss(keep=fresh)
            return
        index = next((i for i, row in enumerate(self.rows)
                      if not row[0].is_add and row[0].desktop == fresh), 0)
        self.go_to(index, 0)

    def sweep_blank_desktops(self, keep: int = 0) -> None:
        """Forget desktops that were asked for and never used.

        Only reservations can be blank across a session — sway itself
        drops an empty workspace as you leave it — so sweeping them is
        the whole of it. The desktop left on screen is spared: you are
        standing on it, and for a desktop just made that is the point."""
        if self.args.dummy or not self.reserved:
            return
        occupied = {desktops_model.desktop_of(ws.num) for ws in self.workspaces
                    if ws.num >= 1 and ws.windows}
        kept = desktops_model.surviving_reservations(
            self.reserved, occupied, keep=(keep or self.landing_desktop(),))
        if kept == self.reserved:
            return
        self.reserved = kept
        desktops_model.save(kept)

    def landing_desktop(self) -> int:
        """The desktop left showing once the overview goes away."""
        for row in self.rows:
            for slot in row:
                if slot.visible:
                    return slot.desktop
        return 0

    # -- input -----------------------------------------------------------

    def log_state(self, what: str) -> None:
        """Navigation state, for when the wheel does not go where it was
        asked. Off unless OVERVIEW_DEBUG is set."""
        if not DEBUG:
            return
        band = len(self.rows[self.row]) if self.rows else 0
        centred = (axis_distance(self.col, self.row_center(self.row), band)
                   if band else 0.0)
        print(f"overview[{what}] row={self.row} col={self.col} "
              f"off=({self.off_x:.3f},{self.off_y:.3f}) "
              f"target=({self.target_x:.3f},{self.target_y:.3f}) "
              f"centred={centred:+.3f} "
              f"offsets={ {k: round(v, 3) for k, v in self.row_offsets.items()} } "
              f"cols={self.row_cols}", file=sys.stderr, flush=True)

    def dismiss(self, keep: int = 0) -> None:
        """Put the overview away without tearing it down. Rebuilding it
        would mean a new GL context every time, and those are not fully
        reclaimed — that was tens of megabytes per open, forever.

        `keep` is the desktop being landed on, spared from the sweep of
        blank ones even though it has nothing in it yet."""
        trace_dump("while open")
        self.sweep_blank_desktops(keep)
        if self._hosted:
            self.hide()
            try:
                with open(workspace_shots.ACTIVE_FILE, encoding="utf-8") as fh:
                    if fh.read().strip() == "overview":
                        os.remove(workspace_shots.ACTIVE_FILE)
            except OSError:
                pass
        else:
            self.close()

    def on_key_press(self, _widget, event):
        key = event.keyval
        shift = bool(event.state & Gdk.ModifierType.SHIFT_MASK)
        if key == Gdk.KEY_Escape:
            self.dismiss()
        elif key in (Gdk.KEY_Right, Gdk.KEY_l):
            self.step_window(1) if shift else self.step_workspace(1)
        elif key in (Gdk.KEY_Left, Gdk.KEY_h):
            self.step_window(-1) if shift else self.step_workspace(-1)
        elif key == Gdk.KEY_Tab:
            self.step_workspace(-1 if shift else 1)
        elif key == Gdk.KEY_ISO_Left_Tab:
            self.step_workspace(-1)
        elif key in (Gdk.KEY_Down, Gdk.KEY_j):
            self.step_desktop(1)
        elif key in (Gdk.KEY_Up, Gdk.KEY_k):
            self.step_desktop(-1)
        elif key in (Gdk.KEY_n, Gdk.KEY_plus):
            self.add_desktop()
        elif key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space):
            self.activate()
        elif Gdk.KEY_1 <= key <= Gdk.KEY_9:
            self.jump_to_number(key - Gdk.KEY_0)
        elif key == Gdk.KEY_0:
            self.jump_to_number(10)
        else:
            return False
        self.log_state(Gdk.keyval_name(key) or str(key))
        return True

    def jump_to_number(self, number: int):
        """A digit spins to that workspace wherever it lives, across
        desktops, and selects it — it does not switch. Enter, or the same
        digit again, commits."""
        found = self.find_workspace(number)
        if found is None:
            return
        settled = (abs(self.target_x - self.off_x) < 0.01
                   and abs(self.target_y - self.off_y) < 0.01)
        if found == (self.row, self.col) and settled:
            self.activate()
            return
        self.go_to(*found)

    def on_scroll(self, _widget, event):
        """Horizontal scroll runs the equator, vertical the meridian —
        workspaces sideways, desktops up and down. A mouse wheel has only
        the vertical axis, so shift+wheel reaches the workspaces."""
        direction = event.direction
        now = time.monotonic()
        if direction != Gdk.ScrollDirection.SMOOTH:
            if now - self._smooth_at < DISCRETE_SUPPRESS_S:
                return True      # already counted as a smooth event
            shift = bool(event.state & Gdk.ModifierType.SHIFT_MASK)
            self.end_scroll_gesture()
            if direction == Gdk.ScrollDirection.UP:
                self.step_workspace(-1) if shift else self.step_desktop(-1)
            elif direction == Gdk.ScrollDirection.DOWN:
                self.step_workspace(1) if shift else self.step_desktop(1)
            elif direction == Gdk.ScrollDirection.LEFT:
                self.step_workspace(-1)
            elif direction == Gdk.ScrollDirection.RIGHT:
                self.step_workspace(1)
            return True

        self._smooth_at = now
        ok, dx, dy = event.get_scroll_deltas()
        if not ok:
            return True
        if hasattr(event, "is_stop") and event.is_stop:
            self.end_scroll_gesture()         # end of a touchpad fling
            return True
        if bool(event.state & Gdk.ModifierType.SHIFT_MASK) and not dx:
            dx, dy = dy, 0.0
        gap = now - self._scroll_at
        self._scroll_at = now
        if gap > SCROLL_IDLE_RESET_S:
            self.end_scroll_gesture()
        # A gesture commits to one axis and keeps it until it ends. A
        # trackpad swiped down still emits a little sideways jitter, and
        # letting each stray event switch axis threw away the travel
        # accumulated on the axis actually being used — the wheel would
        # stop moving and only pick up again by chance.
        if self._scroll_axis is None and (dx or dy):
            self._scroll_axis = "x" if abs(dx) > abs(dy) else "y"
        if self._scroll_axis == "x":
            delta, carry = dx, self._acc_x
        elif self._scroll_axis == "y":
            delta, carry = dy, self._acc_y
        else:
            return True
        units = scroll_units(self.event_is_touchpad(event), delta)
        steps, carry = accumulate_axis(carry, delta, gap, units)
        if self._scroll_axis == "x":
            self._acc_x = carry
            if steps:
                self.step_workspace(steps)
        else:
            self._acc_y = carry
            if steps:
                self.step_desktop(steps)
        return True

    def end_scroll_gesture(self):
        self._acc_x = self._acc_y = 0.0
        self._scroll_axis = None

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
        """What is under the pointer: (row, col, w_index) for a window on
        the facing card, (row, col, None) for any card's body, or None for
        the scrim. Nearest card first, since the facing one overlaps its
        neighbours."""
        for (row, col, slot, rect, _alpha, _z, d_col, d_row,
             _quad, _point) in reversed(self._cards):
            rx, ry, rw, rh = rect
            if not (rx <= x <= rx + rw and ry <= y <= ry + rh):
                continue
            if (row == self.row and col == self.col and abs(d_col) < 0.5
                    and abs(d_row) < 0.5 and slot.workspace is not None):
                for w_index in reversed(range(len(slot.windows))):
                    tile = map_rect(slot.windows[w_index].rect,
                                    slot.workspace.rect, picture)
                    tx, ty, tw, th = tile
                    if tx <= x <= tx + tw and ty <= y <= ty + th:
                        return (row, col, w_index)
            return (row, col, None)
        return None

    def on_pointer_entered(self, *_args):
        self._have_pointer = True
        return False

    def on_motion(self, _widget, event):
        hit = self.hit_test(event.x, event.y)
        hover = hit if (hit is not None and hit[2] is not None) else None
        over_add = (hit is not None
                    and self.rows[hit[0]][hit[1]].is_add)
        if hover != self._hover or over_add != self._hover_add:
            self._hover, self._hover_add = hover, over_add
            self.redraw()
        return False

    def on_click(self, _widget, event):
        hit = self.hit_test(event.x, event.y)
        if hit is None:
            self.dismiss()
            return True
        row, col, w_index = hit
        if (row, col) != (self.row, self.col):
            self.go_to(row, col)      # off-centre card: bring it round first
        elif w_index is None:
            self.activate()
        else:
            self.win_index = w_index
            self.activate()
        return True

    # -- activation ------------------------------------------------------

    def activate(self):
        slot = self.current_slot()
        if slot is None:
            self.dismiss()
            return
        if slot.is_add:
            self.add_desktop(focus=True)
            return
        win = self.current_window()
        if win is None:
            # Also the path that materialises a reserved workspace: sway
            # creates one when you switch to a number it does not have.
            self.switch_to(slot.num)
        else:
            # con_id focus switches workspace on the way, so this is one
            # call whether or not the window is on the current workspace.
            self.run_sway(["swaymsg", f"[con_id={win.con_id}]", "focus"])
        self.dismiss(keep=slot.desktop)

    def switch_to(self, num: int) -> None:
        """Go to a sway workspace by number, creating it if it is only a
        reserved name so far."""
        self.run_sway(["swaymsg", "workspace", "number", str(num)])

    def run_sway(self, command: list) -> None:
        if self.args.dummy:
            return
        try:
            subprocess.Popen(command, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        except OSError:
            pass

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
