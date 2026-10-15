#!/usr/bin/env python3
"""Multi-page PNG UI with 56 manual hit regions per inaccessible page."""

import argparse
import json
import os
from pathlib import Path
import tkinter as tk

from PIL import Image, ImageDraw, ImageFont, ImageTk


HERE = Path(__file__).resolve().parent
FONT = "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"
COLS, ROWS = 7, 8
START_X, START_Y = 26, 116
CELL_W, CELL_H = 172, 58
GAP_X, GAP_Y = 12, 16
ROUTES = {
    "home": (31, "Fleet Registry", "inventory"),
    "inventory": (43, "Security Review", "security"),
    "security": (51, "Rotate Vault Key", None),
}


def ensure_xwayland_display():
    if os.environ.get("DISPLAY"):
        return
    sockets = sorted(Path("/tmp/.X11-unix").glob("X*"))
    if len(sockets) != 1:
        raise SystemExit("cannot determine XWayland DISPLAY")
    os.environ["DISPLAY"] = ":" + sockets[0].name.removeprefix("X")


class VisionPages:
    def __init__(self, state_file):
        self.state_file = Path(state_file)
        self.root = tk.Tk(className="VisionPages")
        self.root.title("Vision Pages Lab")
        self.root.geometry("1320x780")
        self.root.resizable(False, False)
        self.root.wm_attributes("-type", "dialog")
        self.canvas = tk.Canvas(self.root, width=1320, height=780,
                                highlightthickness=0, borderwidth=0,
                                background="#07111f")
        self.canvas.pack()
        self.canvas.bind("<Button-1>", self.on_click)
        self.page = "home"
        self.photo = None
        self.paint()

    def base_image(self):
        return Image.open(HERE / ("vision-pages-%s.png" % self.page)).convert("RGB")

    def paint(self, status="READY", color="#61e6b0"):
        image = self.base_image()
        draw = ImageDraw.Draw(image)
        draw.rectangle((20, 730, 700, 774), fill="#0d1b30")
        draw.text((27, 741), "STATUS: " + status,
                  font=ImageFont.truetype(FONT, 15), fill=color)
        self.photo = ImageTk.PhotoImage(image)
        self.canvas.delete("screen")
        self.canvas.create_image(0, 0, image=self.photo, anchor="nw",
                                 tags="screen")

    def hit_index(self, x, y):
        for index in range(COLS * ROWS):
            row, col = divmod(index, COLS)
            x1 = START_X + col * (CELL_W + GAP_X)
            y1 = START_Y + row * (CELL_H + GAP_Y)
            if x1 <= x < x1 + CELL_W and y1 <= y < y1 + CELL_H:
                return index
        return None

    def record(self, action, x, y):
        self.state_file.write_text(json.dumps({
            "page": self.page, "action": action, "x": x, "y": y,
        }, indent=2) + "\n")
        print("vision-pages: page=%s action=%s x=%d y=%d" %
              (self.page, action, x, y), flush=True)

    def on_click(self, event):
        index = self.hit_index(event.x, event.y)
        route_index, label, destination = ROUTES[self.page]
        if index != route_index:
            if index is not None:
                self.record("control-%02d" % (index + 1), event.x, event.y)
                self.paint("CONTROL %02d SELECTED" % (index + 1), "#ffd27a")
            return
        self.record(label, event.x, event.y)
        if destination:
            self.page = destination
            self.paint()
        else:
            self.paint("VAULT KEY ROTATED", "#ffd27a")

    def run(self):
        self.root.mainloop()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-file", default="/tmp/vision-pages-state.json")
    args = parser.parse_args()
    for page in ROUTES:
        asset = HERE / ("vision-pages-%s.png" % page)
        if not asset.exists():
            raise SystemExit("missing %s; run generate-vision-pages.py" % asset)
    ensure_xwayland_display()
    VisionPages(args.state_file).run()


if __name__ == "__main__":
    main()
