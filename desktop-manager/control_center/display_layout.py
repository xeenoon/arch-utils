"""Arrangement geometry and validated Sway settings. No GTK dependency."""

TRANSFORMS = {
    "normal": "Landscape",
    "90": "Portrait · 90°",
    "180": "Landscape · 180°",
    "270": "Portrait · 270°",
    "flipped": "Flipped",
    "flipped-90": "Flipped · 90°",
    "flipped-180": "Flipped · 180°",
    "flipped-270": "Flipped · 270°",
}
LIMIT = 65535


def mode_values(mode):
    return [mode["width"], mode["height"], mode["refresh"]] if mode else None


def modes(output):
    available = [mode_values(m) for m in output.get("modes", [])]
    current = mode_values(output.get("current_mode"))
    if current and current not in available:
        available.insert(0, current)
    return available


def state(outputs):
    return {
        o["name"]: {
            "active": o["active"],
            "mode": mode_values(o.get("current_mode")),
            "scale": o.get("scale") or 1,
            "transform": o.get("transform") or "normal",
            "x": o.get("rect", {}).get("x", 0),
            "y": o.get("rect", {}).get("y", 0),
        }
        for o in outputs
    }


def rectangle(screen):
    # Disabled virtual outputs may advertise no size until enabled.
    width, height, _ = screen["mode"] or (1280, 720, 0)
    if screen["transform"].endswith(("90", "270")):
        width, height = height, width
    return {
        "x": screen["x"],
        "y": screen["y"],
        "width": int(width / screen["scale"]),
        "height": int(height / screen["scale"]),
    }


def attachment(rect, other):
    """Return the edge shared with a neighbour, or flag an overlap."""
    dx = min(rect["x"] + rect["width"], other["x"] + other["width"]) - max(rect["x"], other["x"])
    dy = min(rect["y"] + rect["height"], other["y"] + other["height"]) - max(rect["y"], other["y"])
    if dx == 0 and dy > 0:
        return "right" if rect["x"] < other["x"] else "left"
    if dy == 0 and dx > 0:
        return "bottom" if rect["y"] < other["y"] else "top"
    return "overlap" if dx > 0 and dy > 0 else None


def snap(rect, others):
    """Find the nearest unobstructed edge. Snap close corners and centres."""
    candidates = []
    for other in others:
        for axis, size, cross, span in (
            ("x", "width", "y", "height"),
            ("y", "height", "x", "width"),
        ):
            start = other[cross]
            end = start + other[span] - rect[span]
            offset = min((start, end, (start + end) // 2), key=lambda p: abs(p - rect[cross]))
            if abs(offset - rect[cross]) > min(rect[span], other[span]) // 10:
                offset = rect[cross]
            for pos in (other[axis] - rect[size], other[axis] + other[size]):
                target = {**rect, axis: pos, cross: offset}
                if attachment(target, other) and all(
                    attachment(target, r) != "overlap" for r in others
                ):
                    distance = (pos - rect[axis]) ** 2 + (offset - rect[cross]) ** 2
                    candidates.append((distance, target["x"], target["y"]))
    return min(candidates)[1:] if candidates else (rect["x"], rect["y"])


def validate(outputs, proposed):
    current = state(outputs)
    if proposed.keys() != current.keys():
        raise ValueError("Displays changed. Refresh and try again.")
    active = []
    for item in outputs:
        name = item["name"]
        screen = proposed[name]
        if type(screen["active"]) is not bool:
            raise ValueError("Invalid display state.")
        if not screen["active"]:
            continue
        if screen["transform"] not in TRANSFORMS:
            raise ValueError("Invalid orientation.")
        scale = screen["scale"]
        if type(scale) not in (int, float) or not (
            0.5 <= scale <= 4 or scale == current[name]["scale"]
        ):
            raise ValueError("Scale must be between 50% and 400%.")
        if any(type(screen[k]) is not int or abs(screen[k]) > LIMIT for k in ("x", "y")):
            raise ValueError("Invalid coordinates.")
        if screen["mode"] not in (modes(item) or [None]):
            raise ValueError("Unsupported resolution or refresh rate.")
        active.append(rectangle(screen))
    if not active:
        raise ValueError("Keep at least one display enabled.")
    if any(attachment(r, s) == "overlap" for i, r in enumerate(active) for s in active[:i]):
        raise ValueError("Displays overlap. Drag them apart or adjust their positions.")


def directives(before, after):
    """Only modify edited settings. Newly enabled screens need their full state."""
    if not after["active"]:
        return {"active": "disable"} if before.get("active") is not False else {}
    if not before.get("active"):
        before = {}
    changes = {}
    if not before:
        changes["active"] = "enable"
    if after["mode"] and after["mode"] != before.get("mode"):
        w, h, refresh = after["mode"]
        rate = f"@{refresh / 1000:g}Hz" if refresh else ""
        changes["mode"] = f"mode {w}x{h}{rate}"
    for key in ("transform", "scale"):
        if after[key] != before.get(key):
            changes[key] = f"{key} {after[key]}"
    if any(after[k] != before.get(k) for k in ("x", "y")):
        changes["pos"] = f"pos {after['x']} {after['y']}"
    return changes


def matches(proposed, actual):
    if proposed.keys() != actual.keys():
        return False
    for name, screen in proposed.items():
        live = actual[name]
        if screen["active"] != live["active"]:
            return False
        if screen["active"]:
            # Wayland fractional scale is expressed in 120ths. Accept only
            # rounding to the nearest step, keeping mode and coordinates exact.
            if abs(screen["scale"] - live["scale"]) > 0.5 / 120 + 1e-6:
                return False
            if any(screen[k] != live[k] for k in ("transform", "x", "y")):
                return False
            if screen["mode"] is not None and screen["mode"] != live["mode"]:
                return False
    return True
