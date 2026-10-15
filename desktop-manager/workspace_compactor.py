#!/usr/bin/env python3
"""Keep the ordinary numbered Sway workspaces contiguous, within each desktop.

Waybar displays the workspace names supplied by Sway.  When an empty numeric
workspace is destroyed, this listener renames later numeric workspaces down so
there is no gap in the bar (``1, 3, 4`` becomes ``1, 2, 3``).  Named
workspaces are deliberately left untouched.

Gaps are closed *inside each desktop's band* and never across them.  A
desktop owns a fixed band of sway's numbering (desktops.py), so compacting
globally would rename desktop 2's first workspace (11) down to 6 and quietly
move it to desktop 1 — the workspace would appear to jump desktops because an
unrelated one closed.  Each band compacts down to its own first number.
"""

from __future__ import annotations

import json
import signal
import subprocess
import sys
from collections.abc import Iterable, Mapping

from desktops import desktop_of, sway_num


def compact_commands(workspaces: Iterable[Mapping[str, object]]) -> list[str]:
    """Return Sway rename commands needed to close numeric workspace gaps.

    Only default workspace names (``"1"``, ``"2"``, ...) are managed.  This
    avoids unexpectedly rewriting a user's named workspace such as
    ``"3: code"``.  Renaming in ascending order makes each destination free
    before the next workspace is moved into it.
    """
    numbers = sorted(
        int(workspace["num"])
        for workspace in workspaces
        if isinstance(workspace.get("num"), int)
        and workspace["num"] > 0
        and workspace.get("name") == str(workspace["num"])
    )
    bands: dict[int, list[int]] = {}
    for number in numbers:
        bands.setdefault(desktop_of(number), []).append(number)

    commands = []
    for desktop, members in sorted(bands.items()):
        # Ascending within the band, so each destination is vacated before
        # the next workspace is renamed into it.
        for offset, number in enumerate(members, start=1):
            position = sway_num(desktop, offset)
            if number != position:
                commands.append(f"rename workspace {number} to {position}")
    return commands


def get_workspaces() -> list[dict[str, object]]:
    result = subprocess.run(
        ["swaymsg", "-t", "get_workspaces", "-r"],
        capture_output=True,
        check=False,
        text=True,
    )
    try:
        decoded = json.loads(result.stdout)
    except json.JSONDecodeError:
        return []
    return decoded if isinstance(decoded, list) else []


def compact() -> None:
    for command in compact_commands(get_workspaces()):
        subprocess.run(["swaymsg", command], check=False)


def main() -> int:
    def stop(_signum: int, _frame: object) -> None:
        # Interrupt the blocking subscription read so ``exec_always`` can
        # replace the listener promptly on a Sway config reload.
        raise SystemExit

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    subscription = subprocess.Popen(
        # ``-m`` keeps swaymsg connected after the first event.  Without it,
        # swaymsg exits after one reply and later workspace closures are missed.
        ["swaymsg", "-m", "-t", "subscribe", "-r", '["workspace"]'],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    try:
        if subscription.stdout is None:
            return 1
        for _event in subscription.stdout:
            compact()
    finally:
        subscription.terminate()
        try:
            subscription.wait(timeout=2)
        except subprocess.TimeoutExpired:
            subscription.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
