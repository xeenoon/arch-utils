"""Sandbox inventory backed only by the host-approved grant manifest."""

from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path
import re
import termios


RUNTIME_DIR = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
MANIFEST = Path("/run/sandbox-devices/devices.json")


@dataclasses.dataclass(frozen=True)
class Device:
    key: str
    kind: str
    name: str
    detail: str
    devnode: str = ""
    mounted: bool = False
    mountpoint: str = ""
    mountable: bool = False
    fstype: str = ""
    baud: int | None = None
    framing: str = ""


def serial_state_path(devnode: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", Path(devnode).name)
    return RUNTIME_DIR / f"serial-monitor-{safe}.json"


def serial_throughput(devnode: str) -> str:
    try:
        payload = json.loads(serial_state_path(devnode).read_text())
        return f"RX {int(payload.get('rx_bytes', 0))} bytes"
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return "RX idle"


def serial_details(path: str) -> tuple[int, str]:
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY)
        attrs = termios.tcgetattr(fd)
        speeds = {getattr(termios, name): int(name[1:]) for name in dir(termios)
                  if name.startswith("B") and name[1:].isdigit()}
        return speeds.get(attrs[4], 115200), "8N1, no flow"
    except OSError:
        return 115200, "8N1, no flow"
    finally:
        if fd is not None:
            os.close(fd)


def discover_all() -> list[Device]:
    try:
        payload = json.loads(MANIFEST.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    devices = []
    for row in payload.get("devices") or []:
        paths = [str(path) for path in row.get("paths") or []]
        kind, name = str(row.get("kind") or "usb"), str(row.get("name") or "Granted device")
        detail, mode = str(row.get("detail") or ""), str(row.get("mode") or "ro")
        if kind == "serial" and paths:
            baud, framing = serial_details(paths[0])
            detail = f"{paths[0]} · {baud} baud · {framing} · {serial_throughput(paths[0])} · {mode}"
            devices.append(Device(str(row["id"]), "serial", name, detail, paths[0], baud=baud, framing=framing))
        elif kind == "storage" and paths:
            devices.append(Device(str(row["id"]), "storage", name, f"{paths[0]} · mounted {mode}", paths[0], True, paths[0], False))
        elif kind == "monitor":
            devices.append(Device(str(row["id"]), "display", name, detail or "Host-approved attach target"))
        else:
            devices.append(Device(str(row["id"]), "usb", name, detail or " · ".join(paths + [mode]), paths[0] if paths else ""))
    return devices
