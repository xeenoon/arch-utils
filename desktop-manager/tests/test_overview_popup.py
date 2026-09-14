#!/usr/bin/env python3
"""Unit coverage for the $mod+Tab carousel's geometry and icon fallback.

Only the free functions are exercised — they carry every layout decision,
so the wheel, the zoom-out and the fallback naming are all testable
without a compositor or a mapped window.
"""

from __future__ import annotations

import unittest

import overview_popup
from overview_popup import (
    accumulate_scroll,
    card_alpha,
    card_scale,
    ease_out_cubic,
    icon_candidates,
    map_rect,
    opening_alpha,
    opening_slot,
    settled_slot,
    scroll_units,
    shortest_step,
    spread,
    wheel_distance,
)

OUT_W, OUT_H = 1280, 800


class OpenAnimationTests(unittest.TestCase):
    def test_the_first_frame_exactly_fills_the_output(self) -> None:
        """The whole illusion: frame one must be the live desktop, so the
        centre card starts at the output rect to the pixel."""
        self.assertEqual(opening_slot(0.0, OUT_W, OUT_H, 0.0),
                         (0.0, 0.0, float(OUT_W), float(OUT_H)))

    def test_the_centre_card_is_opaque_from_the_first_frame(self) -> None:
        self.assertEqual(opening_alpha(0.0, 0.0), 1.0)

    def test_neighbours_are_invisible_at_the_first_frame(self) -> None:
        self.assertEqual(opening_alpha(1.0, 0.0), 0.0)
        self.assertEqual(opening_alpha(-2.0, 0.0), 0.0)

    def test_the_animation_ends_on_the_settled_slot(self) -> None:
        for distance in (-2.0, -1.0, 0.0, 1.0, 2.0):
            with self.subTest(distance=distance):
                self.assertEqual(opening_slot(distance, OUT_W, OUT_H, 1.0),
                                 settled_slot(distance, OUT_W, OUT_H))

    def test_the_centre_card_only_ever_shrinks(self) -> None:
        widths = [opening_slot(0.0, OUT_W, OUT_H, t / 10)[2] for t in range(11)]

        self.assertEqual(widths, sorted(widths, reverse=True))

    def test_with_no_desktop_to_zoom_out_of_the_centre_card_fades_in(self) -> None:
        """Opening from a workspace the overview does not list (ytmcli
        sits on workspace 0) must not show some other workspace at full
        screen pretending to be what you were just looking at."""
        rect = opening_slot(0.0, OUT_W, OUT_H, 0.0, False)

        self.assertNotEqual(rect, (0.0, 0.0, float(OUT_W), float(OUT_H)))
        self.assertEqual(opening_alpha(0.0, 0.0, False), 0.0)

    def test_that_entry_still_lands_on_the_settled_slot(self) -> None:
        self.assertEqual(opening_slot(0.0, OUT_W, OUT_H, 1.0, False),
                         settled_slot(0.0, OUT_W, OUT_H))
        self.assertEqual(opening_alpha(0.0, 1.0, False), 1.0)

    def test_easing_is_clamped_outside_the_unit_interval(self) -> None:
        self.assertEqual(ease_out_cubic(-1.0), 0.0)
        self.assertEqual(ease_out_cubic(2.0), 1.0)


class WheelTests(unittest.TestCase):
    def test_every_card_stays_on_screen_however_far_round_it_is(self) -> None:
        """A fixed step would push the third card off the display; the
        exponential spread is what keeps distant desktops visible."""
        for distance in range(-3, 4):
            with self.subTest(distance=distance):
                x, _y, w, _h = settled_slot(float(distance), OUT_W, OUT_H)
                self.assertLess(x, OUT_W, "card starts past the right edge")
                self.assertGreater(x + w, 0, "card ends before the left edge")

    def test_spread_is_symmetric_and_saturating(self) -> None:
        self.assertAlmostEqual(spread(2.0, OUT_W), -spread(-2.0, OUT_W))
        self.assertLess(spread(5.0, OUT_W), OUT_W * overview_popup.SPREAD_FRAC)

    def test_cards_shrink_and_fade_with_distance_but_never_vanish(self) -> None:
        self.assertGreater(card_scale(0.0), card_scale(1.0))
        self.assertGreater(card_alpha(0.0), card_alpha(1.0))
        self.assertGreaterEqual(card_scale(99.0), overview_popup.MIN_SCALE)
        self.assertGreaterEqual(card_alpha(99.0), overview_popup.MIN_ALPHA)

    def test_the_wheel_wraps_the_short_way_round(self) -> None:
        """From the last desktop the next one is the first, reached
        forwards rather than spinning back through the middle."""
        self.assertEqual(wheel_distance(0, 4.0, 5), 1.0)
        self.assertEqual(wheel_distance(4, 0.0, 5), -1.0)

    def test_stepping_past_the_end_keeps_going_forwards(self) -> None:
        self.assertEqual(shortest_step(4.0, 0, 5), 5.0)
        self.assertEqual(shortest_step(0.0, 4, 5), -1.0)

    def test_stepping_to_where_you_already_are_does_not_move(self) -> None:
        self.assertEqual(shortest_step(2.0, 2, 5), 2.0)

    def test_a_single_desktop_wheel_is_stationary(self) -> None:
        self.assertEqual(wheel_distance(0, 0.0, 1), 0.0)

    def test_an_empty_wheel_does_not_divide_by_zero(self) -> None:
        self.assertEqual(wheel_distance(0, 0.0, 0), 0.0)
        self.assertEqual(shortest_step(0.0, 0, 0), 0.0)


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
    UNIT = overview_popup.WHEEL_UNITS_PER_DESKTOP

    def test_one_mouse_wheel_notch_is_exactly_one_desktop(self) -> None:
        """A wheel notch arrives as a smooth delta of 1.0; if a whole
        notch did not produce a step, the first click of every gesture
        would appear to do nothing."""
        steps, carry = accumulate_scroll(0.0, 0, 1.0, 0.01)

        self.assertEqual(steps, 1)
        self.assertAlmostEqual(carry, 0.0)

    def test_scrolling_up_moves_towards_the_previous_desktop(self) -> None:
        steps, _carry = accumulate_scroll(0.0, 0, -1.0, 0.01)

        self.assertEqual(steps, -1)

    def test_horizontal_scroll_drives_the_same_wheel(self) -> None:
        self.assertEqual(accumulate_scroll(0.0, self.UNIT, 0, 0.01)[0], 1)
        self.assertEqual(accumulate_scroll(0.0, -self.UNIT, 0, 0.01)[0], -1)

    def test_small_trackpad_deltas_accumulate_into_one_step(self) -> None:
        carry, steps = 0.0, 0
        for _ in range(4):
            moved, carry = accumulate_scroll(carry, 0, self.UNIT / 4, 0.01)
            steps += moved

        self.assertEqual(steps, 1)

    def test_a_fast_flick_travels_several_desktops(self) -> None:
        steps, _carry = accumulate_scroll(0.0, 3.4 * self.UNIT, 0, 0.01)

        self.assertEqual(steps, 3)

    def test_a_diagonal_swipe_takes_the_larger_axis_not_the_sum(self) -> None:
        _steps, carry = accumulate_scroll(0.0, 0.4, 0.4, 0.01)

        self.assertAlmostEqual(carry, 0.4)

    def test_reversing_direction_drops_the_built_up_carry(self) -> None:
        """Otherwise pushing back the other way first pays off the carry
        you had going, and the wheel ignores you for a moment."""
        _steps, carry = accumulate_scroll(0.9, 0, -0.2, 0.01)

        self.assertLess(carry, 0.0)

    def test_a_pause_starts_a_fresh_gesture(self) -> None:
        idle = overview_popup.SCROLL_IDLE_RESET_S + 1.0
        _steps, carry = accumulate_scroll(0.9, 0, 0.2, idle)

        self.assertAlmostEqual(carry, 0.2)

    def test_a_zero_delta_event_moves_nothing(self) -> None:
        self.assertEqual(accumulate_scroll(0.0, 0, 0, 0.01), (0, 0.0))

    def test_a_trackpad_needs_more_travel_per_desktop_than_a_wheel(self) -> None:
        self.assertGreater(scroll_units(True, 0.2), scroll_units(False, 1.0))

    def test_an_unnamed_device_is_judged_by_the_shape_of_its_delta(self) -> None:
        """A wheel notch is exactly 1.0; a touchpad sends fractions."""
        self.assertEqual(scroll_units(None, 1.0),
                         overview_popup.WHEEL_UNITS_PER_DESKTOP)
        self.assertEqual(scroll_units(None, 0.25),
                         overview_popup.TRACKPAD_UNITS_PER_DESKTOP)

    def test_a_wheel_notch_still_steps_one_desktop(self) -> None:
        units = scroll_units(False, 1.0)

        self.assertEqual(accumulate_scroll(0.0, 0, 1.0, 0.01, units)[0], 1)

    def test_the_same_trackpad_travel_moves_a_third_as_far(self) -> None:
        units = scroll_units(True, 0.25)
        wheel_steps = accumulate_scroll(0.0, 0, 3.0, 0.01,
                                        scroll_units(False, 1.0))[0]
        pad_steps = accumulate_scroll(0.0, 0, 3.0, 0.01, units)[0]

        self.assertEqual(wheel_steps, 3)
        self.assertEqual(pad_steps, 1)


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


if __name__ == "__main__":
    unittest.main()
