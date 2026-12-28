"""Sway output discovery, reversible scale previews and advanced layout editing."""

import fcntl
import json
import os
import re
import subprocess
from pathlib import Path

from . import display_layout as layout
from .display_layout import attachment
from .settings import sway, write_atomic

OUTPUTS = Path.home() / ".config/sway/outputs"


def connected():
    return sorted(
        sway("-t", "get_outputs"), key=lambda item: (item["rect"]["x"], item["rect"]["y"])
    )


SCALES = (100, 125, 150, 175, 200)
PREVIEW_SECONDS = 15


def active_outputs():
    return {item["name"]: item for item in connected() if item["active"]}


def anchored_position(before, resized, neighbours):
    """Keep adjoining edges together without changing any other monitor."""
    edges = [attachment(before, other) for other in neighbours]
    rect = resized.copy()
    if "right" in edges:
        rect["x"] = before["x"] + before["width"] - rect["width"]
    if "bottom" in edges:
        rect["y"] = before["y"] + before["height"] - rect["height"]
    if edges != [attachment(rect, other) for other in neighbours] or "overlap" in edges:
        raise ValueError("Use Arrange displays to adjust these screens together.")
    return rect["x"], rect["y"]


def save_overrides(changes):
    """Leave existing blocks, custom directives and symlinks intact."""
    path = OUTPUTS.resolve()
    try:
        text = path.read_text()
    except FileNotFoundError:
        text = ""
    for name, fields in changes.items():
        # Earlier quick-scale overrides combined scale and position. Split in
        # place before editing either field so a scale-only edit keeps the
        # existing alignment and later hand-written overrides retain priority.
        if "scale" in fields or "pos" in fields:
            scale_prefix = f'# Desktop settings: scale for {name}\noutput "{name}" '
            pos_prefix = f'# Desktop settings: pos for {name}\noutput "{name}" '
            text = re.sub(
                "^" + re.escape(scale_prefix) + r"(scale [0-9.]+) (pos -?\d+ -?\d+)\n",
                scale_prefix + r"\1\n" + pos_prefix + r"\2\n",
                text,
                flags=re.MULTILINE,
            )
        for key, command in fields.items():
            prefix = f'# Desktop settings: {key} for {name}\noutput "{name}" '
            managed = re.escape(prefix) + (
                r"(?:enable|disable|mode [0-9x.@Hz]+|transform [a-z0-9-]+|"
                r"scale [0-9.]+(?: pos -?\d+ -?\d+)?|pos -?\d+ -?\d+)\n"
            )
            text = re.sub("^" + managed, "", text, flags=re.MULTILINE)
            if command is None:
                continue
            if text and not text.endswith("\n"):
                text += "\n"
            text += f"{prefix}{command}\n"
    write_atomic(path, text)


def save_scale(name, scale, position):
    fields = {"scale": f"scale {scale:g}{position}"}
    if position:
        # Supersede any standalone position saved in the arrangement editor.
        fields["pos"] = None
    save_overrides({name: fields})


def apply_layout(changes):
    # Bring replacements online before switching anything off, including on rollback.
    for disabling in (False, True):
        commands = [
            f'output "{name}" ' + " ".join(fields.values())
            for name, fields in changes.items()
            if fields and (fields.get("active") == "disable") == disabling
        ]
        if commands:
            if disabling and not any(
                changes.get(n, {}).get("active") != "disable" for n in active_outputs()
            ):
                raise RuntimeError("The replacement display did not turn on.")
            sway("; ".join(commands))


def restore_layout(before, requested, preview=None):
    """Restore the preview while preserving outputs changed by another client."""
    try:
        actual = layout.state(connected())
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        # Still try the original settings if a query timed out mid-transaction.
        actual = requested
    # Once a preview is ready, an output that differs from that snapshot
    # may have been changed by another display manager. Leave its settings
    # alone, including fields that the preview changed earlier.
    targets = actual.copy()
    for name, original in before.items():
        if name in actual and (preview is None or actual[name] == preview.get(name)):
            targets[name] = original
    changes = {n: layout.directives(actual[n], target) for n, target in targets.items()}
    if not any(changes.values()):
        return
    positions = []
    for name, target in targets.items():
        if target["active"] and re.fullmatch(r"[\w.-]+", name):
            # Restoring a mode can move other screens again. Position all of
            # them last, after dimensions and enabled outputs have settled.
            changes[name].pop("pos", None)
            positions.append(f'output "{name}" pos {target["x"]} {target["y"]}')
    try:
        apply_layout(changes)
    finally:
        if positions:
            sway("; ".join(positions))


def preview_layout(before, after, reply):
    outputs = connected()
    if layout.state(outputs) != before:
        raise ValueError("Display settings changed. Refresh and try again.")
    if any(not re.fullmatch(r"[\w.-]+", n) for n in before):
        raise ValueError("Unexpected output name")
    layout.validate(outputs, after)
    changes = {n: layout.directives(before[n], after[n]) for n in before}
    kept = False
    latest = after
    preview = None
    try:
        apply_layout(changes)
        latest = layout.state(connected())
        if not layout.matches(after, latest):
            raise RuntimeError("Sway could not apply the requested layout.")
        preview = latest
        if reply():
            latest = layout.state(connected())
            if latest != preview:
                raise RuntimeError("Displays changed during the preview.")
            save_overrides(changes)
            kept = True
    finally:
        if not kept:
            restore_layout(before, latest, preview)
    return kept


def preview_scale(name, percent, reply):
    """Run separately so both timeout and parent exit undo an unconfirmed preview."""
    if not re.fullmatch(r"[\w.-]+", name) or percent not in SCALES:
        raise ValueError("Invalid display or scale")
    outputs = active_outputs()
    if name not in outputs:
        raise ValueError("Display disconnected. Refresh and try again.")
    original = outputs.pop(name)
    rect = original["rect"]
    scale = percent / 100
    command = f'output "{name}" '
    kept = False
    restore_pos = position = ""
    try:
        sway(command + f"scale {scale}")
        resized = active_outputs().get(name)
        if not resized or resized["scale"] != scale:
            raise RuntimeError("This scale is unavailable on that display.")
        if outputs:
            x, y = anchored_position(rect, resized["rect"], [o["rect"] for o in outputs.values()])
            position = f" pos {x} {y}"
            if (x, y) != (resized["rect"]["x"], resized["rect"]["y"]):
                restore_pos = f" pos {rect['x']} {rect['y']}"
                sway(command + f"pos {x} {y}")
        if reply():
            if active_outputs().get(name, {}).get("scale") != scale:
                raise RuntimeError("Display settings changed. Refresh and try again.")
            save_scale(name, scale, position)
            kept = True
    finally:
        if not kept:
            try:
                unchanged = active_outputs().get(name, {}).get("scale") == scale
            except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
                # A failed query should not prevent a direct restore attempt.
                unchanged = True
            if unchanged:
                sway(command + f"scale {original['scale']}{restore_pos}")
    return kept


if __name__ == "__main__":
    import select
    import sys

    def notify(message):
        try:
            os.write(sys.stdout.fileno(), (message + "\n").encode())
            return True
        except BrokenPipeError:
            return False

    def confirm():
        if not notify("ready"):
            return False
        readable, _, _ = select.select([sys.stdin], [], [], PREVIEW_SECONDS)
        return bool(readable) and sys.stdin.read(1) == "k"

    try:
        # A new window can open before a closing window's helper has reverted.
        lock = Path(os.environ["XDG_RUNTIME_DIR"]) / "desktop-manager-scale.lock"
        with lock.open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("Another display preview is still active.") from None
            if sys.argv[1] == "--layout":
                before, after = json.loads(sys.argv[2])
                kept = preview_layout(before, after, confirm)
            else:
                kept = preview_scale(sys.argv[1], int(sys.argv[2]), confirm)
        notify("kept" if kept else "reverted")
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        notify(f"Could not apply display settings. {error}")
