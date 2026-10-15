#!/usr/bin/env python3
"""Unit coverage for the $mod+Tab carousel's geometry and icon fallback.

Only the free functions are exercised — they carry every layout decision,
so the wheel, the zoom-out and the fallback naming are all testable
without a compositor or a mapped window.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

import overview_popup
import workspace_shots
from overview_popup import (
    accumulate_axis,
    half_angles,
    axis_copies,
    axis_distance,
    axis_step,
    axis_target,
    travel_target,
    depth_alpha,
    ease_out_cubic,
    icon_candidates,
    map_rect,
    opening_alpha,
    opening_slot,
    scroll_units,
    shortest_step,
    blend_to_sphere,
    card_quad,
    quad_is_rectangular,
    sphere_radius,
    sphere_slot,
    sphere_steps,
    wheel_distance,
)

OUT_W, OUT_H = 1280, 800


class OpenAnimationTests(unittest.TestCase):
    def test_the_first_frame_exactly_fills_the_output(self) -> None:
        """The whole illusion: frame one must be the live desktop, so the
        facing card starts at the output rect to the pixel."""
        self.assertEqual(opening_slot(0.0, 0.0, OUT_W, OUT_H, 0.0)[:4],
                         (0.0, 0.0, float(OUT_W), float(OUT_H)))

    def test_the_facing_card_is_opaque_from_the_first_frame(self) -> None:
        self.assertEqual(opening_alpha(0.0, 0.0, 0.0), 1.0)

    def test_everything_else_is_invisible_at_the_first_frame(self) -> None:
        self.assertEqual(opening_alpha(1.0, 0.0, 0.0), 0.0)
        self.assertEqual(opening_alpha(0.0, 1.0, 0.0), 0.0)

    def test_the_animation_ends_on_the_sphere(self) -> None:
        for col, row in ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (-1.0, 1.0)):
            with self.subTest(col=col, row=row):
                for ended, settled in zip(
                        opening_slot(col, row, OUT_W, OUT_H, 1.0),
                        sphere_slot(col, row, OUT_W, OUT_H)):
                    self.assertAlmostEqual(ended, settled, places=6)

    def test_the_facing_card_only_ever_shrinks(self) -> None:
        widths = [opening_slot(0.0, 0.0, OUT_W, OUT_H, t / 10)[2]
                  for t in range(11)]

        self.assertEqual(widths, sorted(widths, reverse=True))

    def test_with_no_desktop_to_zoom_out_of_the_facing_card_fades_in(self) -> None:
        """Opening from a workspace the overview does not list (ytmcli
        sits on workspace 0) must not show some other workspace at full
        screen pretending to be what you were just looking at."""
        rect = opening_slot(0.0, 0.0, OUT_W, OUT_H, 0.0, False)

        self.assertNotEqual(rect[:4], (0.0, 0.0, float(OUT_W), float(OUT_H)))
        self.assertEqual(opening_alpha(0.0, 0.0, 0.0, False), 0.0)

    def test_that_entry_still_lands_on_the_sphere(self) -> None:
        self.assertEqual(opening_slot(0.0, 0.0, OUT_W, OUT_H, 1.0, False),
                         sphere_slot(0.0, 0.0, OUT_W, OUT_H))

    def test_easing_is_clamped_outside_the_unit_interval(self) -> None:
        self.assertEqual(ease_out_cubic(-1.0), 0.0)
        self.assertEqual(ease_out_cubic(2.0), 1.0)


class OrientationTests(unittest.TestCase):
    def test_the_next_desktop_is_drawn_below_the_current_one(self) -> None:
        """Screen y grows downward and so does the desktop order. The
        usual "latitude is up" reflex put desktop 2 above desktop 1, which
        made both the arrow keys and the scroll read as inverted."""
        here = sphere_slot(0, 0, OUT_W, OUT_H)
        below = sphere_slot(0, 1, OUT_W, OUT_H)
        above = sphere_slot(0, -1, OUT_W, OUT_H)

        self.assertGreater(below[1], here[1])
        self.assertLess(above[1], here[1])

    def test_the_next_workspace_is_drawn_to_the_right(self) -> None:
        self.assertGreater(sphere_slot(1, 0, OUT_W, OUT_H)[0],
                           sphere_slot(0, 0, OUT_W, OUT_H)[0])


class SphereTests(unittest.TestCase):
    @staticmethod
    def centre_x(col, row):
        """The face's own centre, projected. Not the bounding box centre —
        once a card is tapered the box no longer sits on the card."""
        _corners, _z, point = card_quad(col, row, OUT_W, OUT_H)
        return point(0.5, 0.5)[0] - OUT_W / 2

    def test_it_is_a_sphere_not_a_cylinder(self) -> None:
        """The giveaway: on a cylinder a column keeps the same horizontal
        offset however far up you go. On a sphere it converges toward the
        axis, because the position carries a cos(latitude) factor."""
        for col in (1, 2):
            with self.subTest(col=col):
                self.assertLess(abs(self.centre_x(col, 1)),
                                abs(self.centre_x(col, 0)))

    def test_cards_narrow_as_they_turn_away_horizontally(self) -> None:
        """Only while they are in front: past the limb a card is facing
        away, its projection is meaningless, and it is culled by depth."""
        widths = [w for _x, _y, w, _h, z
                  in (sphere_slot(c, 0, OUT_W, OUT_H) for c in range(5))
                  if z > overview_popup.CULL_Z]

        self.assertGreater(len(widths), 2)
        self.assertEqual(widths, sorted(widths, reverse=True))

    def test_cards_flatten_as_they_tip_over_the_pole(self) -> None:
        heights = [h for _x, _y, _w, h, z
                   in (sphere_slot(0, r, OUT_W, OUT_H) for r in range(4))
                   if z > overview_popup.CULL_Z]

        self.assertGreater(len(heights), 1)
        self.assertEqual(heights, sorted(heights, reverse=True))

    def test_a_solo_desktop_gets_a_bigger_facing_card(self) -> None:
        """With one desktop the meridian is unused, so there is no reason
        to hold room for rows above and below."""
        solo = sphere_slot(0, 0, OUT_W, OUT_H, overview_popup.CARD_W_FRAC_SOLO)
        multi = sphere_slot(0, 0, OUT_W, OUT_H, overview_popup.CARD_W_FRAC)

        self.assertGreater(solo[2], multi[2])

    def test_a_row_away_is_dimmed_beyond_depth_alone(self) -> None:
        """So the desktop you are on reads as the live one rather than
        competing with a fuller neighbour."""
        same_row = opening_alpha(1.0, 0.0, 1.0)
        next_row = opening_alpha(1.0, 1.0, 1.0)

        self.assertLess(next_row, same_row)

    def test_the_facing_card_is_the_nearest_and_fully_lit(self) -> None:
        self.assertAlmostEqual(sphere_slot(0, 0, OUT_W, OUT_H)[4], 1.0)
        self.assertAlmostEqual(depth_alpha(1.0), 1.0)

    def test_depth_falls_away_in_both_directions(self) -> None:
        for col, row in ((1, 0), (0, 1), (1, 1)):
            with self.subTest(col=col, row=row):
                self.assertLess(sphere_slot(col, row, OUT_W, OUT_H)[4], 1.0)

    def test_the_projection_is_symmetric(self) -> None:
        left, right = sphere_slot(-1, 0, OUT_W, OUT_H), sphere_slot(1, 0, OUT_W, OUT_H)
        up, down = sphere_slot(0, -1, OUT_W, OUT_H), sphere_slot(0, 1, OUT_W, OUT_H)

        self.assertAlmostEqual(left[2], right[2])
        self.assertAlmostEqual(up[3], down[3])
        self.assertAlmostEqual(self.centre_x(-1, 0), -self.centre_x(1, 0))

    def test_the_far_side_of_the_sphere_is_behind_the_horizon(self) -> None:
        self.assertLess(sphere_slot(6, 0, OUT_W, OUT_H)[4], overview_popup.CULL_Z)

    def test_the_cards_you_navigate_by_stay_on_screen(self) -> None:
        """The facing card and its immediate neighbours. Rows further out
        legitimately fall off the viewport — the sphere is larger than the
        screen, which is what makes it read as a sphere — and the GPU
        clips them."""
        for col in (-1, 0, 1):
            for row in (-1, 0, 1):
                x, y, w, h, z = sphere_slot(col, row, OUT_W, OUT_H)
                if z <= overview_popup.CULL_Z:
                    continue
                with self.subTest(col=col, row=row):
                    self.assertLess(x, OUT_W)
                    self.assertGreater(x + w, 0)
                    self.assertLess(y, OUT_H)
                    self.assertGreater(y + h, 0)


class WrapTests(unittest.TestCase):
    def test_both_axes_wrap_the_short_way_round(self) -> None:
        self.assertEqual(wheel_distance(0, 4.0, 5), 1.0)
        self.assertEqual(wheel_distance(4, 0.0, 5), -1.0)

    def test_vertical_wrap_reaches_the_bottom_desktop_upwards(self) -> None:
        """Three desktops: from the top one, up is the bottom one."""
        self.assertEqual(wheel_distance(2, 0.0, 3), -1.0)

    def test_an_axis_of_two_does_not_wrap(self) -> None:
        """With two, "up" and "down" reach the same place and the short
        way round is a tie the maths has to break arbitrarily — which put
        desktop 1 *below* desktop 2 and animated upwards as you pressed
        down. Below three, the axis is a line with ends."""
        self.assertFalse(overview_popup.wraps(2))
        self.assertEqual(axis_distance(0, 1.0, 2), -1.0)
        self.assertEqual(axis_distance(1, 0.0, 2), 1.0)

    def test_a_short_axis_stops_at_its_ends(self) -> None:
        self.assertEqual(axis_step(0, -1, 2), 0)
        self.assertEqual(axis_step(1, 1, 2), 1)

    def test_a_long_axis_wraps_at_its_ends(self) -> None:
        self.assertEqual(axis_step(0, -1, 3), 2)
        self.assertEqual(axis_step(2, 1, 3), 0)

    def test_a_short_axis_animates_straight_to_the_target(self) -> None:
        self.assertEqual(axis_target(1.0, 0, 2), 0.0)

    def test_a_long_axis_may_animate_past_the_end_to_wrap(self) -> None:
        self.assertEqual(axis_target(2.0, 0, 3), 3.0)

    def test_stepping_past_the_end_keeps_going_forwards(self) -> None:
        self.assertEqual(shortest_step(4.0, 0, 5), 5.0)
        self.assertEqual(shortest_step(0.0, 4, 5), -1.0)

    def test_stepping_to_where_you_already_are_does_not_move(self) -> None:
        self.assertEqual(shortest_step(2.0, 2, 5), 2.0)

    def test_a_single_item_axis_is_stationary(self) -> None:
        self.assertEqual(wheel_distance(0, 0.0, 1), 0.0)

    def test_an_empty_axis_does_not_divide_by_zero(self) -> None:
        self.assertEqual(wheel_distance(0, 0.0, 0), 0.0)
        self.assertEqual(shortest_step(0.0, 0, 0), 0.0)


class NavigationStateTests(unittest.TestCase):
    """The wheel offset and the selected column are two views of one
    position. They must never disagree — a fractional discrepancy between
    them survives every later step, leaving the highlighted card sitting
    permanently off centre.
    """

    class Nav:
        """The real navigation methods on a plain object.

        They touch nothing but ordinary attributes, so lifting them off
        the widget lets the state machine be driven without a window, a
        GL context or a compositor — and it is the state machine, not the
        drawing, that these tests are about."""
        step_workspace = overview_popup.OverviewPopup.step_workspace
        step_desktop = overview_popup.OverviewPopup.step_desktop
        row_center = overview_popup.OverviewPopup.row_center

    @classmethod
    def nav(cls, shape, row=0, col=0):
        it = cls.Nav()
        it.rows = [[None] * width for width in shape]
        it.row, it.col, it.win_index = row, col, None
        it.row_cols = {row: col}
        it.row_offsets = {row: float(col)}
        it.off_x = it.target_x = float(col)
        it.off_y = it.target_y = float(row)
        it.redraw = lambda: None
        it.focused_window_index = lambda _r, _c: None
        return it

    def offset_agrees(self, it) -> bool:
        width = len(it.rows[it.row])
        return abs(it.target_x % width - it.col % width) < 1e-9

    def test_stepping_keeps_the_wheel_and_selection_together(self) -> None:
        it = self.nav([5, 5], col=2)
        for delta in (1, 1, 3, -4, 2, -1):
            it.step_workspace(delta)
            it.off_x = it.target_x
            with self.subTest(delta=delta):
                self.assertTrue(self.offset_agrees(it))

    def test_paging_away_mid_move_does_not_leave_them_disagreeing(self) -> None:
        """The regression: paging while a horizontal move was still
        animating stored the mid-flight offset against the destination
        column, and the two never lined up again."""
        it = self.nav([5, 1, 5], col=2)
        it.step_workspace(1)
        it.off_x = 2.4                       # mid-flight
        for _ in range(len(it.rows)):        # all the way round and back
            it.step_desktop(-1)
            it.off_y, it.off_x = it.target_y, it.target_x

        self.assertEqual(it.row, 0)
        self.assertTrue(self.offset_agrees(it))

    def test_the_selected_card_ends_up_centred(self) -> None:
        it = self.nav([5, 1, 5], col=2)
        it.step_workspace(1)
        it.off_x = 2.4
        it.step_desktop(-1)
        it.off_y, it.off_x = it.target_y, it.target_x
        it.step_desktop(1)
        it.off_y, it.off_x = it.target_y, it.target_x
        centred = axis_distance(it.col, it.off_x, len(it.rows[it.row]))

        self.assertAlmostEqual(centred, 0.0)

    def test_a_sideways_step_leaves_the_vertical_axis_alone(self) -> None:
        """The regression, and the one my simulations kept missing because
        they only ever asserted on the horizontal axis.

        Paging up four times leaves the vertical offset four laps along.
        Re-aiming it at float(row) is not that position — it is the same
        desktop a whole lap back — so a sideways step sent the sphere
        spinning all the way round through every desktop to reach it.
        """
        it = self.nav([5, 1, 5, 1], col=0)
        for _ in range(len(it.rows)):
            it.step_desktop(-1)
            it.off_x, it.off_y = it.target_x, it.target_y

        self.assertEqual(it.row, 0)
        parked_y = it.target_y
        self.assertLess(parked_y, -0.5)        # genuinely wrapped, not at 0

        it.step_workspace(-1)

        self.assertEqual(it.target_y, parked_y)

    def test_a_vertical_step_leaves_the_horizontal_axis_where_it_belongs(self) -> None:
        it = self.nav([5, 5], col=0)
        for _ in range(6):                     # past the horizontal wrap
            it.step_workspace(1)
            it.off_x = it.target_x
        parked_x = it.target_x
        it.step_desktop(1)
        it.off_x, it.off_y = it.target_x, it.target_y
        it.step_desktop(-1)
        it.off_x, it.off_y = it.target_x, it.target_y

        self.assertEqual(it.target_x, parked_x)

    def test_each_row_keeps_its_own_place(self) -> None:
        """Only the highlighted row scrolls; the others stay put."""
        it = self.nav([5, 5], col=0)
        it.step_workspace(2)
        it.off_x = it.target_x
        it.step_desktop(1)
        it.off_y, it.off_x = it.target_y, it.target_x
        it.step_desktop(-1)
        it.off_y, it.off_x = it.target_y, it.target_x

        self.assertEqual(it.col, 2)
        self.assertTrue(self.offset_agrees(it))

    def test_a_row_left_after_wrapping_is_resumed_where_it_was(self) -> None:
        """A row scrolled past its end is legitimately many laps along;
        coming back to it must not reset it to a bare column index."""
        it = self.nav([5, 5], col=0)
        for _ in range(7):
            it.step_workspace(1)
            it.off_x = it.target_x
        parked = it.target_x
        it.step_desktop(1)
        it.off_y, it.off_x = it.target_y, it.target_x
        it.step_desktop(-1)
        it.off_y, it.off_x = it.target_y, it.target_x

        self.assertEqual(it.off_x, parked)
        self.assertTrue(self.offset_agrees(it))


class TravelTests(unittest.TestCase):
    """A step is a distance travelled, not a destination."""

    COUNT = 5

    def test_a_single_step_travels_one(self) -> None:
        landed = axis_step(0, 1, self.COUNT)

        self.assertEqual(travel_target(0.0, 1, self.COUNT, landed), 1.0)

    def test_a_flick_travels_its_whole_distance_forwards(self) -> None:
        """The regression: scrolling three right on a wheel of five
        landed on the right card but animated two to the LEFT, because
        that was the shorter arc to the same index. A fast scroll visibly
        rebounded the way it came."""
        for delta in (2, 3, 4, 7):
            with self.subTest(delta=delta):
                landed = axis_step(0, delta, self.COUNT)
                self.assertEqual(travel_target(0.0, delta, self.COUNT, landed),
                                 float(delta))

    def test_a_flick_backwards_travels_backwards(self) -> None:
        for delta in (-2, -3, -4):
            with self.subTest(delta=delta):
                landed = axis_step(0, delta, self.COUNT)
                self.assertEqual(travel_target(0.0, delta, self.COUNT, landed),
                                 float(delta))

    def test_travelling_keeps_the_wheel_and_selection_in_step(self) -> None:
        """The offset may run many laps past the end; what has to hold is
        that it still agrees with the selected column, modulo the row."""
        offset, col = 0.0, 0
        for delta in (1, 3, -4, 2, 6, -1):
            landed = axis_step(col, delta, self.COUNT)
            offset = travel_target(offset, delta, self.COUNT, landed)
            col = landed
            with self.subTest(delta=delta):
                self.assertAlmostEqual(offset % self.COUNT, float(col))

    def test_a_non_wrapping_axis_stops_at_its_end(self) -> None:
        landed = axis_step(0, 5, 2)

        self.assertEqual(travel_target(0.0, 5, 2, landed), 1.0)

    def test_jumping_still_takes_the_shortest_way(self) -> None:
        """Stepping travels; going somewhere specific should not."""
        self.assertEqual(axis_target(4.0, 0, self.COUNT), 5.0)


class TilingTests(unittest.TestCase):
    """Cards tile the sphere's surface rather than overlapping it."""

    def spans(self):
        out = []
        for col in range(4):
            x, _y, w, _h, z = sphere_slot(col, 0, OUT_W, OUT_H)
            if z > overview_popup.CULL_Z:
                out.append((x, x + w))
        return out

    def test_cards_do_not_overlap_on_the_sphere(self) -> None:
        """The real criterion is angular: each card occupies its own arc
        of the surface. Screen bounding boxes are not the test — near the
        limb a card's far edge projects back towards the silhouette, so
        boxes can overlap while the surfaces they describe do not."""
        half_lon, _half_lat = half_angles(OUT_W, OUT_H, overview_popup.CARD_W_FRAC)
        step, _lat = sphere_steps(OUT_W, OUT_H, overview_popup.CARD_W_FRAC)

        self.assertLessEqual(2 * half_lon, step)

    def test_cards_in_front_do_not_overlap_on_screen_either(self) -> None:
        spans = [(x, x + w) for x, _y, w, _h, z
                 in (sphere_slot(c, 0, OUT_W, OUT_H) for c in range(4))
                 if z > 0.6]

        self.assertGreater(len(spans), 1)
        for (_left, right), (next_left, _r) in zip(spans, spans[1:]):
            self.assertGreaterEqual(next_left, right)

    def test_cards_are_separated_by_a_gutter_not_a_gap(self) -> None:
        """Tiled, not scattered: consecutive cards sit close enough to
        read as one surface."""
        spans = self.spans()
        first, second = spans[0], spans[1]

        self.assertLess(second[0] - first[1], OUT_W * 0.1)

    def test_card_size_and_spacing_move_together(self) -> None:
        """On a closed surface you cannot have big cards and many of
        them: asking for a wider card widens the step to match."""
        narrow = sphere_steps(OUT_W, OUT_H, 0.25)[0]
        wide = sphere_steps(OUT_W, OUT_H, 0.45)[0]

        self.assertAlmostEqual(narrow, wide, places=6)
        self.assertGreater(sphere_radius(OUT_W, OUT_H, 0.45),
                           sphere_radius(OUT_W, OUT_H, 0.25))

    def test_the_facing_card_comes_out_the_size_asked_for(self) -> None:
        for frac in (0.25, 0.30, 0.38):
            with self.subTest(frac=frac):
                width = sphere_slot(0, 0, OUT_W, OUT_H, frac)[2]
                self.assertAlmostEqual(width / OUT_W, frac, places=2)


class FaceWarpTests(unittest.TestCase):
    """Cards are patches of the sphere's surface, not rectangles pasted
    onto the tangent plane at their centre."""

    def quad(self, col, row):
        corners, _z, _point = card_quad(col, row, OUT_W, OUT_H)
        return corners

    def test_the_facing_card_projects_to_a_rectangle(self) -> None:
        """Which is what lets the zoom-out hand off from a flat
        full-screen desktop without a seam."""
        self.assertTrue(quad_is_rectangular(self.quad(0, 0)))

    def test_a_card_to_the_side_tapers_towards_its_far_edge(self) -> None:
        (_tlx, tly), (_trx, try_), (_brx, bry), (_blx, bly) = self.quad(1, 0)
        near, far = bly - tly, bry - try_

        self.assertGreater(near - far, 20)

    def test_a_card_above_tapers_towards_its_far_edge(self) -> None:
        (tlx, _tly), (trx, _try), (brx, _bry), (blx, _bly) = self.quad(0, 1)
        top, bottom = trx - tlx, brx - blx

        self.assertGreater(abs(top - bottom), 20)

    def test_taper_grows_with_distance_round_the_sphere(self) -> None:
        """Measured against the card, not in pixels: a card further round
        is also smaller, so its absolute taper peaks and then shrinks
        while the shape keeps getting more extreme."""
        def taper(col):
            (_a, tly), (_b, try_), (_c, bry), (_d, bly) = self.quad(col, 0)
            near, far = bly - tly, bry - try_
            return abs(near - far) / max(abs(near), abs(far), 1.0)

        self.assertLess(taper(0), taper(1))
        self.assertLess(taper(1), taper(2))

    def test_the_warp_is_flat_at_the_start_of_the_zoom(self) -> None:
        """Frame one is the live desktop and must not be curved."""
        rect = opening_slot(1, 0, OUT_W, OUT_H, 0.0)[:4]
        _c, _z, sphere_point = card_quad(1, 0, OUT_W, OUT_H)
        point = blend_to_sphere(sphere_point, rect, 0.0)
        quad = tuple(point(u, v) for u, v in ((0, 0), (1, 0), (1, 1), (0, 1)))

        self.assertTrue(quad_is_rectangular(quad))

    def test_the_warp_is_fully_applied_once_the_zoom_ends(self) -> None:
        rect = opening_slot(1, 0, OUT_W, OUT_H, 1.0)[:4]
        corners, _z, sphere_point = card_quad(1, 0, OUT_W, OUT_H)
        point = blend_to_sphere(sphere_point, rect, 1.0)

        for blended, settled in zip((point(0, 0), point(1, 1)),
                                    (corners[0], corners[2])):
            self.assertAlmostEqual(blended[0], settled[0], places=6)
            self.assertAlmostEqual(blended[1], settled[1], places=6)

    def test_taper_grows_monotonically_through_the_zoom(self) -> None:
        """No snap on the frame the animation ends."""
        _c, _z, sphere_point = card_quad(1, 0, OUT_W, OUT_H)

        def taper(t):
            rect = opening_slot(1, 0, OUT_W, OUT_H, t)[:4]
            point = blend_to_sphere(sphere_point, rect, ease_out_cubic(t))
            return abs((point(0, 1)[1] - point(0, 0)[1])
                       - (point(1, 1)[1] - point(1, 0)[1]))

        tapers = [taper(i / 10) for i in range(11)]
        self.assertEqual(tapers, sorted(tapers))


class WrapSeamTests(unittest.TestCase):
    """A wrapping axis repeats, so one item is genuinely in two places
    while it crosses the seam. Picking a single representative instead
    made it teleport across the screen at the halfway point."""

    COUNT = 5
    REACH = 3.5

    def positions(self, offset):
        """{(index, copy): (centre x, alpha)} for everything on screen."""
        out = {}
        for index in range(self.COUNT):
            base = (index - offset) % self.COUNT
            for distance in axis_copies(index, offset, self.COUNT, self.REACH):
                copy = round((distance - base) / self.COUNT)
                x, _y, w, _h, z = sphere_slot(distance, 0, OUT_W, OUT_H)
                out[(index, copy)] = (x + w / 2, depth_alpha(z))
        return out

    def test_nothing_visible_ever_jumps_while_scrolling(self) -> None:
        """The regression: a card used to teleport ~665px across the
        screen at alpha 0.64 as the offset crossed the seam."""
        steps, worst = 400, 0.0
        previous = self.positions(0.0)
        for i in range(1, steps + 1):
            current = self.positions(i * self.COUNT / steps)
            for key, (x, alpha) in current.items():
                if key not in previous:
                    continue
                was_x, was_alpha = previous[key]
                seen = max(alpha, was_alpha)
                if seen > 0.03:
                    worst = max(worst, abs(x - was_x) * seen)
            previous = current

        # Measured against ordinary motion rather than a fixed number of
        # pixels, so the test does not have to be retuned every time the
        # cards change size.
        step = self.COUNT / steps
        ordinary = abs(sphere_slot(step, 0, OUT_W, OUT_H)[0]
                       - sphere_slot(0, 0, OUT_W, OUT_H)[0])
        self.assertLess(worst, max(3.0, ordinary * 3))

    def test_the_set_of_positions_is_continuous_across_the_seam(self) -> None:
        """Either side of the flip the same two places are drawn, so the
        primary changing sign moves nothing."""
        before = sorted(round(d, 2) for d in axis_copies(3, 0.49, self.COUNT, self.REACH))
        after = sorted(round(d, 2) for d in axis_copies(3, 0.51, self.COUNT, self.REACH))

        self.assertEqual(len(before), 2)
        self.assertEqual([abs(d) for d in before], [abs(d) for d in reversed(after)])

    def test_an_item_is_drawn_in_two_places_while_crossing(self) -> None:
        copies = axis_copies(3, 0.4, self.COUNT, self.REACH)

        self.assertEqual(len(copies), 2)
        self.assertLess(copies[0], 0)
        self.assertGreater(copies[1], 0)

    def test_both_copies_are_drawn_identically_at_the_seam(self) -> None:
        """The duplicate is the point, not an artefact to hide. Since the
        cards tile the sphere the seam now falls at the limb, so the
        handover happens round the back — but it is still a handover
        between two drawn copies, never a card being moved."""
        alphas = [depth_alpha(sphere_slot(d, 0, OUT_W, OUT_H)[4])
                  for d in axis_copies(3, 0.5, self.COUNT, self.REACH)]

        self.assertEqual(len(alphas), 2)
        self.assertAlmostEqual(alphas[0], alphas[1], places=6)

    def test_the_stale_copy_retires_about_a_step_after_duplicating(self) -> None:
        """Not a lingering fade: it is gone within roughly one step of the
        seam, once it has gone round the back."""
        visible = [off / 10 for off in range(0, 40)
                   if len([d for d in axis_copies(3, off / 10, self.COUNT, self.REACH)
                           if depth_alpha(sphere_slot(d, 0, OUT_W, OUT_H)[4]) > 0.05]) == 2]

        self.assertLess(max(visible) - min(visible), 2.0)

    def test_a_non_wrapping_axis_has_a_single_copy(self) -> None:
        self.assertEqual(axis_copies(1, 0.0, 2, self.REACH), [1.0])

    def test_an_axis_too_long_to_wrap_within_view_never_duplicates(self) -> None:
        """With plenty of workspaces the seam is far behind the sphere."""
        self.assertEqual(len(axis_copies(0, 0.0, 20, self.REACH)), 1)

    def test_copies_stay_within_the_requested_reach(self) -> None:
        for offset in (0.0, 0.3, 1.7, 4.9):
            with self.subTest(offset=offset):
                for distance in axis_copies(2, offset, self.COUNT, self.REACH):
                    self.assertLessEqual(abs(distance), self.REACH)

    def test_a_card_slips_away_at_the_horizon_rather_than_blinking_out(self) -> None:
        """A retiring copy must not vanish at a third opacity."""
        edge = overview_popup.CULL_Z + 1e-6

        self.assertLess(depth_alpha(edge), 0.02)
        self.assertEqual(depth_alpha(overview_popup.CULL_Z), 0.0)


class TileLayoutTests(unittest.TestCase):
    def test_a_vertical_split_maps_to_side_by_side_tiles(self) -> None:
        card = (100.0, 100.0, 640.0, 400.0)
        out = (0, 0, 1280, 800)
        left = map_rect((0, 0, 640, 800), out, card)
        right = map_rect((640, 0, 640, 800), out, card)

        self.assertEqual(left, (100.0, 100.0, 320.0, 400.0))
        self.assertEqual(right, (420.0, 100.0, 320.0, 400.0))

    def test_a_nested_split_keeps_its_proportions(self) -> None:
        card = (0.0, 0.0, 1280.0, 800.0)
        out = (0, 0, 1280, 800)

        self.assertEqual(map_rect((640, 400, 640, 400), out, card),
                         (640.0, 400.0, 640.0, 400.0))

    def test_a_multi_output_offset_is_removed(self) -> None:
        """A window on a second output carries that output's origin; the
        tile must be placed relative to its own output, not the desktop."""
        card = (0.0, 0.0, 640.0, 400.0)
        out = (1280, 0, 1280, 800)

        self.assertEqual(map_rect((1280, 0, 640, 800), out, card),
                         (0.0, 0.0, 320.0, 400.0))

    def test_a_degenerate_output_does_not_divide_by_zero(self) -> None:
        card = (0.0, 0.0, 100.0, 100.0)

        self.assertEqual(map_rect((0, 0, 10, 10), (0, 0, 0, 0), card), card)

    def test_a_sliver_window_stays_clickable(self) -> None:
        _x, _y, w, h = map_rect((0, 0, 1, 1), (0, 0, 1280, 800),
                                (0.0, 0.0, 100.0, 100.0))

        self.assertGreaterEqual(w, 2.0)
        self.assertGreaterEqual(h, 2.0)


class ScrollTests(unittest.TestCase):
    WHEEL = overview_popup.WHEEL_UNITS_PER_DESKTOP

    def test_one_mouse_wheel_notch_is_exactly_one_step(self) -> None:
        """A wheel notch arrives as a smooth delta of 1.0; if a whole
        notch did not produce a step, the first click of every gesture
        would appear to do nothing."""
        steps, carry = accumulate_axis(0.0, 1.0, 0.01, self.WHEEL)

        self.assertEqual(steps, 1)
        self.assertAlmostEqual(carry, 0.0)

    def test_a_negative_delta_steps_backwards(self) -> None:
        self.assertEqual(accumulate_axis(0.0, -1.0, 0.01, self.WHEEL)[0], -1)

    def test_small_trackpad_deltas_accumulate_into_one_step(self) -> None:
        units = scroll_units(True, 0.25)
        carry, steps = 0.0, 0
        for _ in range(int(units / 0.25)):
            moved, carry = accumulate_axis(carry, 0.25, 0.01, units)
            steps += moved

        self.assertEqual(steps, 1)

    def test_a_fast_flick_travels_several_steps(self) -> None:
        self.assertEqual(accumulate_axis(0.0, 3.4, 0.01, self.WHEEL)[0], 3)

    def test_reversing_direction_drops_the_built_up_carry(self) -> None:
        """Otherwise pushing back the other way first pays off the carry
        you had going, and the sphere ignores you for a moment."""
        _steps, carry = accumulate_axis(0.9, -0.2, 0.01, self.WHEEL)

        self.assertLess(carry, 0.0)

    def test_a_pause_starts_a_fresh_gesture(self) -> None:
        idle = overview_popup.SCROLL_IDLE_RESET_S + 1.0
        _steps, carry = accumulate_axis(0.9, 0.2, idle, self.WHEEL)

        self.assertAlmostEqual(carry, 0.2)

    def test_a_zero_delta_moves_nothing(self) -> None:
        self.assertEqual(accumulate_axis(0.0, 0, 0.01, self.WHEEL), (0, 0.0))

    def test_a_trackpad_needs_more_travel_per_step_than_a_wheel(self) -> None:
        self.assertGreater(scroll_units(True, 0.2), scroll_units(False, 1.0))

    def test_an_unnamed_device_is_judged_by_the_shape_of_its_delta(self) -> None:
        """A wheel notch is exactly 1.0; a touchpad sends fractions."""
        self.assertEqual(scroll_units(None, 1.0),
                         overview_popup.WHEEL_UNITS_PER_DESKTOP)
        self.assertEqual(scroll_units(None, 0.25),
                         overview_popup.TRACKPAD_UNITS_PER_DESKTOP)

    def test_the_same_trackpad_travel_moves_a_third_as_far(self) -> None:
        wheel = accumulate_axis(0.0, 3.0, 0.01, scroll_units(False, 1.0))[0]
        pad = accumulate_axis(0.0, 3.0, 0.01, scroll_units(True, 0.25))[0]

        self.assertEqual((wheel, pad), (3, 1))


class IconFallbackTests(unittest.TestCase):
    def test_a_plain_app_id_is_tried_first(self) -> None:
        self.assertEqual(icon_candidates("chromium")[0], "chromium")

    def test_a_reverse_dns_app_id_also_tries_its_last_segment(self) -> None:
        candidates = icon_candidates("dev.ytmcli.gui.hybrid")

        self.assertEqual(candidates[0], "dev.ytmcli.gui.hybrid")
        self.assertIn("hybrid", candidates)

    def test_mixed_case_app_ids_try_a_lowercase_spelling(self) -> None:
        self.assertIn("blender", icon_candidates("Blender"))

    def test_every_candidate_list_ends_in_a_generic_icon(self) -> None:
        for app_id in ("chromium", "dev.a.b", "Blender", "?", ""):
            with self.subTest(app_id=app_id):
                self.assertEqual(icon_candidates(app_id)[-1],
                                 overview_popup.GENERIC_ICON)

    def test_candidates_are_not_repeated(self) -> None:
        candidates = icon_candidates("foot")

        self.assertEqual(len(candidates), len(set(candidates)))

    def test_lookup_of_an_unknown_app_returns_a_pixbuf_or_none(self) -> None:
        """The fallback path is a normal state — no grim, first run, a
        thin icon theme — so the lookup must resolve or give up quietly,
        never raise."""
        for app_id in ("", "?", "definitely-not-an-installed-app-9271"):
            with self.subTest(app_id=app_id):
                icon = overview_popup.load_icon(app_id)
                self.assertTrue(icon is None or icon.get_width() > 0)

    def test_lookups_are_cached_so_a_redraw_costs_nothing(self) -> None:
        """load_icon runs inside the draw handler, once per tile per
        frame — an uncached theme lookup there would be visible."""
        overview_popup._icon_cache.pop("chromium", None)
        first = overview_popup.load_icon("chromium")

        self.assertIn("chromium", overview_popup._icon_cache)
        self.assertIs(overview_popup.load_icon("chromium"), first)


class HitTestTests(unittest.TestCase):
    def test_pointer_hit_uses_the_cards_screen_rectangle(self) -> None:
        window = workspace_shots.Window(
            1, "foot", "shell", (0, 0, 500, 800), False)
        workspace = workspace_shots.Workspace(
            "1", 1, "eDP-1", (0, 0, 1000, 800), True, True, [window])
        slot = overview_popup.Slot("1", 1, 1, 1, workspace)
        card = (100.0, 100.0, 400.0, 300.0)
        popup = SimpleNamespace(
            row=0, col=0,
            _cards=[(0, 0, slot, card, 1.0, 1.0, 0.0, 0.0, None, None)])

        self.assertEqual(overview_popup.OverviewPopup.hit_test(popup, 150, 200),
                         (0, 0, 0))


if __name__ == "__main__":
    unittest.main()
