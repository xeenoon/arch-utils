#!/usr/bin/env python3
"""Switch to the lowest-numbered free workspace in the current desktop.

Bound to the waybar '+' button beside the workspace list: fills the lowest
gap in the desktop you're standing on (1,2,4 -> 3). Switching to a
non-existent workspace in sway creates it empty and moves you there.

Each desktop owns a band of sway's numbering (see desktops.py), so "the
next free workspace" means the next free local slot in the current band,
not the next free number in sway's flat global sequence.
"""
import json
import subprocess
import sys

from desktops import desktop_of, first_free_local, sway_num


def get_workspaces() -> list:
    result = subprocess.run(
        ["swaymsg", "-t", "get_workspaces", "-r"],
        capture_output=True, text=True, check=False,
    )
    try:
        workspaces = json.loads(result.stdout)
    except (ValueError, TypeError):
        return []
    return [w for w in workspaces if isinstance(w, dict)]


def focused_num(workspaces) -> int:
    for w in workspaces:
        if w.get("focused"):
            num = w.get("num")
            return num if isinstance(num, int) and num >= 1 else 1
    return 1


def next_free_num(workspaces) -> int:
    """Lowest free local slot in the current desktop's band."""
    nums = {w.get("num", -1) for w in workspaces}
    desktop = desktop_of(focused_num(workspaces))
    return sway_num(desktop, first_free_local(desktop, nums))


def main() -> int:
    n = next_free_num(get_workspaces())
    subprocess.run(["swaymsg", f"workspace number {n}"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
