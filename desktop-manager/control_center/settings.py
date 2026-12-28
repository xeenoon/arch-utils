"""User-owned settings. Only validated numbers and fixed tokens reach Sway."""

import json
import os
import re
import subprocess
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path.home() / ".config/desktop-manager"
SETTINGS = ROOT / "settings.json"
PINS = ROOT / "quick-apps.json"
DEFAULT_PINS = ("chromium.desktop", "org.kde.dolphin.desktop", "foot.desktop")
SLOTS = 6


def write_atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete_on_close=False, mode="w") as temp:
        temp.write(text)
        temp.close()
        os.replace(temp.name, path)


def read_json(path, default):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def load_pins(available):
    pins = read_json(PINS, [key for key in DEFAULT_PINS if key in available])
    if not isinstance(pins, list) or not all(isinstance(key, str) for key in pins):
        raise ValueError(f"Invalid application list in {PINS}")
    return list(dict.fromkeys(pins))


def save_pins(pins):
    write_atomic(PINS, json.dumps(pins, indent=2) + "\n")


def sway(*args):
    result = subprocess.run(
        ["swaymsg", "-r", *args], capture_output=True, text=True, timeout=2, check=False
    )
    if not result.stdout:
        raise RuntimeError(result.stderr.strip() or "No response from Sway")
    replies = json.loads(result.stdout)
    if replies == [] and args[:1] != ("-t",):
        raise RuntimeError("Sway did not acknowledge the command")
    for reply in replies if isinstance(replies, list) else [replies]:
        if not reply or not isinstance(reply, dict):
            raise RuntimeError("Unexpected reply from Sway")
        if not reply.get("success", True):
            raise RuntimeError(reply.get("error", "Sway rejected a command"))
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "Sway command failed")
    return replies


@dataclass(frozen=True)
class Settings:
    top: bool = False
    bottom: bool = False
    inner: int = 0
    outer: int = 0
    natural: bool = True
    tap: bool = True
    scroll: int = 30

    def __post_init__(self):
        for value in (self.top, self.bottom, self.natural, self.tap):
            if type(value) is not bool:
                raise ValueError("Switch values must be true or false")
        for value, low, high in ((self.inner, 0, 40), (self.outer, 0, 40), (self.scroll, 10, 200)):
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"Expected a whole number from {low} to {high}")

    @classmethod
    def load(cls):
        return cls(**read_json(SETTINGS, {}))

    def apply(self):
        commands = [
            "bar mainbar mode " + ("dock" if self.top else "hide"),
            "bar bottombar mode " + ("dock" if self.bottom else "hide"),
            "input type:touchpad natural_scroll " + ("enabled" if self.natural else "disabled"),
            "input type:touchpad tap " + ("enabled" if self.tap else "disabled"),
            f"input type:touchpad scroll_factor {self.scroll / 100:g}",
        ]
        # Set defaults for new workspaces as well as existing ones.
        for name, size in (("inner", self.inner), ("outer", self.outer)):
            commands.extend([f"gaps {name} {size}", f"gaps {name} all set {size}"])
        sway("; ".join(commands))

    def save(self):
        previous = self.load()
        try:
            self.apply()
            write_atomic(SETTINGS, json.dumps(asdict(self), indent=2) + "\n")
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
            previous.apply()
            raise


INTERFACE = ROOT / "interface.json"
BAR_ITEMS = ("gallery", "quick", "settings", "phone", "tablet")


@dataclass(frozen=True)
class Interface:
    """Appearance only. Never reapply input, gap or bar-mode settings here."""

    close_button: bool = False
    manage_button: bool = False
    hints: bool = False
    gallery: bool = False
    quick: bool = False
    settings: bool = False
    phone: bool = False
    tablet: bool = False

    def __post_init__(self):
        if any(type(value) is not bool for value in asdict(self).values()):
            raise ValueError("UI/UX switches must be true or false")

    @classmethod
    def show_all(cls):
        return cls(**{field.name: True for field in fields(cls)})

    @classmethod
    def load(cls):
        # A malformed optional file must not disable the picker or Settings.
        try:
            return cls(**read_json(INTERFACE, {}))
        except (OSError, TypeError, ValueError):
            return cls()

    def save(self):
        write_atomic(INTERFACE, json.dumps(asdict(self), indent=2) + "\n")
        self.apply()

    @staticmethod
    def apply():
        # Each popup reads the file on open. Wake only this Sway's Waybar
        # children, on a dedicated signal independent of popupd's sensors.
        match = re.fullmatch(
            r"sway-ipc\.\d+\.([1-9]\d*)\.sock", Path(os.getenv("SWAYSOCK", "")).name
        )
        if match:
            from gi.repository import Gio

            Gio.Subprocess.new(
                ["pkill", "-RTMIN+10", "-P", match[1], "-x", "waybar"],
                Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_SILENCE,
            )
