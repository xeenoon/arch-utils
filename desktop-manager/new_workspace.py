#!/usr/bin/env python3
"""Switch to the lowest-numbered workspace that doesn't exist yet.

Bound to the waybar '+' button beside the workspace list: fills the lowest
gap (1,2,4 -> 3) or extends past the end (1..10 -> 11). Switching to a
non-existent workspace in sway creates it empty and moves you there.
"""
import json
import subprocess
import sys


def existing_nums() -> set:
    result = subprocess.run(
        ["swaymsg", "-t", "get_workspaces", "-r"],
        capture_output=True, text=True, check=False,
    )
    try:
        workspaces = json.loads(result.stdout)
    except (ValueError, TypeError):
        return set()
    return {w.get("num", -1) for w in workspaces if isinstance(w, dict)}


def main() -> int:
    nums = existing_nums()
    n = 1
    while n in nums:
        n += 1
    subprocess.run(["swaymsg", f"workspace number {n}"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
