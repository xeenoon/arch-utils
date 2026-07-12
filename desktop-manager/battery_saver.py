#!/usr/bin/env python3
"""Battery saver: lock down power draw for stretched-thin battery.

Five independent levers, each individually toggleable (the popup shows
them as checkboxes) and each recording exactly what it changed so
reverting restores the previous state:

  brightness     backlight to SAVER_BRIGHTNESS_PERCENT (2-4W)
  refresh        panel to the target refresh rate (120Hz -> 60Hz
                 default; target configurable, custom modes attempted)
  wallpaper      ghost animation frozen
  notifications  dunst paused (no surprise redraws)

enable() forces every lever on; disable() reverts every active lever.

Applied-lever state lives in $XDG_RUNTIME_DIR/battery-saver.json (per
session); the target refresh preference persists in
~/.config/battery-saver.json.

Levers that need root (amd_pstate EPP, platform_profile) are
intentionally absent — wire them via udev/sudoers later if wanted.
"""

import json
import os
import shlex
import shutil
import subprocess

RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
STATE_FILE = f"{RUNTIME_DIR}/battery-saver.json"
PREFS_FILE = os.path.expanduser("~/.config/battery-saver.json")

SAVER_BRIGHTNESS_PERCENT = 1  # 0 turns amdgpu backlights fully off
DEFAULT_TARGET_HZ = 60
DEFAULT_TIMEOUT_SECONDS = 60

LEVER_NAMES = ("brightness", "refresh", "screen_timeout", "wallpaper",
               "notifications")
LEVER_LABELS = {
    "brightness": "Backlight to 1%",
    "refresh": "Drop refresh rate",
    "screen_timeout": "Screen off when idle",
    "wallpaper": "Black out wallpaper",
    "notifications": "Pause notifications",
}


def _read_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path: str, data: dict) -> None:
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
    except OSError:
        pass


def read_state() -> dict:
    state = _read_json(STATE_FILE)
    if "levers" not in state or not isinstance(state["levers"], dict):
        state["levers"] = {}
    else:
        state["levers"] = {
            name: value for name, value in state["levers"].items()
            if name in LEVER_NAMES
        }
    return state


def lever_is_active(name: str) -> bool:
    saved = read_state()["levers"].get(name)
    if saved is None:
        return False
    if name == "screen_timeout":
        # the swayidle child can die externally (sway reload pkills
        # swayidle); a dead pid means the lever is effectively off
        return _pid_alive(saved.get("pid", -1))
    return True


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def all_active() -> bool:
    return all(lever_is_active(name) for name in LEVER_NAMES)


def is_active() -> bool:
    """Any lever engaged counts as saver being (partially) on."""
    return bool(read_state()["levers"])


def get_target_hz() -> int:
    value = _read_json(PREFS_FILE).get("target_hz", DEFAULT_TARGET_HZ)
    try:
        value = int(value)
    except (TypeError, ValueError):
        return DEFAULT_TARGET_HZ
    return value if 10 <= value <= 240 else DEFAULT_TARGET_HZ


def set_target_hz(value: int) -> None:
    prefs = _read_json(PREFS_FILE)
    prefs["target_hz"] = int(value)
    _write_json(PREFS_FILE, prefs)


def get_timeout_seconds() -> int:
    value = _read_json(PREFS_FILE).get("timeout_seconds",
                                       DEFAULT_TIMEOUT_SECONDS)
    try:
        value = int(value)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_SECONDS
    return value if 5 <= value <= 7200 else DEFAULT_TIMEOUT_SECONDS


def set_timeout_seconds(value: int) -> None:
    prefs = _read_json(PREFS_FILE)
    prefs["timeout_seconds"] = int(value)
    _write_json(PREFS_FILE, prefs)


# ---------------------------------------------------------------------------
# hardware helpers
# ---------------------------------------------------------------------------

def backlight_device() -> str:
    try:
        entries = sorted(os.listdir("/sys/class/backlight"))
    except OSError:
        return ""
    return entries[0] if entries else ""


def get_brightness_percent() -> int:
    device = backlight_device()
    if not device:
        return -1
    base = f"/sys/class/backlight/{device}"
    try:
        with open(f"{base}/brightness", encoding="ascii") as fh:
            current = int(fh.read().strip())
        with open(f"{base}/max_brightness", encoding="ascii") as fh:
            maximum = int(fh.read().strip())
    except (OSError, ValueError):
        return -1
    if maximum <= 0:
        return -1
    return round(100 * current / maximum)


def set_brightness_percent(percent: int) -> None:
    subprocess.run(["brightnessctl", "set", f"{percent}%"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=False)


def list_outputs() -> list:
    try:
        result = subprocess.run(["swaymsg", "-t", "get_outputs", "-r"],
                                capture_output=True, text=True, check=False)
    except OSError:
        return []
    if result.returncode != 0:
        return []
    try:
        outputs = json.loads(result.stdout)
    except ValueError:
        return []
    return outputs if isinstance(outputs, list) else []


def mode_string(mode: dict) -> str:
    return (f"{mode['width']}x{mode['height']}"
            f"@{mode['refresh'] / 1000.0:.3f}Hz")


def set_output_mode(name: str, mode: str, custom: bool = False) -> None:
    flag = "--custom " if custom else ""
    subprocess.run(["swaymsg", f"output {name} mode {flag}{mode}"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=False)


def current_refresh_mhz(name: str) -> int:
    for output in list_outputs():
        if output.get("name") == name:
            return (output.get("current_mode") or {}).get("refresh", -1)
    return -1


def apply_target_refresh(target_hz: int) -> list:
    """Lower every active output toward target_hz. Tries a listed mode
    at/below the target first, then a custom modeline, and verifies the
    result. Returns [(output, previous_mode_str, description)]."""
    changed = []
    for output in list_outputs():
        if not output.get("active"):
            continue
        name = output["name"]
        current = output.get("current_mode") or {}
        if not current or current.get("refresh", 0) <= target_hz * 1000:
            continue
        previous = mode_string(current)
        width, height = current["width"], current["height"]

        candidates = [m for m in output.get("modes", [])
                      if m.get("width") == width and m.get("height") == height
                      and m.get("refresh", 0) <= target_hz * 1000 + 500]
        applied = ""
        if candidates:
            best = max(candidates, key=lambda m: m.get("refresh", 0))
            set_output_mode(name, mode_string(best))
            if current_refresh_mhz(name) == best["refresh"]:
                applied = mode_string(best)
        if not applied:
            custom = f"{width}x{height}@{target_hz}Hz"
            set_output_mode(name, custom, custom=True)
            if current_refresh_mhz(name) <= target_hz * 1000 + 500:
                applied = custom + " (custom)"
        if not applied:
            # nothing worked; put the original back to be safe
            set_output_mode(name, previous)
            continue
        changed.append((name, previous, applied))
    return changed


# Laptop-panel connector prefixes; anything else in get_outputs is an
# external monitor (its mere presence counts, even if currently disabled
# because the lid is closed).
INTERNAL_OUTPUT_PREFIXES = ("eDP-", "LVDS-", "DSI-")


def external_monitor_connected() -> bool:
    return any(
        not str(output.get("name", "")).startswith(INTERNAL_OUTPUT_PREFIXES)
        for output in list_outputs()
    )


def idle_screen_off() -> str:
    """Power off every output — unless an external monitor is connected.

    swayidle goes by seat-wide input idleness, so closing the lid (hands
    off the built-in keyboard/touchpad) counts as idle even while content
    plays on a monitor. The screen must never turn off with a monitor
    attached, so every idle blanker fires this instead of a bare
    `output * power off`; checking at fire time means plugging or
    unplugging while a timer is armed is honoured on the next idle event.
    """
    if external_monitor_connected():
        return "external monitor connected: screens stay on"
    subprocess.run(["swaymsg", "output * power off"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=False)
    return "all outputs powered off"


def set_dunst_paused(paused: bool) -> None:
    value = "true" if paused else "false"
    subprocess.run(["dunstctl", "set-paused", value],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   check=False)


def set_ghost_blackout(blackout: bool) -> None:
    # Persist the desired state as the source of truth FIRST, so it holds even
    # if popupd is down right now — ghost_wallpaper reads this file on startup
    # and seeds every (re)built surface from it. This is what keeps the
    # checkbox and the actual wallpaper from drifting apart. Mirrors
    # ghost_wallpaper.BLACKOUT_FILE.
    blackout_file = f"{RUNTIME_DIR}/ghost-blackout"
    try:
        if blackout:
            open(blackout_file, "w", encoding="ascii").close()
        elif os.path.exists(blackout_file):
            os.remove(blackout_file)
    except OSError:
        pass
    # The live wallpaper lives in popupd; poke it through the FIFO so a running
    # instance updates immediately. popupd holds the FIFO O_RDWR, so
    # O_NONBLOCK never sees no-reader.
    fifo = f"{RUNTIME_DIR}/popupd.fifo"
    try:
        fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
    except OSError:
        return  # popupd not running: nothing to black out
    try:
        os.write(fd, b"blackout on\n" if blackout else b"blackout off\n")
    finally:
        os.close(fd)


# ---------------------------------------------------------------------------
# levers: apply_lever / revert_lever, each records its own restore data
# ---------------------------------------------------------------------------

def apply_lever(name: str) -> str:
    state = read_state()
    if name in state["levers"]:
        if name == "screen_timeout" and not lever_is_active(name):
            state["levers"].pop(name)  # stale entry: swayidle died
        else:
            return f"{name}: already applied"

    if name == "brightness":
        previous = get_brightness_percent()
        if previous < 0:
            return "brightness: no backlight found"
        set_brightness_percent(SAVER_BRIGHTNESS_PERCENT)
        state["levers"][name] = {"percent": previous}
        message = f"brightness {previous}% -> {SAVER_BRIGHTNESS_PERCENT}%"
    elif name == "refresh":
        target = get_target_hz()
        changed = apply_target_refresh(target)
        if not changed:
            return f"refresh: nothing above {target}Hz to lower"
        state["levers"][name] = {
            "outputs": [{"output": o, "mode": prev} for o, prev, _ in changed],
            "target": target}
        message = "; ".join(f"{o} {prev} -> {now}" for o, prev, now in changed)
    elif name == "screen_timeout":
        if not shutil.which("swayidle"):
            return "screen timeout: swayidle not installed (sudo pacman -S swayidle)"
        seconds = get_timeout_seconds()
        blank_command = (f"python3 {shlex.quote(os.path.abspath(__file__))}"
                         " idle-screen-off")
        proc = subprocess.Popen(
            ["swayidle", "timeout", str(seconds), blank_command,
             "resume", "swaymsg 'output * power on'"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        state["levers"][name] = {"pid": proc.pid, "seconds": seconds}
        message = (f"screen off after {seconds}s idle"
                   " (never while an external monitor is connected)")
    elif name == "wallpaper":
        set_ghost_blackout(True)
        state["levers"][name] = {}
        message = "wallpaper blacked out"
    elif name == "notifications":
        set_dunst_paused(True)
        state["levers"][name] = {}
        message = "notifications paused"
    else:
        return f"unknown lever {name}"

    _write_json(STATE_FILE, state)
    return message


def revert_lever(name: str) -> str:
    state = read_state()
    if name not in state["levers"]:
        return f"{name}: not applied"
    saved = state["levers"].pop(name)

    if name == "brightness":
        set_brightness_percent(saved.get("percent", 40))
        message = f"brightness restored to {saved.get('percent', 40)}%"
    elif name == "refresh":
        restored = []
        for entry in saved.get("outputs", []):
            set_output_mode(entry["output"], entry["mode"])
            restored.append(f"{entry['output']} -> {entry['mode']}")
        message = "; ".join(restored) if restored else "refresh: nothing saved"
    elif name == "screen_timeout":
        pid = saved.get("pid", -1)
        if _pid_alive(pid):
            os.kill(pid, 15)
        # never strand a powered-off panel
        subprocess.Popen(["swaymsg", "output * power on"],
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        message = "screen idle timeout removed"
    elif name == "wallpaper":
        set_ghost_blackout(False)
        message = "wallpaper restored"
    elif name == "notifications":
        set_dunst_paused(False)
        message = "notifications resumed"
    else:
        message = f"unknown lever {name}"

    _write_json(STATE_FILE, state)
    return message


def enable() -> list:
    """Force every lever on."""
    return [apply_lever(name) for name in LEVER_NAMES]


def disable() -> list:
    """Revert every active lever."""
    return [revert_lever(name) for name in LEVER_NAMES
            if lever_is_active(name)]


if __name__ == "__main__":
    import sys
    usage = ("usage: battery_saver.py {enable|disable|status|"
             "apply LEVER|revert LEVER|idle-screen-off}")
    argv = sys.argv[1:]
    if argv == ["idle-screen-off"]:
        print(idle_screen_off())
    elif argv == ["enable"]:
        print("\n".join(enable()))
    elif argv == ["disable"]:
        print("\n".join(disable() or ["nothing active"]))
    elif argv == ["status"]:
        levers = read_state()["levers"]
        for name in LEVER_NAMES:
            print(f"{name}: {'on' if name in levers else 'off'}")
    elif len(argv) == 2 and argv[0] in ("apply", "revert") \
            and argv[1] in LEVER_NAMES:
        fn = apply_lever if argv[0] == "apply" else revert_lever
        print(fn(argv[1]))
    else:
        print(usage, file=sys.stderr)
        sys.exit(1)
