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
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import launcher_popup
from gi.repository import GLib, Gtk
from PIL import Image


PROOF_ACCESSIBLE_NAME = "launcher-overflow-proof-passed"
LONG_QUERY = (
    "This-is-a-deliberately-long-search-message-that-must-wrap-inside-the-box-"
    "without-making-the-popup-wider-than-its-shell-"
    "This-is-a-deliberately-long-search-message-that-must-wrap-inside-the-box-"
    "without-making-the-popup-wider-than-its-shell-"
    "This-is-a-deliberately-long-search-message-that-must-wrap-inside-the-box-"
    "without-making-the-popup-wider-than-its-shell"
)
SHELL_COLOR = (0x49, 0x4D, 0x64)
CARD_COLOR = (0x1F, 0x22, 0x30)


def capture(path: Path) -> None:
    subprocess.run(["grim", str(path)], check=True)


def painted_padding(
    path: Path,
    popup_x: int,
    popup_y: int,
    shell_height: int,
) -> dict[str, int]:
    """Count the rendered shell pixels surrounding the dark search card."""
    image = Image.open(path).convert("RGB")
    pixels = image.load()
    body_left = popup_x + launcher_popup.SIDE_INSET
    body_right = popup_x + launcher_popup.WINDOW_WIDTH - launcher_popup.SIDE_INSET
    body_top = popup_y + launcher_popup.SHOULDER_H
    shell_bottom = popup_y + shell_height

    card_points = [
        (x, y)
        for y in range(body_top, shell_bottom)
        for x in range(body_left, body_right)
        if pixels[x, y] == CARD_COLOR
    ]
    if not card_points:
        raise AssertionError(f"could not find painted search card in {path}")
    card_left = min(x for x, _y in card_points)
    card_right = max(x for x, _y in card_points)
    card_top = min(y for _x, y in card_points)
    card_bottom = max(y for _x, y in card_points)
    mid_y = (card_top + card_bottom) // 2

    return {
        "left_inset": card_left - body_left,
        "right_inset": body_right - (card_right + 1),
        "top_inset": card_top - body_top,
        "bottom_inset": shell_bottom - (card_bottom + 1),
        "left_grey_pixels": sum(
            pixels[x, mid_y] == SHELL_COLOR
            for x in range(body_left, card_left)
        ),
        "right_grey_pixels": sum(
            pixels[x, mid_y] == SHELL_COLOR
            for x in range(card_right + 1, body_right)
        ),
    }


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
    popup_x, popup_y = popup.compute_position()
    proof_prefix = Path("/tmp") / f"launcher-overflow-{os.getpid()}"
    short_screenshot = proof_prefix.with_name(proof_prefix.name + "-short.png")
    long_screenshot = proof_prefix.with_name(proof_prefix.name + "-long.png")
    short_padding = None

    def close() -> bool:
        popup.destroy()
        sway(f"workspace {json.dumps(original_workspace)}")
        Gtk.main_quit()
        return False

    def validate_layout() -> bool:
        nonlocal exit_code, short_padding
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
        capture(long_screenshot)
        long_padding = painted_padding(
            long_screenshot, popup_x, popup_y, popup._shell_height
        )
        expected_insets = {
            "left_inset": launcher_popup.CONTENT_INSET_X,
            "right_inset": launcher_popup.CONTENT_INSET_X,
            "top_inset": launcher_popup.CONTENT_INSET_Y,
            "bottom_inset": launcher_popup.CONTENT_INSET_Y,
        }
        if short_padding is None:
            failures.append("short-query padding was not measured")
        else:
            for key, expected in expected_insets.items():
                if short_padding[key] != expected:
                    failures.append(
                        f"short {key} {short_padding[key]}px != {expected}px"
                    )
                if long_padding[key] != expected:
                    failures.append(
                        f"long {key} {long_padding[key]}px != {expected}px"
                    )
            if short_padding != long_padding:
                failures.append(
                    f"painted padding changed after resize: "
                    f"short={short_padding}, long={long_padding}"
                )
        if long_padding["left_grey_pixels"] != long_padding["right_grey_pixels"]:
            failures.append(
                "long-query grey pixels differ: "
                f"left={long_padding['left_grey_pixels']}, "
                f"right={long_padding['right_grey_pixels']}"
            )
        if failures:
            exit_code = 1
            print("FAIL " + "; ".join(failures), file=sys.stderr, flush=True)
            GLib.idle_add(close)
            return False

        popup.input_view.get_accessible().set_name(PROOF_ACCESSIBLE_NAME)
        print(
            "PASS launcher long-query allocation: "
            f"popup={popup_width}px scroller={scroller_width}px "
            f"input={input_width}x{input_height}px; "
            f"short grey L/R={short_padding['left_grey_pixels']}/"
            f"{short_padding['right_grey_pixels']}px, "
            f"long grey L/R={long_padding['left_grey_pixels']}/"
            f"{long_padding['right_grey_pixels']}px; "
            f"insets L/R/T/B={long_padding['left_inset']}/"
            f"{long_padding['right_inset']}/{long_padding['top_inset']}/"
            f"{long_padding['bottom_inset']}px",
            flush=True,
        )
        GLib.timeout_add(int(args.hold_seconds * 1000), close)
        return False

    def validate_short_layout() -> bool:
        nonlocal short_padding
        capture(short_screenshot)
        short_padding = painted_padding(
            short_screenshot, popup_x, popup_y, popup._shell_height
        )
        popup.set_input_text(LONG_QUERY)
        GLib.timeout_add(250, validate_layout)
        return False

    def populate() -> bool:
        popup.set_input_text("short resize check")
        GLib.timeout_add(250, validate_short_layout)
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
        short_screenshot.unlink(missing_ok=True)
        long_screenshot.unlink(missing_ok=True)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
