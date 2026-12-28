"""Use desktop IDs, including for pins. Never evaluate a saved shell command."""

import os
from pathlib import Path

from gi.repository import Gio, GioUnix, GLib

from .settings import load_pins


def catalog():
    return {
        app.get_id(): app
        for app in sorted(Gio.AppInfo.get_all(), key=lambda app: app.get_display_name().casefold())
        if app.should_show() and app.get_id()
    }


def aliases(app, desktop_id):
    """Names shared by the gallery and launcher, including packaged desktop clients."""
    name = app.get_display_name()
    values = [name, desktop_id.removesuffix(".desktop")]
    if isinstance(app, GioUnix.DesktopAppInfo):
        values.extend([app.get_generic_name(), app.get_startup_wm_class()])
        flatpak = app.get_string("X-Flatpak")
        if flatpak:
            values.extend([flatpak, f"{name} Desktop"])
        executable = os.path.basename(app.get_executable() or "")
        if executable not in {"env", "flatpak", "sh", "bash", "snap"}:
            values.append(executable)
    return tuple(dict.fromkeys(value for value in values if value))


def chromium_executable():
    """Check the opt-in at launch time, even in a long-lived popup daemon."""
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    if (state / "desktop-manager/session-restore.enabled").is_file():
        return str(
            Path(__file__).resolve().parents[1] / "chromium_session/bin/chromium-with-session"
        )
    return "chromium"


def chromium_entry(app):
    executable = chromium_executable()
    if executable == "chromium":
        return app
    # Keep the desktop entry's arguments and field codes intact for GIO.
    # Respect custom launchers that already wrap Chromium themselves.
    first = app.get_executable()
    if not first or Path(first.strip('"')).name != "chromium":
        return app
    entry = GLib.KeyFile()
    entry.load_from_file(app.get_filename(), GLib.KeyFileFlags.KEEP_TRANSLATIONS)
    command = entry.get_string("Desktop Entry", "Exec")
    arguments = command.removeprefix(first)
    if arguments == command or (arguments and not arguments[0].isspace()):
        return app
    entry.set_string("Desktop Entry", "Exec", GLib.shell_quote(executable) + arguments)
    entry.set_boolean("Desktop Entry", "DBusActivatable", False)
    wrapped = GioUnix.DesktopAppInfo.new_from_keyfile(entry)
    if wrapped is None:
        raise RuntimeError("Could not load the Chromium session launcher")
    return wrapped


def launch(app):
    if app.get_id() == "chromium.desktop":
        app = chromium_entry(app)
    if not app.launch([], None):
        raise RuntimeError(f"Could not open {app.get_display_name()}")


def launch_slot(slot):
    apps = catalog()
    pins = load_pins(apps)
    if 1 <= slot <= len(pins) and pins[slot - 1] in apps:
        launch(apps[pins[slot - 1]])
        return True
    return False
