#!/usr/bin/env python3
import argparse
import importlib.util
from pathlib import Path
import sys

import cairo
import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")

from gi.repository import Gdk, GLib, Gtk


def load_module(path: Path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def render_popup(module_path: Path, output_path: Path, percent: int) -> None:
    module = load_module(module_path)

    def fake_start_bar_watch(self):
        return None

    def fake_refresh_brightness(self):
        self._pending_percent = percent
        self.slider.set_value(percent)
        self.percent_label.set_text(str(percent))
        return GLib.SOURCE_REMOVE

    module.BrightnessPopup.start_bar_watch = fake_start_bar_watch
    module.BrightnessPopup.refresh_brightness = fake_refresh_brightness

    old_argv = sys.argv
    try:
        sys.argv = [str(module_path)]
        args = module.parse_args()
    finally:
        sys.argv = old_argv
    args.center_bar = True
    win = module.BrightnessPopup(args)
    win.show_all()

    def capture():
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        width = win.get_allocated_width()
        height = win.get_allocated_height()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
        cr = cairo.Context(surface)
        win.draw(cr)
        surface.write_to_png(str(output_path))
        win.destroy()
        Gtk.main_quit()
        return GLib.SOURCE_REMOVE

    GLib.idle_add(capture)
    Gtk.main()


def combine_images(before_path: Path, after_path: Path, output_path: Path) -> None:
    from PIL import Image, ImageDraw

    before = Image.open(before_path).convert("RGBA")
    after = Image.open(after_path).convert("RGBA")
    gap = 24
    label_h = 30
    width = before.width + after.width + gap * 3
    height = max(before.height, after.height) + gap * 2 + label_h
    canvas = Image.new("RGBA", (width, height), (24, 27, 37, 255))
    draw = ImageDraw.Draw(canvas)
    before_x = gap
    after_x = before_x + before.width + gap
    image_y = gap + label_h
    draw.text((before_x, gap), "Before", fill=(245, 245, 245, 255))
    draw.text((after_x, gap), "After", fill=(245, 245, 245, 255))
    canvas.alpha_composite(before, (before_x, image_y))
    canvas.alpha_composite(after, (after_x, image_y))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--before-module", type=Path, required=True)
    parser.add_argument("--after-module", type=Path, required=True)
    parser.add_argument("--before-output", type=Path, required=True)
    parser.add_argument("--after-output", type=Path, required=True)
    parser.add_argument("--comparison-output", type=Path, required=True)
    parser.add_argument("--percent", type=int, default=57)
    args = parser.parse_args()

    render_popup(args.before_module, args.before_output, args.percent)
    render_popup(args.after_module, args.after_output, args.percent)
    combine_images(args.before_output, args.after_output, args.comparison_output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
