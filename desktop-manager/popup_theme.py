"""Shared Catppuccin surfaces and compositor-managed popup positioning."""
from __future__ import annotations

import json
import math

import cairo
import subprocess

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
from gi.repository import Gdk, GtkLayerShell

# Mocha surface0 lifts controls above the terminal's base (#1e1e2e).
SHELL_RGB = (0x31 / 255, 0x32 / 255, 0x44 / 255)
BORDER_RGB = (0x58 / 255, 0x5b / 255, 0x70 / 255)
BAR_HEIGHT = 36
# Paint an 8px-wide opaque bridge over the bar rule before the shell's
# contour starts.  The one extra pixel keeps that contour on the rule:
#   (BAR_HEIGHT - BAR_OVERLAP) + (JOIN_MASK_HEIGHT + 0.5)
#       == BAR_HEIGHT - 0.5
JOIN_MASK_HEIGHT = 8
BAR_OVERLAP = JOIN_MASK_HEIGHT + 1

COMMON_CSS = b"""
* { font-family: "Adwaita Sans", "Symbols Nerd Font", "Noto Color Emoji"; }
label { color: #cdd6f4; }
button { background-image: none; text-shadow: none; }
button label { color: inherit; }
button:disabled, button:disabled label { color: #7f849c; }
button:focus { box-shadow: inset 0 0 0 1px #cba6f7; }
entry:focus { border-color: #cba6f7; box-shadow: inset 0 0 0 1px #cba6f7; }
entry selection { background: #cba6f7; color: #181825; }
checkbutton check { background: #1e1e2e; border: 1px solid #585b70; border-radius: 4px; }
checkbutton check:checked { background: #cba6f7; border-color: #cba6f7; color: #181825; }
scale trough { background: #11111b; border-radius: 99px; }
scale highlight { background: #cba6f7; border-radius: 99px; }
scale slider { background: #cdd6f4; border: 1px solid #cba6f7; box-shadow: none; }
/* Match the clipboard panel: an inset track and a substantial, quiet thumb.
   The fixed dimensions also keep GTK from morphing an overlay scrollbar while
   a popup is being scrolled. */
scrollbar { background: transparent; min-width: 12px; min-height: 12px; }
scrollbar.vertical { margin: 3px 2px 3px 0; }
scrollbar.horizontal { margin: 0 3px 2px 3px; }
scrollbar trough { background: #1e1e2e; border-radius: 8px; }
scrollbar slider {
  min-width: 10px; min-height: 36px; margin: 2px;
  background: #45475a; border: 1px solid #585b70; border-radius: 7px;
  box-shadow: none;
}
scrollbar slider:hover { background: #585b70; }
scrollbar slider:active { background: #6c7086; }
.saver-button { background: #cba6f7; color: #181825; }
.saver-button:hover { background: #b4befe; }
.saver-button:disabled { background: #45475a; color: #7f849c; }
button.active-btn, button.connected, button.attached-btn, button.mounted {
  background: #45475a; color: #a6e3a1;
}
button.active-btn:disabled, button.active-btn:disabled label { color: #a6e3a1; }
button.kill-btn, button.end { color: #f38ba8; }
button.kill-btn:hover, button.end:hover { background: #f38ba8; color: #181825; }
.power-row:hover { background: #45475a; }
.power-row.danger:hover { background: #45475a; }
.power-row.danger:hover .power-label { color: #f38ba8; }
"""


def themed_css(css: bytes) -> bytes:
    """Keep per-popup geometry and CSS isolation; share control states."""
    return css + COMMON_CSS


def focused_monitor():
    """Resolve Sway's focused output without mixing global and local offsets."""
    display = Gdk.Display.get_default()
    if display is None:
        return None
    try:
        result = subprocess.run(["swaymsg", "-t", "get_outputs", "-r"],
                                capture_output=True, text=True, timeout=1, check=True)
        outputs = json.loads(result.stdout)
        output = next((item for item in outputs if item.get("focused")), None)
        if output is not None:
            screen = Gdk.Screen.get_default()
            for index in range(display.get_n_monitors()):
                if screen.get_monitor_plug_name(index) == output["name"]:
                    return display.get_monitor(index)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return display.get_monitor(0) if display.get_n_monitors() else None


def center_popup(window) -> bool:
    """Unanchored horizontal edges center the *allocated* width, even on resize."""
    monitor = focused_monitor()
    if monitor is None:
        return False
    # Waybar occupies the TOP layer; popup shells use OVERLAY so they mask
    # its lower rule only within the popup opening.
    GtkLayerShell.set_layer(window, GtkLayerShell.Layer.OVERLAY)
    GtkLayerShell.set_monitor(window, monitor)
    for edge in (GtkLayerShell.Edge.LEFT, GtkLayerShell.Edge.RIGHT):
        GtkLayerShell.set_anchor(window, edge, False)
        GtkLayerShell.set_margin(window, edge, 0)
    GtkLayerShell.set_anchor(window, GtkLayerShell.Edge.TOP, True)
    GtkLayerShell.set_margin(window, GtkLayerShell.Edge.TOP, BAR_HEIGHT - BAR_OVERLAP)
    return True


def draw_attached_shell(cr, width, height, inset=24):
    """A tangent curve from the bar into the body, without a stepped shoulder.

    The top pixel covers the bar's bottom rule. Stroke only the outer contour;
    stroking the top would put a seam back across the joined surface.
    """
    cr.save()
    cr.set_operator(cairo.OPERATOR_SOURCE)
    cr.set_source_rgba(0, 0, 0, 0)
    cr.paint()
    cr.set_operator(cairo.OPERATOR_OVER)
    # The contour begins on the bar rule's centerline.  Keep only its upper
    # half opaque: filling the entire bridge would paint over bar controls.
    top = JOIN_MASK_HEIGHT + 0.5
    radius = min(float(inset), (height - top) / 2)
    bottom = 10.0
    right, left = width - radius, radius
    cr.new_path()
    cr.move_to(width, top)
    cr.arc_negative(width, top + radius, radius, -math.pi / 2, -math.pi)
    cr.line_to(right, height - bottom - 0.5)
    cr.arc(right - bottom, height - bottom - 0.5, bottom, 0, math.pi / 2)
    cr.line_to(left + bottom, height - 0.5)
    cr.arc(left + bottom, height - bottom - 0.5, bottom, math.pi / 2, math.pi)
    cr.line_to(left, top + radius)
    cr.arc_negative(0, top + radius, radius, 0, -math.pi / 2)
    contour = cr.copy_path()
    cr.close_path()
    cr.set_source_rgb(*SHELL_RGB)
    cr.fill()
    # Straddle the rule's centerline by half a logical pixel on each side.
    # At fractional output scales, a one-pixel rectangle leaves a blended
    # sample from Waybar's anti-aliased rule visible above the body.
    cr.rectangle(0, top - 1.5, width, 2)
    cr.set_source_rgb(*SHELL_RGB)
    cr.fill()
    cr.append_path(contour)
    cr.set_source_rgb(*BORDER_RGB)
    cr.set_line_width(1)
    cr.stroke()
    cr.restore()
    return False
