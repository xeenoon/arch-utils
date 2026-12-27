"""Scaled, read-only preview. Delegate layout editing and confirmation to nwg."""

from shutil import which

from . import displays
from .ui import Gtk, box, button, label, scroll


def draw_layout(canvas, cr, outputs):
    active = [(index, item["rect"]) for index, item in enumerate(outputs, 1) if item["active"]]
    if not active:
        return
    left = min(rect["x"] for _, rect in active)
    top = min(rect["y"] for _, rect in active)
    width = max(rect["x"] + rect["width"] for _, rect in active) - left
    height = max(rect["y"] + rect["height"] for _, rect in active) - top
    w, h = canvas.get_allocated_width(), canvas.get_allocated_height()
    scale = min((w - 32) / width, (h - 36) / height)
    cr.translate((w - scale * width) / 2, (h - scale * height) / 2)
    for index, rect in active:
        x, y = scale * (rect["x"] - left), scale * (rect["y"] - top)
        rw, rh = scale * rect["width"], scale * rect["height"]
        cr.rectangle(x + 3, y + 3, rw - 6, rh - 6)
        cr.set_source_rgb(0.24, 0.23, 0.35)
        cr.fill_preserve()
        cr.set_source_rgb(0.80, 0.68, 0.99)
        cr.set_line_width(2)
        cr.stroke()
        cr.set_font_size(min(28, rh / 2, rw / 2))
        text = str(index)
        extents = cr.text_extents(text)
        cr.move_to(x + (rw - extents.width) / 2, y + (rh + extents.height) / 2)
        cr.show_text(text)


def display_page(window):
    outputs = displays.connected()
    page = box(True, 14)
    canvas = Gtk.DrawingArea(height_request=180)
    canvas.get_style_context().add_class("layout")
    canvas.connect("draw", draw_layout, outputs)
    page.add(canvas)
    rows = box(True, 8)
    page.add(scroll(rows))
    for index, item in enumerate(outputs, 1):
        row = box(spacing=14, name="row")
        row.add(label(str(index), "number"))
        details = box(True, 3)
        model = (
            "Built-in display" if item["name"].startswith("eDP") else item.get("model") or "Display"
        )
        details.add(label(f"{model}  ·  {item['name']}", expand=True))
        mode = item["current_mode"]
        text = "Disabled"
        if item["active"] and mode:
            text = (
                f"{mode['width']} × {mode['height']}   ·   {mode['refresh'] / 1000:.2f} Hz"
                f"   ·   {item['scale']:.0%} scale"
            )
        details.add(label(text, "muted"))
        row.add(details)
        rows.add(row)
    actions = box(spacing=8)
    actions.add(button("Refresh", lambda: window.show_page("displays"), "view-refresh-symbolic"))
    if which("nwg-displays"):
        actions.pack_end(
            button("Arrange displays", window.open_editor, "video-display-symbolic", "primary"),
            False,
            False,
            0,
        )
    else:
        actions.add(label("Install nwg-displays to edit this layout.", "muted"))
    page.add(actions)
    return page
