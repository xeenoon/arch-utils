#!/usr/bin/env python3
"""Desktops: bands of workspace numbers, each with its own local 1..10.

Sway has one flat list of workspaces and every name in it must be unique,
so two desktops cannot both own a workspace literally called "1". What
they can own is a *band* of sway's numbering:

    desktop 1  ->  sway 1..10    shown as 1..10
    desktop 2  ->  sway 11..20   shown as 1..10
    desktop 3  ->  sway 21..30   shown as 1..10

Everything else follows from that arithmetic. Which desktop you are on is
not tracked state that can drift — it is `desktop_of(focused workspace)`.
`$mod+3` means "local 3 of wherever I am", which is `sway_num(desktop, 3)`.
Existing workspaces 1..10 are desktop 1 untouched, so nothing has to be
migrated to switch this on.

The only thing worth persisting is which desktops should exist while
holding nothing. Sway destroys a workspace the moment its last window
closes, so a freshly made desktop would evaporate before you could put
anything in it; a reservation keeps its row on the sphere until you do.

Rust-port notes: the numbering is pure integer arithmetic, `visible` is a
set union, and the only IO is load()/save() of a list of ints.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) \
    / "desktop-manager"
CONFIG_PATH = CONFIG_DIR / "desktops.json"
VERSION = 2

# Workspaces per desktop. Ten so that `$mod+1..9` plus `$mod+0` address a
# whole desktop and nothing is out of reach from the keyboard.
BAND = 10


def desktop_of(num: int) -> int:
    """Which desktop a sway workspace number belongs to. 1-based."""
    if num < 1:
        return 1
    return (num - 1) // BAND + 1


def local_of(num: int) -> int:
    """The number shown for a workspace inside its own desktop, 1..BAND."""
    if num < 1:
        return 1
    return (num - 1) % BAND + 1


def sway_num(desktop: int, local: int) -> int:
    """The real sway workspace number for a desktop's local slot."""
    return (max(1, desktop) - 1) * BAND + max(1, min(BAND, local))


def band_of(desktop: int) -> range:
    first = sway_num(desktop, 1)
    return range(first, first + BAND)


def first_free_local(desktop: int, taken) -> int:
    """Lowest unused local slot in a desktop, or BAND if it is full."""
    used = {local_of(n) for n in taken if desktop_of(n) == desktop}
    for local in range(1, BAND + 1):
        if local not in used:
            return local
    return BAND


def next_desktop(existing) -> int:
    """Lowest desktop index not in use.

    Desktop indices *are* their position, so filling the lowest gap is
    also what puts a new desktop directly below the one you were on when
    the gap is the next number along."""
    taken = set(existing)
    index = 1
    while index in taken:
        index += 1
    return index


def visible_desktops(nums, reserved=()) -> list:
    """Every desktop that should have a row: those holding live
    workspaces, those explicitly reserved, and always desktop 1."""
    found = {desktop_of(n) for n in nums if n >= 1}
    found |= {d for d in reserved if isinstance(d, int) and d >= 1}
    found.add(1)
    return sorted(found)


def surviving_reservations(reserved, occupied, keep=()) -> list:
    """Which reservations are worth keeping once the overview closes.

    A reservation only exists to hold a row open for a desktop that has
    nothing in it yet. One you never put a window on is a blank row in
    the way of the ones you use, so closing the overview sweeps it up.
    `keep` is the desktop you are left standing on when the overview goes
    away: it is blank precisely because you just asked for it."""
    spared = {d for d in keep if isinstance(d, int) and d >= 1}
    spared |= {d for d in occupied if isinstance(d, int) and d >= 1}
    return sorted({d for d in reserved if d in spared})


def parse(payload) -> list:
    """Reserved desktop indices from decoded JSON. A broken file costs the
    reservations, never the session."""
    if not isinstance(payload, dict):
        return []
    out = []
    for entry in payload.get("desktops", []):
        try:
            index = int(entry)
        except (TypeError, ValueError):
            continue
        if index >= 1:
            out.append(index)
    return sorted(set(out))


def serialize(reserved) -> dict:
    return {"version": VERSION, "desktops": sorted(set(reserved))}


def load() -> list:
    try:
        with open(CONFIG_PATH, encoding="utf-8") as handle:
            return parse(json.load(handle))
    except (OSError, ValueError):
        return []


def save(reserved) -> bool:
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".json.part")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(serialize(reserved), handle, indent=2)
            handle.write("\n")
        tmp.replace(CONFIG_PATH)
        return True
    except OSError:
        return False


def bar_slots(entries, slots: int = BAND) -> tuple:
    """What the bar should show, from `swaymsg -t get_workspaces`.

    Returns (per-slot list, ytmcli present). Each entry is None for a slot
    the current desktop does not have, else (local number, css classes).
    Only the focused workspace's own band is shown — that is the whole
    point of the bands, and waybar's own module cannot express it.
    """
    entries = [e for e in entries if isinstance(e, dict)]
    focused = next((e.get("num") for e in entries
                    if e.get("focused") and isinstance(e.get("num"), int)
                    and e["num"] >= 1), 1)
    desktop = desktop_of(focused)

    here, ytmcli = {}, False
    for entry in entries:
        if "ytmcli" in str(entry.get("name", "")).lower():
            ytmcli = True
            continue
        num = entry.get("num")
        if isinstance(num, int) and num >= 1 and desktop_of(num) == desktop:
            here[local_of(num)] = entry

    out = []
    for local in range(1, slots + 1):
        entry = here.get(local)
        if entry is None:
            out.append(None)
            continue
        classes = []
        if entry.get("focused"):
            classes.append("focused")
        elif entry.get("visible"):
            classes.append("visible")
        if entry.get("urgent"):
            classes.append("urgent")
        out.append((local, classes))
    return out, ytmcli


def desktop_groups(entries, reserved=()) -> list:
    """``[(desktop, [local slots...]), ...]`` for the desktop picker."""
    entries = [e for e in entries if isinstance(e, dict)]
    nums = [e.get("num") for e in entries
            if isinstance(e.get("num"), int) and e["num"] >= 1]
    groups = []
    for desktop in visible_desktops(nums, reserved):
        locals_here = sorted({local_of(num) for num in nums
                              if desktop_of(num) == desktop})
        # A reserved empty desktop has a real landing place even though sway
        # will not materialise it until selected.
        groups.append((desktop, locals_here or [1]))
    return groups
