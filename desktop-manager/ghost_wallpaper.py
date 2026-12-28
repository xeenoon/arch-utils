#!/usr/bin/env python3
"""Wallpaper surfaces hosted by popupd: a still image, or the ghost.

With IMAGE_PATH set (the default) each surface is just that image
centred on black. Clear it and the deep-purple pacman-style ghost
below takes over, with the animations described here.

One layer-shell BACKGROUND surface per monitor (hotplug-aware), painted
with cairo. Three animations, all driven by a single ~25fps frame clock
that only damages the rectangles that changed:

  - skirt: traveling sine wave along the bottom edge (phase scrolls
    with time — the "floating" effect)
  - pupils: glide left<->right with smoothstep easing, then hold
  - wander: every WANDER_INTERVAL_MS the whole ghost glides a quarter
    of the screen in a random direction (clamped on-screen)

Battery: damage is skirt-strip + eyes only while parked; the full body
rect only while wandering. battery_saver freezes the clock entirely —
a frozen wallpaper costs zero.

Rust-port notes: per-window state is plain floats + monotonic
deadlines; the three animations are independent little state machines
ticked from one timer; no inheritance beyond the GTK-required window
subclass.
"""

import atexit
import bisect
import json
import math
import os
import random
import shutil
import socket as unix_socket
import struct
import subprocess
import time

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("GtkLayerShell", "0.1")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, GtkLayerShell  # noqa: E402

BG_RGB = (0.118, 0.118, 0.180)        # #1e1e2e catppuccin base
BODY_RGB = (0.427, 0.157, 0.851)      # #6d28d9 deep violet
PUPIL_RGB = (0.118, 0.118, 0.180)     # pupils match the background
EYE_WHITE_RGB = (0.95, 0.95, 0.98)

# Still-image wallpaper: when this file loads, it replaces the ghost —
# the image is centred on black, nothing animates and the frame clock
# never starts. Set IMAGE_PATH to None to bring the ghost back.
IMAGE_PATH = os.path.expanduser("~/.img/wallpapers/finalbg.png")
IMAGE_BOX = (0.60, 0.55)      # largest image size as a fraction of the surface

FRAME_MS = 40                 # ~25fps clock while animated
BODY_SCALE = 0.42             # ghost width as a fraction of min(w, h)

RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
# Blackout is a desired state, not just per-instance memory: persist it so a
# monitor hotplug / popupd restart that rebuilds the surfaces keeps the
# wallpaper blacked out instead of silently reverting (presence = blacked out).
BLACKOUT_FILE = f"{RUNTIME_DIR}/ghost-blackout"
# Last-seen ghost position (fractions of the surface), persisted so the ghost
# reappears where you last saw it (mid-wander, off in some corner) instead of
# resetting to the centre every time a window/workspace hid it.
POSITION_FILE = f"{RUNTIME_DIR}/ghost-position"
# Blank-desktop screen-off: while the focused workspace holds no windows, arm a
# scoped swayidle that powers the display off after this many idle seconds
# (any input powers it back on). Disarmed the moment a window/busy workspace
# appears. The pidfile lets a fresh popupd reap a swayidle its predecessor left.
IDLE_SCREENOFF_S = 10
IDLE_PID_FILE = f"{RUNTIME_DIR}/ghost-idle.pid"

# wander rhythm: arrive -> park (eyes hold) -> at half the park time
# glance toward the next destination -> park out -> drift there.
PARK_MIN_S, PARK_MAX_S = 3.0, 8.0
DIST_MIN, DIST_MAX = 0.25, 1.0    # trip length, fraction of min(w, h)
AIM_GLIDE_S = 0.5                  # eye glance duration
EDGE_MARGIN = 24.0                 # hard floor: never past this
TARGET_PAD = 0.06                  # extra target inset, fraction of span
GAZE_FOLLOW_RATE = 6.0             # pupil tracking of travel tangent, 1/s

# cruise speed along the arc (fraction of min(w,h) per second,
# slightly varied per trip). The trip follows a trapezoid-ish profile:
# ease up to full speed across the first half of the distance, hold it
# until 75%, then ease back down over the last quarter.
SPEED_MIN, SPEED_MAX = 0.10, 0.18
SPEED_FLOOR = 0.12          # start/end fraction of cruise speed


def speed_profile(p: float) -> float:
    """Velocity multiplier at distance fraction p of the trip."""
    if p < 0.5:
        return SPEED_FLOOR + (1.0 - SPEED_FLOOR) * smoothstep(p / 0.5)
    if p < 0.75:
        return 1.0
    return SPEED_FLOOR + (1.0 - SPEED_FLOOR) * smoothstep((1.0 - p) / 0.25)

# trips are not straight lines: the perpendicular offset follows the
# cubic s*(1-s^2) over s in [-1,1] — zero at both ends and the
# midpoint, one gentle S through the direct line. (Higher odd degrees
# looked too weavy.) Peak of the raw cubic, used to normalize:
PATH_M = 1                               # cubic: s*(1-s^2)
PATH_PEAK = {1: 0.3849, 2: 0.2862, 3: 0.2380}
PATH_AMP_MIN, PATH_AMP_MAX = 0.10, 0.30  # bow, fraction of trip length
PATH_SAMPLES = 64                        # polyline resolution

BOB_AMP = 6.0                      # idle float, px
BOB_PERIOD_S = 3.6

SKIRT_WAVES = 3.0                  # sine periods across the body width
SKIRT_SPEED = 2.0 * math.pi / 1.8  # phase radians per second
SKIRT_SAMPLES = 48
# bottom corners: the wave runs untouched to the sides; only the last
# few pixels bend through a small bezel into the side edge
SKIRT_BEZEL = 0.03                 # bezel size, fraction of body width
# wave height breathes: drift toward a new random amplitude every few
# seconds (fractions of body width; the old fixed value was 0.07)
SKIRT_AMP_MIN, SKIRT_AMP_MAX = 0.045, 0.115
SKIRT_RETARGET_MIN_S, SKIRT_RETARGET_MAX_S = 2.5, 6.0
SKIRT_AMP_EASE = 1.2               # approach rate, 1/s


def smoothstep(t: float) -> float:
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    return t * t * (3.0 - 2.0 * t)


_image_cache = False          # False = not looked at yet, None = no image


def image_pixbuf():
    """The still image, loaded once. None means the ghost draws instead."""
    global _image_cache
    if _image_cache is False:
        _image_cache = None
        if IMAGE_PATH:
            try:
                _image_cache = GdkPixbuf.Pixbuf.new_from_file(IMAGE_PATH)
            except GLib.Error:
                _image_cache = None
    return _image_cache


class GhostWallpaper(Gtk.Window):
    def __init__(self, monitor):
        super().__init__(title="ghost-wallpaper")
        self.set_app_paintable(True)
        self.monitor = monitor
        # The ghost only haunts empty desktops: while the visible
        # workspace on this output has windows, draw plain background
        # and pause every animation (zero cost behind windows).
        self.ghost_shown = True
        # battery saver: pure black surface, no ghost, clock stopped. Seeded
        # from the persisted desired state so a surface rebuilt while blacked
        # out (hotplug / popupd restart) comes back black, not reverted.
        self.blackout = _blackout_desired

        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.BACKGROUND)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.NONE)
        if monitor is not None:
            GtkLayerShell.set_monitor(self, monitor)
        for edge in (GtkLayerShell.Edge.TOP, GtkLayerShell.Edge.BOTTOM,
                     GtkLayerShell.Edge.LEFT, GtkLayerShell.Edge.RIGHT):
            GtkLayerShell.set_anchor(self, edge, True)
        GtkLayerShell.set_exclusive_zone(self, -1)

        now = time.monotonic()
        # pupils: 2D offset in [-1,1]^2, glancing toward the next
        # destination halfway through each park
        self.pupil = (0.0, 0.0)
        self.pupil_from = (0.0, 0.0)
        self.pupil_to = (0.0, 0.0)
        self.pupil_glide_start = 0.0
        self.pupil_gliding = False

        # wander: "parked" | "moving"; center in px, initialized on
        # first draw once the surface size is known
        self.have_position = False
        self.cx = 0.0
        self.cy = 0.0
        self.wander_state = "parked"
        self.park_until = now + random.uniform(PARK_MIN_S, PARK_MAX_S)
        self.aim_time = (now + self.park_until) / 2.0
        self.aimed = False
        self.next_target = (0.0, 0.0)
        self.move_speed = 1.0        # cruise px/s along the arc
        self.travelled = 0.0         # arc distance covered this trip
        self.path_points = []        # sampled curve
        self.path_cum = []           # cumulative arc length per sample
        self.path_len = 0.0

        self.bob = 0.0
        self.bob_phase = random.uniform(0.0, 2.0 * math.pi)
        self.skirt_phase = 0.0
        self.skirt_amp = 0.07
        self.skirt_amp_target = random.uniform(SKIRT_AMP_MIN, SKIRT_AMP_MAX)
        self.skirt_retarget_at = now + random.uniform(
            SKIRT_RETARGET_MIN_S, SKIRT_RETARGET_MAX_S)
        self.last_damage = (0, 0, 0, 0)
        self.frame_elapsed = 0.0
        self.last_tick = now
        self.animated = True
        self.timer_id = 0
        self.update_clock()

        self.connect("draw", self.on_draw)
        self.connect("realize", self.on_realize)
        self.connect("destroy", self.on_window_destroy)

    def on_realize(self, _widget) -> None:
        window = self.get_window()
        if window is not None:
            window.input_shape_combine_region(cairo.Region(), 0, 0)

    def on_window_destroy(self, _widget) -> None:
        # rebuild/hotplug/popupd exit: keep the last position so the ghost
        # doesn't snap back to centre when it's rebuilt.
        if self.ghost_shown:
            self.persist_position()
        if self.timer_id != 0:
            GLib.source_remove(self.timer_id)
            self.timer_id = 0

    # -- geometry ----------------------------------------------------------

    def body_size(self) -> float:
        alloc = self.get_allocation()
        return min(alloc.width, alloc.height) * BODY_SCALE

    def init_position(self) -> None:
        alloc = self.get_allocation()
        if _saved_position is not None:
            fx, fy = _saved_position
            self.cx, self.cy = self.clamp_center(fx * alloc.width,
                                                 fy * alloc.height)
            # reappear mid-wander, not parked dead-centre: aim and set off
            # again within a beat of showing up
            now = time.monotonic()
            self.aim_time = now + 0.2
            self.park_until = now + 0.8
            self.aimed = False
        else:
            self.cx = alloc.width / 2.0
            self.cy = alloc.height / 2.0
        self.have_position = True

    def persist_position(self) -> None:
        """Remember where the ghost is so it returns here next time."""
        if not self.have_position:
            return
        alloc = self.get_allocation()
        if alloc.width > 1 and alloc.height > 1:
            _save_position(self.cx / alloc.width, self.cy / alloc.height)

    def clamp_center(self, x: float, y: float, extra: float = 0.0) -> tuple:
        alloc = self.get_allocation()
        gw = self.body_size()
        gh = gw * 1.12
        half_w = gw / 2.0 + EDGE_MARGIN + extra
        half_h = gh / 2.0 + EDGE_MARGIN + extra
        x = max(half_w, min(alloc.width - half_w, x))
        y = max(half_h, min(alloc.height - half_h, y))
        return x, y

    def fits_on_screen(self, points: list) -> bool:
        for x, y in points:
            if (x, y) != self.clamp_center(x, y):
                return False
        return True

    def body_rect(self) -> tuple:
        """Damage rect covering the whole ghost, wave + bob included."""
        gw = self.body_size()
        gh = gw * 1.12
        pad = gw * 0.12 + BOB_AMP
        return (int(self.cx - gw / 2.0 - pad),
                int(self.cy + self.bob - gh / 2.0 - pad),
                int(math.ceil(gw + pad * 2.0)),
                int(math.ceil(gh + pad * 2.0)))

    # -- frame clock ---------------------------------------------------------

    def on_frame(self) -> bool:
        now = time.monotonic()
        elapsed = now - self.last_tick
        self.last_tick = now
        if not self.have_position:
            if self.get_allocation().width > 1:
                self.init_position()
            return GLib.SOURCE_CONTINUE

        self.frame_elapsed = elapsed
        self.skirt_phase += SKIRT_SPEED * elapsed
        if now >= self.skirt_retarget_at:
            self.skirt_amp_target = random.uniform(SKIRT_AMP_MIN,
                                                   SKIRT_AMP_MAX)
            self.skirt_retarget_at = now + random.uniform(
                SKIRT_RETARGET_MIN_S, SKIRT_RETARGET_MAX_S)
        self.skirt_amp += (self.skirt_amp_target - self.skirt_amp) * \
            min(1.0, SKIRT_AMP_EASE * elapsed)
        self.bob = BOB_AMP * math.sin(
            2.0 * math.pi * now / BOB_PERIOD_S + self.bob_phase)
        self.tick_pupils(now)
        self.tick_wander(now)

        # bob + skirt move every frame, so damage the whole body
        # (old position and new)
        rect = self.body_rect()
        self.queue_draw_area(*self.last_damage)
        self.queue_draw_area(*rect)
        self.last_damage = rect
        return GLib.SOURCE_CONTINUE

    def glance_direction(self, dx: float, dy: float) -> None:
        """Start a pupil glide toward a direction vector."""
        length = math.hypot(dx, dy)
        if length < 0.001:
            aim = (0.0, 0.0)
        else:
            aim = (dx / length, dy / length)
        self.pupil_from = self.pupil
        self.pupil_to = aim
        self.pupil_glide_start = time.monotonic()
        self.pupil_gliding = True

    def tick_pupils(self, now: float) -> None:
        if not self.pupil_gliding:
            return
        t = (now - self.pupil_glide_start) / AIM_GLIDE_S
        eased = smoothstep(t)
        self.pupil = (
            self.pupil_from[0] + (self.pupil_to[0] - self.pupil_from[0]) * eased,
            self.pupil_from[1] + (self.pupil_to[1] - self.pupil_from[1]) * eased,
        )
        if t >= 1.0:
            self.pupil = self.pupil_to
            self.pupil_gliding = False

    def pick_target(self) -> tuple:
        """Random destination at least DIST_MIN of the screen away,
        kept on screen. Rerolls when clamping shortens the trip and
        falls back to the longest candidate (corners can't always
        satisfy the minimum)."""
        alloc = self.get_allocation()
        span = min(alloc.width, alloc.height)
        best = (self.cx, self.cy)
        best_dist = 0.0
        pad = span * TARGET_PAD
        for _ in range(8):
            distance = span * random.uniform(DIST_MIN, DIST_MAX)
            angle = random.uniform(0.0, 2.0 * math.pi)
            target = self.clamp_center(self.cx + distance * math.cos(angle),
                                       self.cy + distance * math.sin(angle),
                                       extra=pad)
            trip = math.hypot(target[0] - self.cx, target[1] - self.cy)
            if trip >= span * DIST_MIN:
                return target
            if trip > best_dist:
                best = target
                best_dist = trip
        return best

    def tick_wander(self, now: float) -> None:
        if self.wander_state == "parked":
            if not self.aimed and now >= self.aim_time:
                # halfway through the park: choose the next stop, lay
                # out the curve, and glance along its DEPARTURE tangent
                # (not at the destination — the first thing the ghost
                # does is bank into the bow)
                self.next_target = self.pick_target()
                self.build_path((self.cx, self.cy), self.next_target)
                ax, ay = self.path_points[0]
                bx, by = self.path_points[1]
                self.glance_direction(bx - ax, by - ay)
                self.aimed = True
            if self.aimed and not self.pupil_gliding and \
                    now >= self.park_until:
                alloc = self.get_allocation()
                span = min(alloc.width, alloc.height)
                self.move_speed = span * random.uniform(SPEED_MIN, SPEED_MAX)
                self.travelled = 0.0
                self.wander_state = "moving"
            return
        # trapezoid speed along the arc: integrate velocity so the trip
        # eases in, cruises, and eases out by distance fraction
        progress = self.travelled / self.path_len if self.path_len > 0 else 1.0
        self.travelled += self.move_speed * speed_profile(progress) * \
            self.frame_elapsed
        travelled = self.travelled
        if travelled >= self.path_len:
            # arrived: eyes deliberately keep looking the way we came
            # until the next halfway glance
            self.cx, self.cy = self.next_target
            self.wander_state = "parked"
            park = random.uniform(PARK_MIN_S, PARK_MAX_S)
            self.park_until = now + park
            self.aim_time = now + park / 2.0
            self.aimed = False
            return
        index = bisect.bisect_right(self.path_cum, travelled)
        index = min(index, len(self.path_points) - 1)
        seg_start = self.path_cum[index - 1]
        seg_len = self.path_cum[index] - seg_start
        frac = (travelled - seg_start) / seg_len if seg_len > 0 else 0.0
        ax, ay = self.path_points[index - 1]
        bx, by = self.path_points[index]
        self.cx, self.cy = self.clamp_center(ax + (bx - ax) * frac,
                                             ay + (by - ay) * frac)

        # eyes track the direction of travel — the curve's tangent —
        # with a short smoothing lag so entering the bow looks natural
        if seg_len > 0:
            tangent = ((bx - ax) / seg_len, (by - ay) / seg_len)
            rate = min(1.0, GAZE_FOLLOW_RATE * self.frame_elapsed)
            self.pupil_gliding = False
            self.pupil = (
                self.pupil[0] + (tangent[0] - self.pupil[0]) * rate,
                self.pupil[1] + (tangent[1] - self.pupil[1]) * rate,
            )

    def build_path(self, start: tuple, end: tuple) -> None:
        """Sample the odd-polynomial S-curve into a polyline with
        cumulative arc lengths, for constant-speed traversal."""
        dx = end[0] - start[0]
        dy = end[1] - start[1]
        length = math.hypot(dx, dy)
        if length < 1.0:
            perp = (0.0, 0.0)
        else:
            perp = (-dy / length, dx / length)
        m = PATH_M
        amp = length * random.uniform(PATH_AMP_MIN, PATH_AMP_MAX) * \
            random.choice((-1.0, 1.0))

        def sample(bow_amp: float) -> list:
            pts = []
            for i in range(PATH_SAMPLES + 1):
                u = i / PATH_SAMPLES
                s = 2.0 * u - 1.0
                bow = bow_amp * (s * (1.0 - s * s) ** m) / PATH_PEAK[m]
                pts.append((start[0] + dx * u + perp[0] * bow,
                            start[1] + dy * u + perp[1] * bow))
            return pts

        # a bow that swings off screen would get clamped into an ugly
        # slide along the edge: try the mirrored side, then flatten the
        # curve until it fits (straight line always fits — targets are
        # clamped tighter than paths)
        points = sample(amp)
        for candidate in (-amp, amp * 0.5, -amp * 0.5, amp * 0.25, 0.0):
            if self.fits_on_screen(points):
                break
            points = sample(candidate)

        cum = [0.0]
        for i in range(1, len(points)):
            cum.append(cum[-1] + math.hypot(points[i][0] - points[i - 1][0],
                                            points[i][1] - points[i - 1][1]))
        self.path_points = points
        self.path_cum = cum
        self.path_len = cum[-1]

    def set_animated(self, animated: bool) -> None:
        if animated == self.animated:
            return
        self.animated = animated
        self.update_clock()
        if not animated:
            self.pupil = (0.0, 0.0)
            self.pupil_gliding = False
            self.wander_state = "parked"
            self.aimed = False
            self.bob = 0.0
            self.queue_draw()

    def set_ghost_shown(self, shown: bool) -> None:
        if shown == self.ghost_shown:
            return
        # about to be hidden (a window opened / we left the workspace):
        # snapshot where the ghost was so it resumes there next time
        if not shown:
            self.persist_position()
        self.ghost_shown = shown
        self.update_clock()
        self.queue_draw()

    def set_blackout(self, blackout: bool) -> None:
        if blackout == self.blackout:
            return
        self.blackout = blackout
        self.update_clock()
        self.queue_draw()

    def update_clock(self) -> None:
        """The frame clock runs only while animated AND on-screen."""
        run = (image_pixbuf() is None and self.animated
               and self.ghost_shown and not self.blackout)
        if run and self.timer_id == 0:
            now = time.monotonic()
            self.last_tick = now
            park = random.uniform(PARK_MIN_S, PARK_MAX_S)
            self.park_until = now + park
            self.aim_time = now + park / 2.0
            self.aimed = False
            self.timer_id = GLib.timeout_add(FRAME_MS, self.on_frame)
        elif not run and self.timer_id != 0:
            GLib.source_remove(self.timer_id)
            self.timer_id = 0

    # -- drawing -----------------------------------------------------------

    def draw_image(self, cr, image) -> None:
        """Black field, image centred and scaled to fit IMAGE_BOX."""
        alloc = self.get_allocation()
        cr.set_source_rgb(0.0, 0.0, 0.0)
        cr.paint()
        scale = min(alloc.width * IMAGE_BOX[0] / image.get_width(),
                    alloc.height * IMAGE_BOX[1] / image.get_height())
        width = image.get_width() * scale
        height = image.get_height() * scale
        cr.save()
        cr.translate((alloc.width - width) / 2.0,
                     (alloc.height - height) / 2.0)
        cr.scale(scale, scale)
        Gdk.cairo_set_source_pixbuf(cr, image, 0, 0)
        cr.paint()
        cr.restore()

    def on_draw(self, _widget, cr) -> bool:
        if self.blackout:
            cr.set_source_rgb(0.0, 0.0, 0.0)
            cr.paint()
            return True
        image = image_pixbuf()
        if image is not None:
            self.draw_image(cr, image)
            return True
        cr.set_source_rgb(*BG_RGB)
        cr.paint()
        if not self.ghost_shown:
            return True
        if not self.have_position:
            self.init_position()

        gw = self.body_size()
        gh = gw * 1.12
        gx = self.cx - gw / 2.0
        gy = self.cy + self.bob - gh / 2.0
        r = gw / 2.0
        dome_cy = gy + r
        skirt_top = gy + gh - gw * 0.10
        depth = gw * self.skirt_amp
        wavelength = gw / SKIRT_WAVES

        # body: dome, straight sides, traveling-sine bottom edge sampled
        # right to left (phase scrolls each frame = floating). The wave
        # runs at full strength edge to edge; a small bezel bezier
        # replaces only the last few pixels at each side join.
        def wave_y(x: float) -> float:
            wave = math.sin(2.0 * math.pi * (x - gx) / wavelength
                            - self.skirt_phase)
            return skirt_top + depth * (1.0 + wave) / 2.0

        bezel = gw * SKIRT_BEZEL
        right_y = wave_y(gx + gw)
        left_y = wave_y(gx)

        cr.set_source_rgb(*BODY_RGB)
        cr.new_path()
        cr.arc(self.cx, dome_cy, r, math.pi, 2.0 * math.pi)
        cr.line_to(gx + gw, right_y - bezel)
        cr.curve_to(gx + gw, right_y, gx + gw, right_y,
                    gx + gw - bezel, wave_y(gx + gw - bezel))
        span = gw - 2.0 * bezel
        for i in range(SKIRT_SAMPLES + 1):
            x = (gx + gw - bezel) - span * i / SKIRT_SAMPLES
            cr.line_to(x, wave_y(x))
        cr.curve_to(gx, left_y, gx, left_y, gx, left_y - bezel)
        cr.close_path()
        cr.fill()

        # eyes: pupils aim along self.pupil, a unit-ish 2D vector
        # pointing where the ghost is about to drift. Shaded for depth:
        # a soft socket shadow behind each eye, a radial gradient that
        # rounds the eyeball, and a glint on the pupil.
        eye_dx = gw * 0.18
        eye_cy = gy + gw * 0.42
        eye_rx = gw * 0.11
        eye_ry = gw * 0.14
        pupil_r = gw * 0.055
        range_x = eye_rx - pupil_r - gw * 0.01
        range_y = eye_ry - pupil_r - gw * 0.015
        for side in (-1.0, 1.0):
            ex = self.cx + side * eye_dx

            # eyeball: flat white with just a whisper of edge shading
            cr.save()
            cr.translate(ex, eye_cy)
            cr.scale(eye_rx, eye_ry)
            cr.arc(0.0, 0.0, 1.0, 0.0, 2.0 * math.pi)
            cr.restore()
            gradient = cairo.RadialGradient(
                ex - eye_rx * 0.25, eye_cy - eye_ry * 0.30, eye_rx * 0.3,
                ex, eye_cy, eye_ry * 1.1)
            gradient.add_color_stop_rgb(0.0, 0.97, 0.97, 0.99)
            gradient.add_color_stop_rgb(1.0, 0.86, 0.87, 0.93)
            cr.set_source(gradient)
            cr.fill()

            # flat pupil
            px = ex + self.pupil[0] * range_x
            py = eye_cy + eye_ry * 0.08 + self.pupil[1] * range_y
            cr.set_source_rgb(*PUPIL_RGB)
            cr.arc(px, py, pupil_r, 0.0, 2.0 * math.pi)
            cr.fill()
        return True


# ---------------------------------------------------------------------------
# sway IPC: show the ghost only on empty visible workspaces
# ---------------------------------------------------------------------------

IPC_MAGIC = b"i3-ipc"
IPC_HEADER = struct.Struct("<6sII")
MSG_SUBSCRIBE = 2
MSG_GET_WORKSPACES = 1
MSG_GET_OUTPUTS = 3
MSG_GET_TREE = 4


def _ipc_connect():
    path = os.environ.get("SWAYSOCK", "")
    if not path:
        return None
    sock = unix_socket.socket(unix_socket.AF_UNIX, unix_socket.SOCK_STREAM)
    try:
        sock.settimeout(0.5)
        sock.connect(path)
    except OSError:
        sock.close()
        return None
    return sock


def _ipc_send(sock, msg_type: int, payload: str) -> None:
    body = payload.encode("utf-8")
    sock.sendall(IPC_HEADER.pack(IPC_MAGIC, len(body), msg_type) + body)


def _ipc_recv(sock) -> dict:
    header = b""
    while len(header) < IPC_HEADER.size:
        chunk = sock.recv(IPC_HEADER.size - len(header))
        if not chunk:
            raise ConnectionError("sway IPC closed")
        header += chunk
    _magic, length, _msg_type = IPC_HEADER.unpack(header)
    body = b""
    while len(body) < length:
        chunk = sock.recv(length - len(body))
        if not chunk:
            raise ConnectionError("sway IPC closed")
        body += chunk
    return json.loads(body) if body else {}


def _workspace_windows(tree: dict) -> dict:
    """workspace name -> True if it holds any window."""
    result = {}

    def count_windows(node) -> int:
        total = 0
        for child in node.get("nodes", []) + node.get("floating_nodes", []):
            if child.get("type") in ("con", "floating_con") and \
                    (child.get("app_id") or child.get("window_properties")
                     or child.get("pid")):
                total += 1
            total += count_windows(child)
        return total

    def walk(node):
        if node.get("type") == "workspace" and node.get("name"):
            result[node["name"]] = count_windows(node) > 0
            return
        for child in node.get("nodes", []) + node.get("floating_nodes", []):
            walk(child)

    walk(tree)
    return result


def _recompute_visibility() -> bool:
    """Query sway and show each monitor's ghost iff its visible
    workspace is empty. Runs debounced after window/workspace events."""
    global _recompute_id
    _recompute_id = 0
    sock = _ipc_connect()
    if sock is None:
        return GLib.SOURCE_REMOVE
    try:
        _ipc_send(sock, MSG_GET_WORKSPACES, "")
        workspaces = _ipc_recv(sock)
        _ipc_send(sock, MSG_GET_TREE, "")
        tree = _ipc_recv(sock)
        _ipc_send(sock, MSG_GET_OUTPUTS, "")
        outputs = _ipc_recv(sock)
    except (OSError, ValueError):
        # Keep the current visibility if any part of the snapshot is missing.
        return GLib.SOURCE_REMOVE
    finally:
        sock.close()

    has_windows = _workspace_windows(tree)
    # output name -> visible workspace has windows
    output_busy = {}
    for workspace in workspaces:
        if workspace.get("visible"):
            output_busy[workspace.get("output", "")] = \
                has_windows.get(workspace.get("name", ""), False)

    # sway output rects and Gdk monitor geometries share compositor
    # logical coordinates; match instances to outputs by position
    rect_to_name = {}
    for output in outputs:
        rect = output.get("rect") or {}
        rect_to_name[(rect.get("x"), rect.get("y"))] = output.get("name", "")

    for win in _instances:
        geometry = win.monitor.get_geometry()
        name = rect_to_name.get((geometry.x, geometry.y), "")
        busy = output_busy.get(name, False)
        win.set_ghost_shown(not busy)

    # Blank-desktop screen-off: arm while the FOCUSED workspace is empty AND
    # the wallpaper isn't animating (blacked out, or animation frozen) — if the
    # ghost is wandering we keep the screen on so you can watch it. Disarms the
    # moment a window appears or animation resumes.
    focused_blank = False
    for workspace in workspaces:
        if workspace.get("focused"):
            focused_blank = not has_windows.get(workspace.get("name", ""), False)
            break
    anims_off = _blackout_desired or not _animated_desired
    _set_idle_screenoff(focused_blank and anims_off)
    return GLib.SOURCE_REMOVE


_recompute_id = 0


def schedule_recompute() -> None:
    global _recompute_id
    if _recompute_id == 0:
        _recompute_id = GLib.timeout_add(150, _recompute_visibility)


def _on_sway_event(fd: int, _condition) -> bool:
    # Event contents don't matter — any window/workspace event means
    # visibility may have changed. Drain the socket, recompute once.
    try:
        chunk = os.read(fd, 65536)
    except BlockingIOError:
        return True
    except OSError:
        return False
    if not chunk:
        return False
    schedule_recompute()
    return True


def _start_event_listener() -> None:
    sock = _ipc_connect()
    if sock is None:
        return
    try:
        _ipc_send(sock, MSG_SUBSCRIBE, '["window", "workspace"]')
        _ipc_recv(sock)  # subscribe ack
    except (OSError, ConnectionError, ValueError):
        sock.close()
        return
    sock.setblocking(False)
    global _event_sock
    _event_sock = sock  # keep a reference so the socket stays open
    GLib.io_add_watch(sock.fileno(), GLib.PRIORITY_DEFAULT, GLib.IO_IN,
                      _on_sway_event)


# ---------------------------------------------------------------------------
# per-monitor management (hotplug-aware)
# ---------------------------------------------------------------------------

_instances = []
_display_hooked = False
_event_sock = None
_blackout_desired = False
_animated_desired = True
_saved_position = None   # (fx, fy) last-seen ghost centre, fractions of surface
_idle_proc = None


def _rebuild(*_args) -> None:
    global _instances
    for win in _instances:
        win.destroy()
    _instances = []
    display = Gdk.Display.get_default()
    if display is None:
        return
    for i in range(display.get_n_monitors()):
        win = GhostWallpaper(display.get_monitor(i))
        win.show_all()
        _instances.append(win)
    schedule_recompute()


def _load_position():
    try:
        with open(POSITION_FILE, encoding="ascii") as fh:
            fx, fy = fh.read().split()
        return (float(fx), float(fy))
    except (OSError, ValueError):
        return None


def _save_position(fx: float, fy: float) -> None:
    global _saved_position
    fx = min(1.0, max(0.0, fx))
    fy = min(1.0, max(0.0, fy))
    _saved_position = (fx, fy)
    try:
        with open(POSITION_FILE, "w", encoding="ascii") as fh:
            fh.write(f"{fx:.4f} {fy:.4f}")
    except OSError:
        pass


def create(*, watch_events: bool = True) -> None:
    global _display_hooked, _blackout_desired, _saved_position
    _blackout_desired = os.path.exists(BLACKOUT_FILE)
    _saved_position = _load_position()
    _kill_stale_idle()  # reap a swayidle a previous popupd may have orphaned
    _rebuild()
    if not _display_hooked:
        display = Gdk.Display.get_default()
        if display is not None:
            display.connect("monitor-added", _rebuild)
            display.connect("monitor-removed", _rebuild)
            _display_hooked = True
        # popupd already subscribes for workspace previews. Only standalone
        # runs and sessions without the watcher need a second subscription.
        if watch_events:
            _start_event_listener()


def set_animated(animated: bool) -> None:
    global _animated_desired
    _animated_desired = animated
    for win in _instances:
        win.set_animated(animated)


def set_blackout(blackout: bool) -> None:
    global _blackout_desired
    _blackout_desired = blackout
    try:
        if blackout:
            open(BLACKOUT_FILE, "w").close()
        elif os.path.exists(BLACKOUT_FILE):
            os.remove(BLACKOUT_FILE)
    except OSError:
        pass
    for win in _instances:
        win.set_blackout(blackout)


# ---------------------------------------------------------------------------
# blank-desktop screen-off: a swayidle scoped to "focused workspace is empty"
# ---------------------------------------------------------------------------

def _kill_stale_idle() -> None:
    try:
        with open(IDLE_PID_FILE, encoding="ascii") as fh:
            pid = int(fh.read().strip())
        os.kill(pid, 15)
    except (OSError, ValueError):
        pass
    try:
        os.remove(IDLE_PID_FILE)
    except OSError:
        pass


def _set_idle_screenoff(active: bool) -> None:
    """Arm/disarm the blank-desktop swayidle. Idempotent per state."""
    global _idle_proc
    running = _idle_proc is not None and _idle_proc.poll() is None
    if active:
        if running or not shutil.which("swayidle"):
            return
        _idle_proc = subprocess.Popen(
            ["swayidle", "timeout", str(IDLE_SCREENOFF_S),
             "swaymsg 'output * power off'",
             "resume", "swaymsg 'output * power on'"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            with open(IDLE_PID_FILE, "w", encoding="ascii") as fh:
                fh.write(str(_idle_proc.pid))
        except OSError:
            pass
    elif running:
        _idle_proc.terminate()
        _idle_proc = None
        try:
            os.remove(IDLE_PID_FILE)
        except OSError:
            pass
        # swayidle only powers the panel back on via its resume hook; if we
        # tear it down while the screen is off, restore it ourselves.
        subprocess.Popen(["swaymsg", "output * power on"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        _idle_proc = None


atexit.register(lambda: _set_idle_screenoff(False))


if __name__ == "__main__":
    # standalone preview: python3 ghost_wallpaper.py
    create()
    Gtk.main()
