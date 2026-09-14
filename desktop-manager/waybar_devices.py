"""Read connected peripherals for Waybar without counting built-in USB devices."""
from pathlib import Path
import re
import subprocess


def bluetooth_connected() -> bool:
    try:
        result = subprocess.run(["bluetoothctl", "devices", "Connected"],
                                capture_output=True, text=True, timeout=2, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and any(
        line.startswith("Device ") for line in result.stdout.splitlines())


def external_usb_connected(root: Path = Path("/sys/bus/usb/devices")) -> bool:
    """Ignore root hubs and firmware-declared fixed cameras/radios.

    External hubs count as connected equipment. Unknown removability is common
    for peripherals and counts too; a fixed device's descendants inherit it.
    """
    for device in root.glob("*"):
        if not re.fullmatch(r"\d+-[\d.]+", device.name):
            continue
        fixed = False
        current = device
        while True:
            try:
                if (current / "removable").read_text().strip() == "fixed":
                    fixed = True
                    break
            except OSError:
                pass
            if "." not in current.name:
                break
            current = root / current.name.rsplit(".", 1)[0]
        if not fixed:
            return True
    return False
