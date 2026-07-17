#!/usr/bin/env python3
"""Discover attached USB, serial, storage, and display devices.

The module intentionally uses sysfs and util-linux rather than a Python udev
binding so it works in the small desktop-manager install without another
resident service or Python dependency.
"""

from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path
import re
import subprocess
import termios
from typing import Any


RUNTIME_DIR = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))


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


IDENTITIES = (
    ("1366", None, "SEGGER J-Link debug probe", 115200),
    ("303a", None, "Espressif ESP32", 115200),
    ("2341", None, "Arduino", 9600),
    ("2e8a", None, "Raspberry Pi RP2040", 115200),
    ("0d28", None, "CMSIS-DAP debug probe", 115200),
    ("0483", "374", "ST-Link debug probe", 115200),
    ("0483", None, "STM32 USB device", 115200),
    ("10c4", None, "CP210x UART (often ESP32/ESP8266)", 115200),
    ("1a86", None, "CH34x UART (often ESP/Arduino)", 115200),
    ("0403", None, "FTDI UART/debug adapter", 115200),
)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def identify_usb(vid: str, pid: str, product: str = "", manufacturer: str = "") -> tuple[str, int]:
    """Return a useful family name and conservative monitor baud profile."""
    text = f"{manufacturer} {product}".lower()
    if "j-link" in text or "jlink" in text:
        return ("SEGGER J-Link debug probe", 115200)
    if "esp32" in text:
        return ("Espressif ESP32", 115200)
    if "esp8266" in text:
        return ("Espressif ESP8266", 115200)
    if "st-link" in text or "stlink" in text:
        return ("ST-Link debug probe", 115200)
    vid = vid.lower().zfill(4)
    pid = pid.lower().zfill(4)
    for known_vid, pid_prefix, label, baud in IDENTITIES:
        if vid == known_vid and (pid_prefix is None or pid.startswith(pid_prefix)):
            return (label, baud)
    label = product or manufacturer or f"USB {vid}:{pid}"
    return (label, 115200)


def usb_parent(path: Path) -> Path | None:
    path = path.resolve()
    for parent in (path, *path.parents):
        if (parent / "idVendor").exists() and (parent / "idProduct").exists():
            return parent
    return None


def _termios_diagnostics(devnode: str, fallback_baud: int) -> tuple[int, str]:
    speeds = {
        value: int(name[1:])
        for name in dir(termios)
        if name.startswith("B") and name[1:].isdigit() and isinstance((value := getattr(termios, name)), int)
    }
    fd = None
    try:
        fd = os.open(devnode, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY)
        attrs = termios.tcgetattr(fd)
        cflag = attrs[2]
        baud = speeds.get(attrs[4], fallback_baud)
        size = {
            termios.CS5: 5,
            termios.CS6: 6,
            termios.CS7: 7,
            termios.CS8: 8,
        }.get(cflag & termios.CSIZE, 8)
        parity = "N"
        if cflag & termios.PARENB:
            parity = "O" if cflag & termios.PARODD else "E"
        stop = 2 if cflag & termios.CSTOPB else 1
        flow = "RTS/CTS" if cflag & getattr(termios, "CRTSCTS", 0) else "no flow"
        return (baud, f"{size}{parity}{stop}, {flow}")
    except OSError:
        return (fallback_baud, "8N1, no flow")
    finally:
        if fd is not None:
            os.close(fd)


def serial_state_path(devnode: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", Path(devnode).name)
    return RUNTIME_DIR / f"serial-monitor-{safe}.json"


def serial_throughput(devnode: str) -> str:
    try:
        payload = json.loads(serial_state_path(devnode).read_text(encoding="utf-8"))
        rate = float(payload.get("rx_bps", 0))
        total = int(payload.get("rx_bytes", 0))
        return f"RX {format_rate(rate)} · {format_bytes(total)} total"
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return "RX idle"


def format_rate(rate: float) -> str:
    if rate >= 1_000_000:
        return f"{rate / 1_000_000:.1f} MB/s"
    if rate >= 1_000:
        return f"{rate / 1_000:.1f} kB/s"
    return f"{int(rate)} B/s"


def format_bytes(total: int) -> str:
    if total >= 1_000_000:
        return f"{total / 1_000_000:.1f} MB"
    if total >= 1_000:
        return f"{total / 1_000:.1f} kB"
    return f"{total} B"


def discover_serial(sys_class_tty: Path = Path("/sys/class/tty")) -> list[Device]:
    found = []
    patterns = ("ttyUSB", "ttyACM", "ttyAMA", "rfcomm")
    for tty in sorted(sys_class_tty.iterdir() if sys_class_tty.exists() else []):
        if not tty.name.startswith(patterns):
            continue
        devnode = f"/dev/{tty.name}"
        parent = usb_parent(tty / "device")
        vid = _read(parent / "idVendor") if parent else ""
        pid = _read(parent / "idProduct") if parent else ""
        product = _read(parent / "product") if parent else ""
        maker = _read(parent / "manufacturer") if parent else ""
        identity, profile_baud = identify_usb(vid, pid, product, maker)
        baud, framing = _termios_diagnostics(devnode, profile_baud)
        detail = f"{devnode} · {baud} baud · {framing} · {serial_throughput(devnode)}"
        found.append(Device(f"serial:{tty.name}", "serial", identity, detail, devnode, baud=baud, framing=framing))
    return found


def _flatten_block(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    for node in nodes:
        result.append(node)
        result.extend(_flatten_block(node.get("children") or []))
    return result


REPAIRABLE_FILESYSTEMS = {"exfat", "vfat", "fat", "msdos", "ntfs", "ntfs3", "fuseblk"}


def mount_access_label(mountpoint: str, fstype: str = "") -> str:
    if not mountpoint:
        return ""
    result = subprocess.run(
        ["findmnt", "--json", "--target", mountpoint, "--output", "OPTIONS"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return "mounted"
    try:
        filesystems = json.loads(result.stdout).get("filesystems") or []
    except json.JSONDecodeError:
        return "mounted"
    options = {
        item
        for item in str((filesystems[0] if filesystems else {}).get("options") or "").split(",")
        if item
    }
    if "ro" in options:
        if fstype.lower() in REPAIRABLE_FILESYSTEMS:
            return "read-only; run fsck"
        return "read-only"
    if "rw" in options:
        return "read/write"
    return "mounted"


def discover_storage() -> list[Device]:
    command = ["lsblk", "--json", "-o", "NAME,PATH,TYPE,FSTYPE,LABEL,SIZE,MOUNTPOINTS,RM,HOTPLUG,TRAN,VENDOR,MODEL,SERIAL"]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return []
    try:
        nodes = _flatten_block(json.loads(result.stdout).get("blockdevices", []))
    except json.JSONDecodeError:
        return []
    devices = []
    for node in nodes:
        if not (node.get("rm") or node.get("hotplug") or node.get("tran") == "usb"):
            continue
        path = str(node.get("path") or "")
        if not path:
            continue
        mounts = [str(item) for item in (node.get("mountpoints") or []) if item]
        fstype = str(node.get("fstype") or "")
        mountable = bool(fstype) and node.get("type") in ("part", "disk")
        # A partitioned USB stick otherwise appears three times: once as its
        # filesystem, once as the parent block disk, and once as raw USB
        # hardware. The filesystem row is the useful, actionable one.
        if not mountable:
            continue
        model = " ".join(str(node.get(k) or "").strip() for k in ("vendor", "model")).strip()
        name = str(node.get("label") or model or node.get("name") or "USB storage")
        mount_detail = (
            f"{mounts[0]} ({mount_access_label(mounts[0], fstype)})"
            if mounts
            else "not mounted"
        )
        detail = " · ".join(filter(None, (path, str(node.get("size") or ""), fstype or "unformatted", mount_detail)))
        devices.append(Device(
            f"storage:{path}",
            "storage",
            name,
            detail,
            path,
            bool(mounts),
            mounts[0] if mounts else "",
            mountable,
            fstype.lower(),
        ))
    return devices


def discover_usb(sys_bus: Path = Path("/sys/bus/usb/devices")) -> list[Device]:
    devices = []
    serial_nodes = {usb_parent(path / "device") for path in Path("/sys/class/tty").glob("ttyUSB*")}
    serial_nodes |= {usb_parent(path / "device") for path in Path("/sys/class/tty").glob("ttyACM*")}
    for path in sorted(sys_bus.iterdir() if sys_bus.exists() else []):
        if not re.fullmatch(r"\d+-[\d.]+", path.name) or path.resolve() in serial_nodes:
            continue
        device_class = _read(path / "bDeviceClass")
        if device_class == "09":  # root/external hubs are plumbing, not peripherals
            continue
        interface_classes = {
            _read(interface / "bInterfaceClass")
            for interface in path.parent.glob(f"{path.name}:*")
        }
        if device_class == "08" or "08" in interface_classes:
            # Mass-storage hardware is represented by its filesystem row from
            # discover_storage(), avoiding a second raw "Ultra"-style entry.
            continue
        vid, pid = _read(path / "idVendor"), _read(path / "idProduct")
        product, maker = _read(path / "product"), _read(path / "manufacturer")
        identity, _baud = identify_usb(vid, pid, product, maker)
        serial = _read(path / "serial")
        detail = f"USB {vid}:{pid}" + (f" · {serial}" if serial else "")
        devices.append(Device(f"usb:{path.name}", "usb", identity, detail))
    return devices


def discover_displays(sys_class_drm: Path = Path("/sys/class/drm")) -> list[Device]:
    devices = []
    for status in sorted(sys_class_drm.glob("card*-*/status")):
        if _read(status) != "connected":
            continue
        connector = status.parent.name.split("-", 1)[-1]
        modes = _read(status.parent / "modes").splitlines()
        mode = modes[0] if modes else "mode unknown"
        devices.append(Device(f"display:{status.parent.name}", "display", f"Display {connector}", f"Connected · {mode}"))
    return devices


def discover_all() -> list[Device]:
    order = {"serial": 0, "storage": 1, "display": 2, "usb": 3}
    devices = discover_serial() + discover_storage() + discover_displays() + discover_usb()
    return sorted(devices, key=lambda item: (order[item.kind], item.name.lower(), item.key))
