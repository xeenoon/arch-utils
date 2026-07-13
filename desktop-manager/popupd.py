#!/usr/bin/env python3
"""popupd: one resident daemon hosting every popup window.

Replaces three separate python+GTK daemon processes (launcher, volume,
brightness at ~65MB RSS each) and the per-open python+GTK spawns for
wifi/bluetooth (~250ms cold start each) with a single process and one
GTK main loop. launcher/volume/brightness windows are prebuilt at
startup and toggled by visibility; wifi/bluetooth are built on open and
destroyed on close (they run scans while alive — keeping them resident
would trade battery for nothing).

Command channel: newline-delimited text commands on a FIFO at
$XDG_RUNTIME_DIR/popupd.fifo. popupctl writes to it with a plain shell
redirect (zero forks). The daemon holds the FIFO open O_RDWR, so
writers never block and reads never see EOF.

Commands:
  toggle <popup> | flash <popup> | open <popup> | close <popup>
  close-all | status | quit          (<popup>: launcher volume
                                      brightness wifi bluetooth)

CSS isolation: every popup installs a screen-global CssProvider with
broad selectors (launcher styles `*`, volume styles bare label/button).
Standalone that was fine; in one process they would cross-style each
other. Only one popup is ever visible, so the daemon keeps exactly one
provider installed: the visible popup's, swapped in before show.

Set POPUPD_METRICS=/path to append per-command dispatch timings
(µs, command → handler returned). Zero cost when unset.

Rust-port notes: procedural; one dataclass for construction params; the
name→window table is a plain dict with None for "not built"; every
dispatch is an explicit if/elif chain (match in rust). The FIFO loop is
the only event source besides GTK itself.
"""

import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
from gi.repository import Gdk, Gio, GLib, Gtk, GtkLayerShell  # noqa: E402

RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
FIFO_PATH = f"{RUNTIME_DIR}/popupd.fifo"
PID_FILE = f"{RUNTIME_DIR}/popupd.pid"
ACTIVE_FILE = f"{RUNTIME_DIR}/waybar-popup-active"
LOG_PREFIX = "popupd:"
METRICS_PATH = os.environ.get("POPUPD_METRICS", "")

POPUP_NAMES = ("launcher", "keepass", "volume", "brightness", "wifi",
               "bluetooth", "battery", "power", "sandbox")
PREBUILT = ("launcher", "volume", "brightness", "power")
TRANSIENT = ("wifi", "bluetooth", "battery", "keepass", "sandbox")
ENABLE_WALLPAPER = True
WAYBAR_HEIGHT = 30


@dataclass(frozen=True)
class PopupArgs:
    """Superset of the popups' argparse fields, one concrete type."""
    x: int = None
    y: int = None
    center_bar: bool = True
    flash: bool = False
    daemon: bool = True
    start_hidden: bool = True
    dummy: bool = False
    hosted: bool = True


# name -> Gtk.Window or None (not built). The only mutable module state
# besides the CSS bookkeeping below.
windows = {name: None for name in POPUP_NAMES}
installed_provider = None
fifo_buffer = b""


def log(message: str) -> None:
    print(LOG_PREFIX, message, file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------
# window construction
# ---------------------------------------------------------------------------

def build_window(name: str):
    """Construct a popup window (hidden). Imports lazily so wifi/bt
    module load cost is only paid on first use."""
    args = PopupArgs()
    if name == "launcher":
        import launcher_popup
        win = launcher_popup.LauncherPopup(args)
    elif name == "keepass":
        import keepass_popup
        win = keepass_popup.KeepassPopup(args)
    elif name == "volume":
        import volume_popup
        win = volume_popup.VolumePopup(args)
    elif name == "brightness":
        import brightness_popup
        win = brightness_popup.BrightnessPopup(args)
    elif name == "wifi":
        import wifi_popup
        win = wifi_popup.WifiPopup(args)
    elif name == "bluetooth":
        import bluetooth_popup
        win = bluetooth_popup.BluetoothPopup(args)
    elif name == "battery":
        import battery_popup
        win = battery_popup.BatteryPopup(args)
    elif name == "power":
        import power_popup
        win = power_popup.PowerPopup(args)
    elif name == "sandbox":
        import sandbox_popup
        win = sandbox_popup.SandboxPopup(args)
    else:
        raise ValueError(f"unknown popup: {name}")

    # The constructor installed its screen-global provider; take it back
    # out — install_css() puts it in only while this popup is visible.
    css_uninstall(win.css_provider)
    if name in TRANSIENT:
        win.connect("destroy", on_transient_destroyed, name)
    return win


def ensure_window(name: str):
    if windows[name] is None:
        start = time.monotonic()
        windows[name] = build_window(name)
        log(f"built {name} in {int((time.monotonic() - start) * 1000)}ms")
    return windows[name]


def on_transient_destroyed(_win, name: str) -> None:
    windows[name] = None
    # self-closed (Esc, internal close): release the highlight too
    try:
        with open(ACTIVE_FILE, encoding="utf-8") as fh:
            if fh.read().strip() == name:
                os.remove(ACTIVE_FILE)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# CSS provider swapping
# ---------------------------------------------------------------------------

def css_uninstall(provider) -> None:
    global installed_provider
    Gtk.StyleContext.remove_provider_for_screen(Gdk.Screen.get_default(),
                                                provider)
    if installed_provider is provider:
        installed_provider = None


def install_css(win) -> None:
    global installed_provider
    provider = win.css_provider
    if provider is installed_provider:
        return
    screen = Gdk.Screen.get_default()
    if installed_provider is not None:
        Gtk.StyleContext.remove_provider_for_screen(screen,
                                                    installed_provider)
    Gtk.StyleContext.add_provider_for_screen(
        screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    installed_provider = provider


# ---------------------------------------------------------------------------
# bar + active-popup bookkeeping (same runtime files popupctl used)
# ---------------------------------------------------------------------------

def sway_bar(state: str) -> None:
    subprocess.Popen(["swaymsg", f"bar mainbar hidden_state {state}"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def set_active(name: str) -> None:
    try:
        with open(ACTIVE_FILE, "w", encoding="utf-8") as fh:
            fh.write(name + "\n")
    except OSError:
        pass


def clear_active() -> None:
    try:
        os.remove(ACTIVE_FILE)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# waybar module feed: the six popup-opening modules are custom modules
# reading JSON state files ("exec": "cat ...", "signal": 9). popupd is
# the sensor hub: it writes each module's text + classes and pokes
# waybar with RTMIN+9, which re-runs the tiny cat execs. Class flips
# restyle one widget live — no stylesheet reload, no flicker.
#
# The "active" class (dark pill behind the icon of the open popup)
# follows ACTIVE_FILE, the single source of truth: popupd writes it on
# open, popups clear it when they hide themselves (flash timeouts,
# Esc), and an inotify watch keeps the bar in sync with every path.
# ---------------------------------------------------------------------------

MODULE_NAMES = ("launcher", "keepass", "bluetooth", "wifi", "volume",
                "brightness", "battery", "power", "sandbox")
# literal glyphs (copied from the old waybar config) — codepoint
# escapes already caused one wrong-icon bug
MODULE_ICON = {
    "launcher": "󰍉",
    "keepass": "󰌆",
    "bluetooth": "󰂯",
    "volume": "󰕾",
    "brightness": "󰃠",
    "power": "󰐥",
    "sandbox": "󰆧",
}
BATTERY_ICONS = ["󰁺", "󰁻", "󰁼", "󰁽", "󰁾", "󰁿", "󰂀", "󰂁", "󰂂", "󰁹"]
BATTERY_CHARGING_ICON = "󰂄"
WIFI_ON_ICON = "󰖩"
WIFI_OFF_ICON = "󰖪"
ETHERNET_ICON = "󰈀"
WIFI_WEAK_PERCENT = 40  # below this link quality, class "weak"
SENSOR_INTERVAL_MS = 30000

module_state = {name: ("", []) for name in MODULE_NAMES}
active_monitor = None
active_timer_id = 0
current_active = ""
signal_timer_id = 0


def module_json_path(name: str) -> str:
    return f"{RUNTIME_DIR}/waybar-mod-{name}.json"


def signal_waybar() -> bool:
    global signal_timer_id
    signal_timer_id = 0
    subprocess.Popen(["pkill", "-RTMIN+9", "-x", "waybar"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return GLib.SOURCE_REMOVE


def schedule_waybar_signal() -> None:
    global signal_timer_id
    if signal_timer_id == 0:
        signal_timer_id = GLib.timeout_add(10, signal_waybar)


def write_module(name: str, text: str, classes: list) -> None:
    if current_active == name:
        classes = classes + ["active"]
    if module_state[name] == (text, classes):
        return
    module_state[name] = (text, classes)
    import json
    try:
        with open(module_json_path(name), "w", encoding="utf-8") as fh:
            json.dump({"text": text, "class": classes}, fh)
    except OSError:
        return
    schedule_waybar_signal()


def battery_reading() -> tuple:
    """(text, classes) for the battery module, from sysfs."""
    import battery_popup
    reading = battery_popup.read_battery()
    capacity = reading["capacity"]
    if capacity < 0:
        return ("", [])
    if reading["status"] == "Charging":
        icon = BATTERY_CHARGING_ICON
    else:
        icon = BATTERY_ICONS[min(9, capacity // 10)]
    classes = []
    if capacity <= 30:
        classes.append("low")
    elif capacity <= 60:
        classes.append("medium")
    return (f"{icon} {capacity}%", classes)


def iface_up(device: str) -> bool:
    try:
        with open(f"/sys/class/net/{device}/operstate",
                  encoding="ascii") as fh:
            return fh.read().strip() == "up"
    except OSError:
        return False


def wifi_link_percent(device: str) -> int:
    """Link quality 0-100 from /proc/net/wireless (kernel max is 70)."""
    try:
        with open("/proc/net/wireless", encoding="ascii") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return -1
    for line in lines[2:]:
        parts = line.split()
        if len(parts) >= 3 and parts[0].rstrip(":") == device:
            try:
                link = float(parts[2].rstrip("."))
            except ValueError:
                return -1
            return round(100.0 * link / 70.0)
    return -1


def wifi_reading() -> tuple:
    """(text, classes) for the network module: ethernet beats wifi,
    wifi carries a weak class below WIFI_WEAK_PERCENT link quality."""
    devices = []
    try:
        devices = os.listdir("/sys/class/net")
    except OSError:
        pass
    for device in devices:
        if device.startswith(("en", "eth")) and iface_up(device):
            return (ETHERNET_ICON, [])
    for device in devices:
        if device.startswith("wl") and iface_up(device):
            quality = wifi_link_percent(device)
            if 0 <= quality < WIFI_WEAK_PERCENT:
                return (WIFI_ON_ICON, ["weak"])
            return (WIFI_ON_ICON, [])
    return (WIFI_OFF_ICON, ["disconnected"])


def refresh_sensors() -> bool:
    text, classes = battery_reading()
    write_module("battery", text, classes)
    text, classes = wifi_reading()
    write_module("wifi", text, classes)
    return GLib.SOURCE_CONTINUE


def refresh_all_modules() -> None:
    for name, icon in MODULE_ICON.items():
        write_module(name, icon, [])
    refresh_sensors()


def on_active_changed() -> bool:
    global active_timer_id, current_active
    active_timer_id = 0
    try:
        with open(ACTIVE_FILE, encoding="utf-8") as fh:
            active = fh.read().strip()
    except OSError:
        active = ""
    if active == current_active:
        return GLib.SOURCE_REMOVE
    current_active = active
    # rewrite every module: exactly one gains the active class
    for name in MODULE_NAMES:
        text, classes = module_state[name]
        base = [c for c in classes if c != "active"]
        module_state[name] = ("", None)  # force rewrite
        write_module(name, text, base)
    return GLib.SOURCE_REMOVE


def schedule_active_update(*_args) -> None:
    global active_timer_id
    if active_timer_id == 0:
        active_timer_id = GLib.timeout_add(10, on_active_changed)


def start_module_feed() -> None:
    global active_monitor
    refresh_all_modules()
    GLib.timeout_add(SENSOR_INTERVAL_MS, refresh_sensors)
    gfile = Gio.File.new_for_path(ACTIVE_FILE)
    active_monitor = gfile.monitor(Gio.FileMonitorFlags.NONE, None)
    active_monitor.connect("changed", schedule_active_update)
    schedule_active_update()


# ---------------------------------------------------------------------------
# popup verbs — explicit per-popup dispatch, no duck typing
# ---------------------------------------------------------------------------

def popup_is_visible(name: str) -> bool:
    win = windows[name]
    if win is None:
        return False
    if name == "launcher":
        return bool(win._logical_visible)
    if name in ("volume", "brightness", "power"):
        return bool(win._visible)
    return win.get_visible()


def hide_popup(name: str, hide_bar: bool) -> None:
    """USR2 semantics for prebuilt popups; destroy for transients."""
    win = windows[name]
    if win is None:
        return
    if name == "launcher":
        win.hide_window(hide_bar)
    elif name in ("volume", "brightness", "power"):
        if hide_bar:
            win.hide_popup(hide_bar=True)
        else:
            win.hide_signal()
    else:
        win.close()  # destroy; on_transient_destroyed clears the slot
        if hide_bar:
            sway_bar("hide")


def hide_others(current: str) -> None:
    for name in POPUP_NAMES:
        if name != current:
            hide_popup(name, hide_bar=False)


def sandbox_fullscreen_rect() -> dict | None:
    """Return the host rect occupied by a fullscreen native sandbox."""
    result = subprocess.run(
        ["swaymsg", "-t", "get_tree", "-r"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    try:
        import json
        tree = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None

    pending = [tree]
    while pending:
        node = pending.pop()
        if (node.get("app_id") == "wlroots"
                and node.get("fullscreen_mode", 0) != 0):
            return node.get("rect", {})
        pending.extend(node.get("nodes", ()))
        pending.extend(node.get("floating_nodes", ()))
    return None


def sandbox_fullscreen_present() -> bool:
    return sandbox_fullscreen_rect() is not None


def set_popup_layer(win) -> int | None:
    # Sway renders ordinary TOP layer-shell surfaces below fullscreen clients.
    # There is no layer between fullscreen and waybar's OVERLAY layer. Elevate
    # the popup too, then place its top edge at the bottom of waybar so the two
    # surfaces never overlap and waybar remains visually in front.
    rect = sandbox_fullscreen_rect()
    layer = (GtkLayerShell.Layer.OVERLAY if rect is not None
             else GtkLayerShell.Layer.TOP)
    GtkLayerShell.set_layer(win, layer)
    if rect is None:
        return None
    return int(rect.get("y", 0)) + WAYBAR_HEIGHT


def show_popup(name: str, flash: bool) -> None:
    set_active(name)
    hide_others(name)
    # For transients the bar must be told to show BEFORE the window is
    # built: their bar watch polls from the constructor, and one glimpse of
    # a hidden bar closes the popup. The first build is slow enough (module
    # imports) to mask that race; rebuilds are ~30ms and lose it -- the
    # popup then only ever appears on its first open.
    if name in TRANSIENT:
        sway_bar("show")
    win = ensure_window(name)
    install_css(win)
    overlay_top = set_popup_layer(win)
    if name == "launcher":
        if not popup_is_visible(name):
            win.toggle_visibility()  # shows; owns bar state itself
    elif name in ("volume", "brightness", "power"):
        if flash:
            win.flash_signal()
        elif not popup_is_visible(name):
            win.toggle_signal()  # shows persistent (no flash deadline)
    else:
        win.show_all()
    # Persistent popup classes re-run their own positioning while showing, so
    # apply the fullscreen-safe margin on the following GTK loop iteration.
    if overlay_top is not None:
        GLib.idle_add(
            GtkLayerShell.set_margin,
            win,
            GtkLayerShell.Edge.TOP,
            overlay_top,
        )


def toggle_popup(name: str) -> None:
    if popup_is_visible(name):
        hide_popup(name, hide_bar=True)
        clear_active()
    else:
        show_popup(name, flash=False)


def close_all() -> None:
    for name in POPUP_NAMES:
        hide_popup(name, hide_bar=False)
    clear_active()
    sway_bar("hide")


def report_status() -> None:
    parts = []
    for name in POPUP_NAMES:
        state = "absent"
        if windows[name] is not None:
            state = "visible" if popup_is_visible(name) else "hidden"
        parts.append(f"{name}={state}")
    log("status " + " ".join(parts))


# ---------------------------------------------------------------------------
# command dispatch
# ---------------------------------------------------------------------------

def handle_command(line: str) -> None:
    start = time.monotonic()
    parts = line.split()
    if not parts:
        return
    verb = parts[0]
    name = parts[1] if len(parts) > 1 else ""

    if verb == "blackout":
        if ENABLE_WALLPAPER:
            import ghost_wallpaper
            ghost_wallpaper.set_blackout(name == "on")
        return

    if name and name not in POPUP_NAMES:
        log(f"unknown popup {name!r} in {line!r}")
        return

    if verb == "toggle" and name:
        toggle_popup(name)
    elif verb == "flash" and name in ("volume", "brightness"):
        show_popup(name, flash=True)
    elif verb == "open" and name:
        if not popup_is_visible(name):
            show_popup(name, flash=False)
    elif verb == "close" and name:
        hide_popup(name, hide_bar=True)
        clear_active()
    elif verb == "close-all":
        close_all()
    elif verb == "status":
        report_status()
    elif verb == "quit":
        Gtk.main_quit()
    else:
        log(f"unknown command {line!r}")
        return

    if METRICS_PATH:
        elapsed_us = int((time.monotonic() - start) * 1e6)
        try:
            with open(METRICS_PATH, "a", encoding="ascii") as fh:
                fh.write(f"cmd_{verb}{'_' + name if name else ''}_us "
                         f"{elapsed_us}\n")
        except OSError:
            pass


def on_fifo_readable(fd: int, _condition) -> bool:
    global fifo_buffer
    try:
        chunk = os.read(fd, 4096)
    except BlockingIOError:
        return True
    fifo_buffer += chunk
    while b"\n" in fifo_buffer:
        raw, fifo_buffer = fifo_buffer.split(b"\n", 1)
        line = raw.decode("utf-8", errors="replace").strip()
        if line:
            log(f"cmd: {line}")
            handle_command(line)
    return True


# ---------------------------------------------------------------------------
# startup / teardown
# ---------------------------------------------------------------------------

def other_instance_running() -> bool:
    try:
        with open(PID_FILE, encoding="utf-8") as fh:
            pid = int(fh.read().strip())
    except (OSError, ValueError):
        return False
    if pid == os.getpid():
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def main() -> int:
    if other_instance_running():
        log("another popupd is already running")
        return 1

    try:
        os.mkfifo(FIFO_PATH)
    except FileExistsError:
        pass
    fifo_fd = os.open(FIFO_PATH, os.O_RDWR | os.O_NONBLOCK)
    GLib.io_add_watch(fifo_fd, GLib.PRIORITY_DEFAULT, GLib.IO_IN,
                      on_fifo_readable)

    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM,
                         Gtk.main_quit)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT,
                         Gtk.main_quit)

    for name in PREBUILT:
        ensure_window(name)

    if ENABLE_WALLPAPER:
        import ghost_wallpaper
        ghost_wallpaper.create()
        log("wallpaper up")

    start_module_feed()

    with open(PID_FILE, "w", encoding="utf-8") as fh:
        fh.write(f"{os.getpid()}\n")
    log(f"ready (pid {os.getpid()})")

    try:
        Gtk.main()
    finally:
        try:
            with open(PID_FILE, encoding="utf-8") as fh:
                if fh.read().strip() == str(os.getpid()):
                    os.remove(PID_FILE)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
