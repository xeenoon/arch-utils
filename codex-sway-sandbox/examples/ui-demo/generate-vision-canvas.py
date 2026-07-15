#!/usr/bin/env python3
"""Generate the deterministic pixel-only UI used by vision-canvas.py."""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


WIDTH, HEIGHT = 900, 560
HERE = Path(__file__).resolve().parent
OUTPUT = HERE / "vision-canvas.png"
FONT_DIR = Path("/usr/share/fonts/TTF")


def font(size, bold=False):
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    return ImageFont.truetype(FONT_DIR / name, size)


def rounded(draw, box, fill, outline=None, width=1, radius=12):
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline,
                           width=width)


def center_text(draw, box, text, text_font, fill):
    bounds = draw.textbbox((0, 0), text, font=text_font)
    width = bounds[2] - bounds[0]
    height = bounds[3] - bounds[1]
    x = box[0] + (box[2] - box[0] - width) / 2
    y = box[1] + (box[3] - box[1] - height) / 2 - bounds[1]
    draw.text((x, y), text, font=text_font, fill=fill)


def main():
    image = Image.new("RGB", (WIDTH, HEIGHT), "#0b1020")
    draw = ImageDraw.Draw(image)

    draw.rectangle((0, 0, WIDTH, 66), fill="#111a2e")
    draw.text((26, 18), "ORBIT CONTROL", font=font(24, True), fill="#f4f7ff")
    draw.text((705, 24), "REGION  EU-WEST", font=font(13), fill="#98a5c3")

    draw.rectangle((0, 66, 176, HEIGHT), fill="#0e1628")
    nav = [("OVERVIEW", 104), ("PIPELINES", 151), ("WORKERS", 198),
           ("ARTIFACTS", 245), ("SETTINGS", 292)]
    for index, (label, y) in enumerate(nav):
        if index == 1:
            rounded(draw, (16, y - 12, 160, y + 25), "#25345a", radius=8)
        draw.ellipse((29, y - 1, 39, y + 9), fill="#6f8cff")
        draw.text((50, y - 7), label, font=font(13, index == 1),
                  fill="#e9eeff" if index == 1 else "#8d9ab8")

    draw.text((204, 87), "Release pipeline", font=font(28, True),
              fill="#f7f9ff")
    draw.text((204, 125), "Realtime deployment telemetry · build 4821",
              font=font(14), fill="#8190b3")

    cards = [
        ((204, 162, 398, 264), "SUCCESS RATE", "98.7%", "+1.2%", "#57d6a2"),
        ((414, 162, 608, 264), "P95 LATENCY", "184 ms", "-16 ms", "#7aa2ff"),
        ((624, 162, 848, 264), "ACTIVE WORKERS", "24 / 32", "75%", "#d6a6ff"),
    ]
    for box, label, value, delta, accent in cards:
        rounded(draw, box, "#131d33", outline="#263454", radius=13)
        draw.text((box[0] + 16, box[1] + 14), label, font=font(12, True),
                  fill="#7f8dab")
        draw.text((box[0] + 16, box[1] + 42), value, font=font(25, True),
                  fill="#f6f8ff")
        draw.text((box[2] - 62, box[1] + 72), delta, font=font(12, True),
                  fill=accent)

    rounded(draw, (204, 282, 848, 414), "#111a2e", outline="#263454",
            radius=13)
    draw.text((222, 298), "RECENT STAGES", font=font(12, True),
              fill="#8492b1")
    headers = [("STAGE", 222), ("STATE", 436), ("DURATION", 584),
               ("OWNER", 725)]
    for label, x in headers:
        draw.text((x, 326), label, font=font(11, True), fill="#687694")
    rows = [("Compile assets", "COMPLETE", "01:42", "Mira"),
            ("Integration tests", "COMPLETE", "03:18", "Owen"),
            ("Production gate", "WAITING", "--", "Rae")]
    for row_index, row in enumerate(rows):
        y = 351 + row_index * 27
        draw.line((220, y - 7, 832, y - 7), fill="#202d49", width=1)
        colors = ("#dbe2f8", "#57d6a2" if row[1] == "COMPLETE" else "#f5c76b",
                  "#aab5d0", "#aab5d0")
        for text, (_, x), color in zip(row, headers, colors):
            draw.text((x, y), text, font=font(12), fill=color)

    draw.text((204, 431), "STATUS: READY", font=font(15, True),
              fill="#57d6a2")
    buttons = [
        ((204, 472, 400, 526), "Refresh Data", "#edf2ff", "#7a8bae",
         "#111a2e"),
        ((416, 472, 642, 526), "Deploy Build", "#dfe3ff", "#8c78ed",
         "#241657"),
        ((658, 472, 848, 526), "Cancel Job", "#f7e5eb", "#c66a88",
         "#4a1528"),
    ]
    for box, label, fill, outline, text_color in buttons:
        rounded(draw, box, fill, outline=outline, width=2, radius=12)
        center_text(draw, box, label, font(18, True), text_color)

    image.save(OUTPUT, "PNG", optimize=True)
    print("generated %s (%dx%d)" % (OUTPUT, WIDTH, HEIGHT))


if __name__ == "__main__":
    main()
