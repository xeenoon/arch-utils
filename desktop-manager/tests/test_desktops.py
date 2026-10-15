#!/usr/bin/env python3
"""Unit coverage for desktop bands over sway's flat workspace numbering."""

from __future__ import annotations

import unittest

import desktops
from desktops import (
    BAND,
    bar_slots,
    desktop_of,
    first_free_local,
    local_of,
    next_desktop,
    parse,
    serialize,
    surviving_reservations,
    sway_num,
    visible_desktops,
)


class BandArithmeticTests(unittest.TestCase):
    def test_the_first_band_is_sways_own_numbering(self) -> None:
        """Existing workspaces 1..10 are desktop 1 unchanged, so turning
        this on migrates nothing."""
        for num in range(1, BAND + 1):
            with self.subTest(num=num):
                self.assertEqual(desktop_of(num), 1)
                self.assertEqual(local_of(num), num)

    def test_the_second_band_restarts_its_local_numbering(self) -> None:
        self.assertEqual(desktop_of(BAND + 1), 2)
        self.assertEqual(local_of(BAND + 1), 1)
        self.assertEqual(local_of(BAND + 3), 3)

    def test_a_band_boundary_stays_with_its_own_desktop(self) -> None:
        self.assertEqual((desktop_of(BAND), local_of(BAND)), (1, BAND))
        self.assertEqual((desktop_of(BAND + 1), local_of(BAND + 1)), (2, 1))

    def test_desktop_and_local_round_trip_through_sway_num(self) -> None:
        for desktop in range(1, 5):
            for local in range(1, BAND + 1):
                with self.subTest(desktop=desktop, local=local):
                    num = sway_num(desktop, local)
                    self.assertEqual((desktop_of(num), local_of(num)),
                                     (desktop, local))

    def test_two_desktops_never_share_a_sway_number(self) -> None:
        seen = [sway_num(d, n) for d in range(1, 5) for n in range(1, BAND + 1)]

        self.assertEqual(len(seen), len(set(seen)))

    def test_a_local_beyond_the_band_is_clamped_into_it(self) -> None:
        self.assertEqual(desktop_of(sway_num(2, BAND + 5)), 2)

    def test_nonsense_numbers_do_not_escape_desktop_one(self) -> None:
        for num in (0, -1, -50):
            with self.subTest(num=num):
                self.assertEqual(desktop_of(num), 1)
                self.assertEqual(local_of(num), 1)


class FreeSlotTests(unittest.TestCase):
    def test_the_lowest_free_local_fills_a_gap(self) -> None:
        self.assertEqual(first_free_local(1, [1, 2, 4]), 3)

    def test_it_only_considers_its_own_desktop(self) -> None:
        """Workspaces on desktop 2 must not make desktop 1 look full."""
        self.assertEqual(first_free_local(1, [1, 11, 12, 13]), 2)

    def test_a_full_desktop_returns_the_last_slot(self) -> None:
        self.assertEqual(first_free_local(1, range(1, BAND + 1)), BAND)

    def test_a_new_desktop_takes_the_lowest_unused_index(self) -> None:
        self.assertEqual(next_desktop([1]), 2)
        self.assertEqual(next_desktop([1, 2, 3]), 4)

    def test_a_new_desktop_fills_a_gap_rather_than_appending(self) -> None:
        """Desktop indices are their position, so filling the gap is what
        puts the new one directly below the one above it."""
        self.assertEqual(next_desktop([1, 3]), 2)

    def test_the_first_desktop_is_taken_when_nothing_exists(self) -> None:
        self.assertEqual(next_desktop([]), 1)


class VisibleDesktopTests(unittest.TestCase):
    def test_desktops_are_derived_from_the_workspaces_that_exist(self) -> None:
        self.assertEqual(visible_desktops([1, 2, 11, 25]), [1, 2, 3])

    def test_a_reserved_desktop_shows_while_still_empty(self) -> None:
        """Sway destroys an empty workspace, so a new desktop would
        evaporate before you could put anything in it."""
        self.assertEqual(visible_desktops([1, 2], reserved=[2]), [1, 2])

    def test_desktop_one_always_has_a_row(self) -> None:
        self.assertEqual(visible_desktops([]), [1])

    def test_the_result_is_sorted_and_deduplicated(self) -> None:
        self.assertEqual(visible_desktops([11, 12, 1], reserved=[2, 2]), [1, 2])

    def test_junk_reservations_are_ignored(self) -> None:
        self.assertEqual(visible_desktops([1], reserved=["x", None, 0, -3]), [1])


class SweepTests(unittest.TestCase):
    """Closing the overview forgets desktops that were asked for and never
    used — a reservation is the only way a blank one outlives a session."""

    def test_a_reservation_that_never_got_a_window_is_swept(self) -> None:
        self.assertEqual(surviving_reservations([2, 3], occupied={2}), [2])

    def test_the_desktop_landed_on_survives_while_still_blank(self) -> None:
        """Making a desktop switches to it, so it is empty at exactly the
        moment the sweep runs."""
        self.assertEqual(surviving_reservations([2, 3], occupied=set(),
                                                keep=(3,)), [3])

    def test_desktops_with_windows_need_no_reservation_to_survive(self) -> None:
        """They have a row because they hold workspaces; the reservation
        is spare, and sweeping it changes nothing on the sphere."""
        self.assertEqual(surviving_reservations([], occupied={1, 2}), [])

    def test_nothing_reserved_sweeps_to_nothing(self) -> None:
        self.assertEqual(surviving_reservations([], occupied={1}, keep=(4,)),
                         [])

    def test_junk_never_survives_the_sweep(self) -> None:
        self.assertEqual(
            surviving_reservations([2], occupied={None, 0}, keep=("x", -1)),
            [])


class SerialisationTests(unittest.TestCase):
    def test_reservations_round_trip(self) -> None:
        self.assertEqual(parse(serialize([3, 1, 2])), [1, 2, 3])

    def test_the_payload_records_a_version(self) -> None:
        self.assertEqual(serialize([1])["version"], desktops.VERSION)

    def test_garbage_degrades_to_no_reservations_rather_than_raising(self) -> None:
        for payload in (None, [], "nonsense", {"desktops": "no"},
                        {"desktops": [{}, "x", -1]}):
            with self.subTest(payload=payload):
                self.assertEqual(parse(payload), [])

    def test_a_hand_written_file_may_use_strings(self) -> None:
        self.assertEqual(parse({"desktops": ["2", "3"]}), [2, 3])




class BarSlotTests(unittest.TestCase):
    @staticmethod
    def ws(num, name=None, **kw):
        return {"num": num, "name": name or str(num), **kw}

    def shown(self, entries):
        slots, _ytmcli = bar_slots(entries)
        return [s for s in slots if s is not None]

    def test_only_the_focused_desktops_band_is_shown(self) -> None:
        """The whole point of the banding, and the one thing waybar's own
        workspaces module cannot express."""
        entries = [self.ws(1), self.ws(2), self.ws(11), self.ws(12, focused=True)]

        self.assertEqual(self.shown(entries), [(1, []), (2, ["focused"])])

    def test_the_same_sway_state_shows_differently_per_desktop(self) -> None:
        entries = [self.ws(1, focused=True), self.ws(2), self.ws(11), self.ws(12)]

        self.assertEqual(self.shown(entries), [(1, ["focused"]), (2, [])])

    def test_a_later_band_is_relabelled_to_local_numbers(self) -> None:
        """Sway workspace 11 must reach the bar as 1, not 11."""
        entries = [self.ws(11), self.ws(13, focused=True)]
        slots, _ = bar_slots(entries)

        self.assertEqual(slots[0], (1, []))
        self.assertEqual(slots[2], (3, ["focused"]))
        self.assertIsNone(slots[1])

    def test_slots_the_desktop_lacks_are_empty(self) -> None:
        slots, _ = bar_slots([self.ws(1, focused=True)])

        self.assertEqual(slots[0], (1, ["focused"]))
        self.assertTrue(all(s is None for s in slots[1:]))

    def test_visible_and_urgent_reach_the_bar_as_classes(self) -> None:
        entries = [self.ws(1, focused=True), self.ws(2, visible=True),
                   self.ws(3, urgent=True)]
        slots, _ = bar_slots(entries)

        self.assertEqual([s[1] for s in slots[:3]],
                         [["focused"], ["visible"], ["urgent"]])

    def test_the_ytmcli_workspace_is_reported_separately(self) -> None:
        """It lives outside the bands and has its own indicator."""
        slots, ytmcli = bar_slots([self.ws(1, focused=True),
                                   self.ws(0, "0:__ytmcli")])

        self.assertTrue(ytmcli)
        self.assertEqual([s for s in slots if s], [(1, ["focused"])])

    def test_no_ytmcli_workspace_means_no_indicator(self) -> None:
        _slots, ytmcli = bar_slots([self.ws(1, focused=True)])

        self.assertFalse(ytmcli)

    def test_nothing_focused_falls_back_to_the_first_desktop(self) -> None:
        self.assertEqual(self.shown([self.ws(1), self.ws(11)]), [(1, [])])

    def test_junk_entries_are_ignored(self) -> None:
        slots, _ = bar_slots(["x", None, {"num": "no"}, self.ws(1, focused=True)])

        self.assertEqual([s for s in slots if s], [(1, ["focused"])])

    def test_an_empty_payload_shows_an_empty_bar(self) -> None:
        slots, ytmcli = bar_slots([])

        self.assertTrue(all(s is None for s in slots))
        self.assertFalse(ytmcli)


class DesktopPickerTests(unittest.TestCase):
    @staticmethod
    def ws(num, **kw):
        return {"num": num, "name": str(num), **kw}

    def test_lists_every_desktop_with_local_tab_numbers(self) -> None:
        entries = [self.ws(1), self.ws(2), self.ws(3),
                   self.ws(11), self.ws(12),
                   self.ws(21), self.ws(22), self.ws(23), self.ws(24)]
        self.assertEqual(desktops.desktop_groups(entries), [
            (1, [1, 2, 3]), (2, [1, 2]), (3, [1, 2, 3, 4])])

    def test_reserved_empty_desktop_has_a_selectable_first_tab(self) -> None:
        self.assertEqual(desktops.desktop_groups([self.ws(1)], reserved=[3]),
                         [(1, [1]), (3, [1])])

if __name__ == "__main__":
    unittest.main()
