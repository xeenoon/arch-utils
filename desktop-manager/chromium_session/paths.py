"""Filesystem locations with deliberately private defaults."""

from __future__ import annotations

import os
from pathlib import Path


def state_dir() -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    return base / "wifi-popup" / "chromium"


def runtime_dir() -> Path:
    override = os.environ.get("WIFI_POPUP_CHROMIUM_RUNTIME_DIR")
    if override:
        return Path(override)
    base = Path(os.environ.get("XDG_RUNTIME_DIR", f"/tmp/wifi-popup-{os.getuid()}"))
    return base / "wifi-popup-chromium"


def socket_path() -> Path:
    override = os.environ.get("WIFI_POPUP_CHROMIUM_SOCKET")
    return Path(override) if override else runtime_dir() / "broker.sock"


def ensure_private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path
