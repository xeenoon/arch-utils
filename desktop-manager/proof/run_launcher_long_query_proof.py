#!/usr/bin/env python3
"""Render and validate a long launcher query on the live layer-shell surface.

The regression made the input view request its one-line natural width even
though the surrounding search card was fixed-width.  This harness exercises
the real GTK allocation path, exposes a stable AT-SPI name only after the
layout assertions pass, and leaves the popup mapped briefly for ``ui`` to take
a screenshot.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import launcher_popup
from gi.repository import GLib, Gtk


PROOF_ACCESSIBLE_NAME = "launcher-overflow-proof-passed"
LONG_QUERY = (
    "This-is-a-deliberately-long-search-message-that-must-wrap-inside-the-box-"
    "without-making-the-popup-wider-than-its-shell-"
    "This-is-a-deliberately-long-search-message-that-must-wrap-inside-the-box-"
    "without-making-the-popup-wider-than-its-shell-"
    "This-is-a-deliberately-long-search-message-that-must-wrap-inside-the-box-"
    "without-making-the-popup-wider-than-its-shell"
)


def sway_json(message_type: str):
    result = subprocess.run(
        ["swaymsg", "-t", message_type, "-r"],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout)


def sway(command: str) -> None:
    subprocess.run(
        ["swaymsg", "-t", "command", command],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", default="9")
    parser.add_argument("--hold-seconds", type=float, default=3.0)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    original_workspace = next(
        str(item["name"])
        for item in sway_json("get_workspaces")
        if item.get("focused")
    )
    sway(f"workspace {json.dumps(str(args.workspace))}")

    popup_args = argparse.Namespace(
        x=None,
        y=None,
        center_bar=True,
        hosted=True,
        daemon=True,
        start_hidden=True,
    )
    popup = launcher_popup.LauncherPopup(popup_args)
    exit_code = 0

    def close() -> bool:
        popup.destroy()
        sway(f"workspace {json.dumps(original_workspace)}")
        Gtk.main_quit()
        return False

    def validate_layout() -> bool:
        nonlocal exit_code
        popup_width = popup.get_allocated_width()
        scroller_width = popup.scroller.get_allocated_width()
        input_width = popup.input_view.get_allocated_width()
        input_height = popup.input_view.get_allocated_height()
        failures = []
        if popup_width != launcher_popup.WINDOW_WIDTH:
            failures.append(
                f"popup width {popup_width} != {launcher_popup.WINDOW_WIDTH}"
            )
        if input_width > scroller_width:
            failures.append(
                f"input width {input_width} overflows scroller width {scroller_width}"
            )
        if input_height <= launcher_popup.MIN_CONTENT_HEIGHT:
            failures.append(
                f"long query did not receive wrapped height: {input_height}px"
            )
        if popup.get_input_text() != LONG_QUERY:
            failures.append("launcher query changed during layout")
        if failures:
            exit_code = 1
            print("FAIL " + "; ".join(failures), file=sys.stderr, flush=True)
            GLib.idle_add(close)
            return False

        popup.input_view.get_accessible().set_name(PROOF_ACCESSIBLE_NAME)
        print(
            "PASS launcher long-query allocation: "
            f"popup={popup_width}px scroller={scroller_width}px "
            f"input={input_width}x{input_height}px",
            flush=True,
        )
        GLib.timeout_add(int(args.hold_seconds * 1000), close)
        return False

    def populate() -> bool:
        popup.set_input_text(LONG_QUERY)
        GLib.timeout_add(250, validate_layout)
        return False

    try:
        popup.show_all()
        popup.status_label.hide()
        GLib.timeout_add(100, populate)
        Gtk.main()
    finally:
        if popup.get_visible():
            popup.destroy()
        current = next(
            str(item["name"])
            for item in sway_json("get_workspaces")
            if item.get("focused")
        )
        if current != original_workspace:
            sway(f"workspace {json.dumps(original_workspace)}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
