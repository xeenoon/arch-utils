#!/usr/bin/env python3
"""Generate three dense PNG pages for the pixel-only navigation test."""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


WIDTH, HEIGHT = 1320, 780
COLS, ROWS = 7, 8
HERE = Path(__file__).resolve().parent
FONT_DIR = Path("/usr/share/fonts/TTF")

ROUTES = {
    "home": ("ATLAS HOME", "Fleet Registry", "inventory"),
    "inventory": ("ATLAS INVENTORY", "Security Review", "security"),
    "security": ("ATLAS SECURITY", "Rotate Vault Key", None),
}


def font(size, bold=False):
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    return ImageFont.truetype(FONT_DIR / name, size)


def center_text(draw, box, text, text_font, fill):
    bounds = draw.textbbox((0, 0), text, font=text_font)
    width = bounds[2] - bounds[0]
    height = bounds[3] - bounds[1]
    draw.text((box[0] + (box[2] - box[0] - width) / 2,
               box[1] + (box[3] - box[1] - height) / 2 - bounds[1]),
              text, font=text_font, fill=fill)


def labels(page, route_label):
    prefixes = {
        "home": ["Monitor", "Console", "Workflow", "Report"],
        "inventory": ["Cluster", "Service", "Archive", "Gateway"],
        "security": ["Policy", "Audit", "Token", "Keyring"],
    }
    values = []
    for index in range(COLS * ROWS):
        prefix = prefixes[page][index % len(prefixes[page])]
        values.append("%s %02d" % (prefix, index + 1))
    # Put route controls well inside the grid, not in a special nav bar.
    route_index = {"home": 31, "inventory": 43, "security": 51}[page]
    values[route_index] = route_label
    return values


def render(page, title, route_label):
    image = Image.new("RGB", (WIDTH, HEIGHT), "#07111f")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, WIDTH, 94), fill="#10213a")
    draw.text((28, 17), title, font=font(27, True), fill="#f6f8ff")
    draw.text((28, 57), "PIXEL ROUTER / 56 MANUAL HIT REGIONS",
              font=font(13, True), fill="#86a4d8")
    draw.text((1004, 31), "NODE  LAMBDA-7", font=font(14, True),
              fill="#9fb7dc")

    start_x, start_y = 26, 116
    cell_w, cell_h = 172, 58
    gap_x, gap_y = 12, 16
    for index, label in enumerate(labels(page, route_label)):
        row, col = divmod(index, COLS)
        x1 = start_x + col * (cell_w + gap_x)
        y1 = start_y + row * (cell_h + gap_y)
        box = (x1, y1, x1 + cell_w, y1 + cell_h)
        is_route = label == route_label
        fill = "#f0e9ff" if is_route else "#e8f0ff"
        outline = "#a878ff" if is_route else "#5d7fb8"
        text_fill = "#32166b" if is_route else "#102441"
        draw.rounded_rectangle(box, radius=9, fill=fill, outline=outline,
                               width=3 if is_route else 2)
        draw.ellipse((x1 + 12, y1 + 22, x1 + 22, y1 + 32),
                     fill="#8a5cf6" if is_route else "#4d78bd")
        center_text(draw, (x1 + 22, y1, x1 + cell_w - 5, y1 + cell_h),
                    label, font(14, True), text_fill)

    draw.rectangle((0, 722, WIDTH, HEIGHT), fill="#0d1b30")
    draw.text((27, 741), "STATUS: READY", font=font(15, True),
              fill="#61e6b0")
    draw.text((988, 741), "PAGE %s / CONTROL 56" % page.upper(),
              font=font(13, True), fill="#88a2c9")
    output = HERE / ("vision-pages-%s.png" % page)
    image.save(output, "PNG", optimize=True)
    print("generated %s (%dx%d, %d controls)" %
          (output, WIDTH, HEIGHT, COLS * ROWS))


def main():
    for page, (title, route_label, _destination) in ROUTES.items():
        render(page, title, route_label)


if __name__ == "__main__":
    main()
