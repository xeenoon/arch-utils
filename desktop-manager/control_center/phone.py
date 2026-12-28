"""One-shot KDE Connect actions. Keep network work out of GTK and popupd."""

import os
import subprocess
import time
from pathlib import Path

from gi.repository import Gio, GLib

from .settings import ROOT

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


def select_device(kind):
    online = call(DAEMON, "daemon", "devices", GLib.Variant("(bb)", (True, True)))
    return choose_device(kind, online)


def choose_device(kind, online):
    preference = ROOT / f"{kind}-id"
    if preference.exists():
        device = preference.read_text().strip()
        if device not in online:
            raise RuntimeError(f"Your {kind} is offline. Open KDE Connect on the same Wi-Fi.")
        return device
    # Keep the single-phone setup convenient without ever selecting a pinned tablet.
    if kind == "phone" and len(online) == 1 and not (ROOT / "tablet-id").exists():
        return online[0]
    raise RuntimeError(f"Set the KDE Connect ID for your {kind} in {preference}.")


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


def gallery(device, kind="phone"):
    def sftp(method):
        return call(f"{DAEMON}/devices/{device}/sftp", "device.sftp", method)

    # KDE Connect can report success before SSHFS is visible to the kernel.
    # A stale mount after a network change can also fail during that window.
    for attempt in range(2):
        if not sftp("isMounted") and not sftp("mountAndWait"):
            error = sftp("getMountError")
            if "permission" in error.casefold():
                raise RuntimeError(f"On the {kind}, open KDE Connect and allow Filesystem access.")
            raise RuntimeError(error or f"Could not mount the {kind}. Check KDE Connect and SSHFS.")
        mount = Path(sftp("mountPoint"))
        deadline = time.monotonic() + 3
        while not mount.is_mount():
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        else:
            return camera_folder(mount, sftp("getDirectories") or [mount])
        if attempt or sftp("isMounted"):
            break
    raise RuntimeError(f"The {kind} storage is disconnected. Try again.")


def run(action):
    try:
        kind, _, operation = action.partition("-")
        if not operation:
            # Photos are already synced by Win+V. An offline KDE Connect device
            # should not prevent showing cached photos or the setup guidance.
            from clipboard.clipboard_popup import ensure_daemon, request_command

            if ensure_daemon() or request_command(f"device {kind}") != (0, "panel"):
                raise RuntimeError(
                    "Device panel unavailable. Restart the clipboard daemon or sign in again."
                )
            return 0
        device = select_device(kind)
        if operation == "clipboard":
            call(
                f"{DAEMON}/devices/{device}/clipboard",
                "device.clipboard",
                "sendClipboard",
            )
        else:
            os.execlp("dolphin", "dolphin", "--new-window", str(gallery(device, kind)))
    except (GLib.Error, OSError, RuntimeError) as error:
        subprocess.run(["notify-send", "--", "KDE Connect", str(error)], check=False, timeout=4)
        return 1
    return 0
