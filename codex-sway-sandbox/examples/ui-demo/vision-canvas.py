#!/usr/bin/env python3
"""Pixel-only UI: a PNG on Tk/XWayland with manual pointer hit-testing.

There are no GTK controls and no semantic button widgets. The three action
regions exist only as pixels in vision-canvas.png; clicks are interpreted by
their image-relative coordinates and the result is painted back into the image.
"""

import argparse
import json
import os
from pathlib import Path
import tkinter as tk

from PIL import Image, ImageDraw, ImageFont, ImageTk


HERE = Path(__file__).resolve().parent
ASSET = HERE / "vision-canvas.png"
BUTTONS = {
    "Refresh Data": (204, 472, 400, 526),
    "Deploy Build": (416, 472, 642, 526),
    "Cancel Job": (658, 472, 848, 526),
}
FONT = "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"


def ensure_xwayland_display():
    """Shell sessions predate sway's lazy XWayland DISPLAY assignment."""
    if os.environ.get("DISPLAY"):
        return
    sockets = sorted(Path("/tmp/.X11-unix").glob("X*"))
    if len(sockets) != 1:
        raise SystemExit("cannot determine XWayland DISPLAY from /tmp/.X11-unix")
    os.environ["DISPLAY"] = ":" + sockets[0].name.removeprefix("X")


class VisionCanvas:
    def __init__(self, state_file):
        self.state_file = Path(state_file)
        self.base = Image.open(ASSET).convert("RGB")
        self.root = tk.Tk(className="VisionCanvas")
        self.root.title("Vision Canvas Console")
        self.root.geometry("900x560")
        self.root.resizable(False, False)
        self.root.wm_attributes("-type", "dialog")
        self.canvas = tk.Canvas(
            self.root, width=self.base.width, height=self.base.height,
            highlightthickness=0, borderwidth=0, background="#0b1020")
        self.canvas.pack()
        self.canvas.bind("<Button-1>", self.on_click)
        self.photo = None
        self.paint("READY", "#57d6a2")

    def paint(self, status, color):
        image = self.base.copy()
        draw = ImageDraw.Draw(image)
        draw.rectangle((200, 422, 852, 463), fill="#0b1020")
        draw.text((204, 431), "STATUS: " + status,
                  font=ImageFont.truetype(FONT, 15), fill=color)
        self.photo = ImageTk.PhotoImage(image)
        self.canvas.delete("screen")
        self.canvas.create_image(0, 0, image=self.photo, anchor="nw",
                                 tags="screen")

    def on_click(self, event):
        for label, (x1, y1, x2, y2) in BUTTONS.items():
            if x1 <= event.x < x2 and y1 <= event.y < y2:
                status = label.upper() + " CLICKED"
                self.paint(status, "#f5c76b")
                self.state_file.write_text(json.dumps({
                    "action": label, "x": event.x, "y": event.y,
                }, indent=2) + "\n")
                print("vision-canvas: action=%s x=%d y=%d" %
                      (label, event.x, event.y), flush=True)
                return
        print("vision-canvas: ignored x=%d y=%d" %
              (event.x, event.y), flush=True)

    def run(self):
        self.root.mainloop()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-file", default="/tmp/vision-canvas-state.json")
    args = parser.parse_args()
    if not ASSET.exists():
        raise SystemExit("missing %s; run generate-vision-canvas.py" % ASSET)
    ensure_xwayland_display()
    VisionCanvas(args.state_file).run()


if __name__ == "__main__":
    main()
