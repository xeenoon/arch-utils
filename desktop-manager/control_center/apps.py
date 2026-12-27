"""Use desktop IDs, including for pins. Never evaluate a saved shell command."""

import os
import subprocess
from pathlib import Path

from gi.repository import Gio

from .settings import load_pins


def catalog():
    return {
        app.get_id(): app
        for app in sorted(Gio.AppInfo.get_all(), key=lambda app: app.get_display_name().casefold())
        if app.should_show() and app.get_id()
    }


def launch(app):
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    if (
        app.get_id() == "chromium.desktop"
        and (state / "desktop-manager/session-restore.enabled").exists()
    ):
        wrapper = Path(__file__).resolve().parents[1] / "chromium_session/bin/chromium-with-session"
        subprocess.Popen([wrapper], start_new_session=True)
    else:
        app.launch([], None)


def launch_slot(slot):
    apps = catalog()
    pins = load_pins(apps)
    if 1 <= slot <= len(pins) and pins[slot - 1] in apps:
        launch(apps[pins[slot - 1]])
        return True
    return False
