#!/usr/bin/env python3
"""Assert what the triangle app actually rendered, from a real screenshot.

Locates the ios-triangle window via swaymsg, grabs its content area with
grim (PPM, no PNG deps), and checks two pixels:
  - a corner pixel        -> must be the expected background colour
  - the triangle centroid -> must be the barycentric blend (~85,85,85)

Because `ui run` exec steps discard output and exit codes, every verdict is
also appended to proof/ios-triangle-pixels.log; run-test.sh gates on that.

Usage:
  check-pixels.py slate|teal|orange    run the assertions
  check-pixels.py --center             print 'X Y' of the window centre
  check-pixels.py --geometry           print 'X,Y WxH' (grim -g format)
"""
import json
import os
import subprocess
import sys

PALETTE = {
    "slate": (31, 31, 46),
    "teal": (0, 128, 128),
    "orange": (217, 115, 13),
}
CENTROID = (85, 85, 85)  # mean of pure red, green, blue vertices
TOLERANCE = 16
LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                   "..", "..", "proof", "ios-triangle-pixels.log")


def log(line):
    print(line)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def find_window():
    tree = json.loads(
        subprocess.check_output(["swaymsg", "-t", "get_tree"]))
    stack = [tree]
    while stack:
        node = stack.pop()
        stack += node.get("nodes", []) + node.get("floating_nodes", [])
        if (node.get("name") or "").startswith("ios-triangle"):
            r, w = node["rect"], node["window_rect"]
            return (node["name"], r["x"] + w["x"], r["y"] + w["y"],
                    w["width"], w["height"])
    sys.exit("ios-triangle window not found in sway tree")


def read_ppm(x, y, w, h):
    data = subprocess.check_output(
        ["grim", "-g", f"{x},{y} {w}x{h}", "-t", "ppm", "-"])
    # header: P6 <width> <height> <maxval>\n, then raw RGB
    fields, pos = [], 0
    while len(fields) < 4:
        while data[pos] in b" \t\r\n":
            pos += 1
        end = pos
        while data[end] not in b" \t\r\n":
            end += 1
        fields.append(data[pos:end])
        pos = end
    pos += 1
    assert fields[0] == b"P6", "unexpected grim output format"
    pw, ph = int(fields[1]), int(fields[2])
    return pw, ph, data[pos:]


def pixel(raw, pw, px, py):
    off = (py * pw + px) * 3
    return tuple(raw[off:off + 3])


def expect(name, got, want):
    delta = max(abs(g - w) for g, w in zip(got, want))
    status = "OK" if delta <= TOLERANCE else "FAIL"
    log(f"{status}: {name} rgb{got} vs expected rgb{want} (max delta {delta})")
    return delta <= TOLERANCE


def main():
    title, x, y, w, h = find_window()
    if "--center" in sys.argv:
        print(x + w // 2, y + h // 2)
        return
    if "--geometry" in sys.argv:
        print(f"{x},{y} {w}x{h}")
        return
    bg_name = sys.argv[1]
    if f"bg={bg_name}" not in title:
        log(f"FAIL: app state raced, expected bg={bg_name} in title {title!r}")
        sys.exit(1)
    pw, ph, raw = read_ppm(x, y, w, h)
    ok = expect(f"corner is {bg_name} background",
                pixel(raw, pw, 10, 10), PALETTE[bg_name])
    # centroid of vertices (0,.6) (-.6,-.5) (.6,-.5): NDC y=-0.1333
    ok &= expect("triangle centroid is RGB blend",
                 pixel(raw, pw, pw // 2, int(ph * 0.5667)), CENTROID)
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
