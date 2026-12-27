"""Bridge Sway's live output data to the nwg-displays layout editor."""

import re
import subprocess
from pathlib import Path

from .settings import sway, write_atomic

OUTPUTS = Path.home() / ".config/sway/outputs"


def connected():
    return sorted(
        sway("-t", "get_outputs"), key=lambda item: (item["rect"]["x"], item["rect"]["y"])
    )


def snapshot(outputs):
    """Seed nwg-displays' first confirmation rollback with the current layout."""
    lines = []
    for output in outputs:
        name = output["name"]
        if not re.fullmatch(r"[\w.-]+", name):
            raise ValueError("Unexpected output name")
        if not output["active"]:
            lines.extend([f'output "{name}" {{', "    disable", "}"])
            continue
        mode, rect = output["current_mode"], output["rect"]
        rate = f"@{mode['refresh'] / 1000:g}Hz" if mode["refresh"] else ""
        lines.extend(
            [
                f'output "{name}" {{',
                "    enable",
                f"    mode {mode['width']}x{mode['height']}{rate}",
                f"    pos {rect['x']} {rect['y']}",
                f"    transform {output['transform']}",
                f"    scale {output['scale']:g}",
                "}",
            ]
        )
    return "\n".join(lines) + "\n"


def edit():
    if not OUTPUTS.exists() or not OUTPUTS.stat().st_size:
        write_atomic(OUTPUTS, snapshot(connected()))
    return subprocess.Popen(
        ["nwg-displays", "-o", str(OUTPUTS), "-n", "10"], start_new_session=True
    )
