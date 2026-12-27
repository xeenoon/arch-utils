"""One-shot KDE Connect actions. Keep network work out of GTK and popupd."""

import os
import subprocess
import time
from pathlib import Path

from gi.repository import Gio, GLib

from .settings import ROOT

DEVICE_FILE = ROOT / "phone-id"
SERVICE = "org.kde.kdeconnect"
DAEMON = "/modules/kdeconnect"


def call(path, interface, method, args=None):
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    reply = bus.call_sync(
        SERVICE,
        path,
        f"{SERVICE}.{interface}",
        method,
        args,
        None,
        Gio.DBusCallFlags.NONE,
        12000,
        None,
    )
    values = reply.unpack()
    return values[0] if values else None


def select_phone():
    online = call(DAEMON, "daemon", "devices", GLib.Variant("(bb)", (True, True)))
    if DEVICE_FILE.exists():
        device = DEVICE_FILE.read_text().strip()
        if device not in online:
            raise RuntimeError("Your phone is offline. Open KDE Connect on the same Wi-Fi.")
        return device
    if len(online) != 1:
        raise RuntimeError("Connect one paired phone or set your preferred phone in phone-id.")
    return online[0]


def camera_folder(mount, directories):
    """Prefer camera photos, allowing both Android volume and individual folder grants."""
    mount = mount.resolve(strict=True)
    for directory in directories:
        root = Path(directory)
        if not root.is_relative_to(mount) or ".." in root.parts:
            continue
        for relative in ("DCIM/Camera", "Camera", "DCIM"):
            path = root / relative
            if path.is_dir() and path.resolve().is_relative_to(mount):
                return path
    return mount


def gallery(device):
    def sftp(method):
        return call(f"{DAEMON}/devices/{device}/sftp", "device.sftp", method)

    if not sftp("isMounted") and not sftp("mountAndWait"):
        error = sftp("getMountError")
        if "permission" in error.casefold():
            raise RuntimeError("On the phone, open KDE Connect and allow Filesystem access.")
        raise RuntimeError(error or "Could not mount the phone. Check KDE Connect and SSHFS.")
    mount = Path(sftp("mountPoint"))
    # KDE Connect can report success before SSHFS is visible to the kernel.
    # Wait only in this one-shot process, never in the desktop event loop.
    deadline = time.monotonic() + 3
    while not mount.is_mount():
        if time.monotonic() >= deadline:
            raise RuntimeError("The phone storage is disconnected. Try again.")
        time.sleep(0.05)
    return camera_folder(mount, sftp("getDirectories") or [mount])


def run(action):
    try:
        device = select_phone()
        if action == "phone-clipboard":
            call(f"{DAEMON}/devices/{device}/clipboard", "device.clipboard", "sendClipboard")
        else:
            os.execlp("dolphin", "dolphin", "--new-window", str(gallery(device)))
    except (GLib.Error, OSError, RuntimeError) as error:
        subprocess.run(["notify-send", "--", "KDE Connect", str(error)], check=False, timeout=4)
        return 1
    return 0
