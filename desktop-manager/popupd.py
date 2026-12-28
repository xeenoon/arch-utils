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
                                      brightness wifi bluetooth usb)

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
import threading
import time
import traceback
from dataclasses import dataclass

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
FIFO_PATH = f"{RUNTIME_DIR}/popupd.fifo"
PID_FILE = f"{RUNTIME_DIR}/popupd.pid"
ACTIVE_FILE = f"{RUNTIME_DIR}/waybar-popup-active"
LOG_PREFIX = "popupd:"
METRICS_PATH = os.environ.get("POPUPD_METRICS", "")

POPUP_NAMES = ("launcher", "keepass", "volume", "brightness", "wifi",
               "bluetooth", "usb", "battery", "power", "sandbox",
               "processes", "processes-gpu", "bluetooth-gpu", "overview",
               "tools", "desktop")
PREBUILT = ("launcher", "volume", "brightness", "power", "overview")
# A GPU-rendered popup stands in for the GTK one and shares its tray icon,
# so the "active" highlight has to follow the module it replaces.
WAYBAR_ALIAS = {"processes-gpu": "processes", "bluetooth-gpu": "bluetooth"}
TRANSIENT = ("wifi", "bluetooth", "usb", "battery", "keepass", "sandbox",
             "processes", "processes-gpu", "bluetooth-gpu", "tools")
# Built once and kept. Rebuilding the overview would mean a new GL
# context per open, and the memory behind one is not fully reclaimed — it
# grew by tens of megabytes every time. Showing and hiding one window
# costs nothing, and opens instantly besides. The desktop picker is
# resident for the other reason: it appears while a chord is held, so a
# 30ms rebuild lands exactly where it would be felt.
RESIDENT = ("overview", "desktop")
# Transients that are not *bar* popups: they cover the screen on their
# own layer and must not drag the bar in and out on open/close.
BAR_INDEPENDENT = ("overview",)
ENABLE_WALLPAPER = True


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
    elif name == "usb":
        import usb_popup
        win = usb_popup.UsbPopup(args)
    elif name == "battery":
        import battery_popup
        win = battery_popup.BatteryPopup(args)
    elif name == "power":
        import power_popup
        win = power_popup.PowerPopup(args)
    elif name == "sandbox":
        import sandbox_popup
        win = sandbox_popup.SandboxPopup(args)
    elif name == "processes":
        import processes_popup
        win = processes_popup.ProcessesPopup(args)
    elif name == "bluetooth-gpu":
        import bluetooth_gpu_popup
        win = bluetooth_gpu_popup.BluetoothGpuPopup(args)
    elif name == "processes-gpu":
        # Rendered by libpopupgpu, not GTK; the window object is only a
        # carrier for the destroy signal and the CSS bookkeeping.
        import processes_gpu_popup
        win = processes_gpu_popup.ProcessesGpuPopup(args)
    elif name == "tools":
        import tools_popup
        win = tools_popup.ToolsPopup(args, select_tool)
    elif name == "overview":
        import overview_popup
        win = overview_popup.OverviewPopup(args)
    elif name == "desktop":
        import desktop_popup
        win = desktop_popup.DesktopPopup(args, pick_desktop_target, manage_desktop_target)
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
    log(f"destroyed {name}")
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
    log(f"active <- {name}")
    try:
        with open(ACTIVE_FILE, "w", encoding="utf-8") as fh:
            fh.write(name + "\n")
    except OSError:
        pass


def clear_active() -> None:
    try:
        os.remove(ACTIVE_FILE)
        log("active <- (none)")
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

# Ten local workspace slots replace Waybar's built-in
# sway/workspaces module. waybar cannot filter that module to one band of
# sway's numbering, nor relabel 11 as 1, so the bar is fed from here like
# every other sensor: one module per local slot, hidden when unused.
WORKSPACE_SLOTS = tuple(f"ws{n}" for n in range(1, 11))
MODULE_NAMES = ("launcher", "keepass", "bluetooth", "usb", "wifi", "volume",
                "brightness", "battery", "power", "sandbox", "processes",
                "bluetooth-connected", "usb-connected") + WORKSPACE_SLOTS
# literal glyphs (copied from the old waybar config) — codepoint
# escapes already caused one wrong-icon bug
MODULE_ICON = {
    "launcher": "󰍉",
    "keepass": "󰌆",
    "bluetooth": "󰂯",
    "usb": "󰕓",
    "volume": "󰕾",
    "brightness": "󰃠",
    "power": "󰐥",
    "sandbox": "󰆧",
    "processes": "󰓅",
}
BATTERY_ICONS = ["󰁺", "󰁻", "󰁼", "󰁽", "󰁾", "󰁿", "󰂀", "󰂁", "󰂂", "󰁹"]
BATTERY_CHARGING_ICON = "󰂄"
WIFI_ON_ICON = "󰖩"
WIFI_OFF_ICON = "󰖪"
ETHERNET_ICON = "󰈀"
WIFI_WEAK_PERCENT = 40  # below this link quality, class "weak"
SENSOR_INTERVAL_MS = 30000

module_state = {name: (None, []) for name in MODULE_NAMES}
active_monitor = None
active_timer_id = 0
current_active = ""
TOOL_NAMES = ("keepass", "processes", "usb")
signal_timer_id = 0
confirm_timer_id = 0
# Desktop picker state: None while closed, 0 while open with nothing
# picked, N once desktop N is armed for its tab digit.
desktop_selection = None
desktop_timer_id = 0
# The picker lives for as long as Ctrl+$mod is held. If that release never
# arrives (a dropped binding, a compositor reload under the chord) this is
# what still takes the picker off the screen.
DESKTOP_PICKER_TIMEOUT_MS = 6000
# Long enough to fold one round of sensor writes into a single signal, short
# enough that the bar still feels instant.
SIGNAL_COALESCE_MS = 80


def module_json_path(name: str) -> str:
    return f"{RUNTIME_DIR}/waybar-mod-{name}.json"


def notify_waybar() -> None:
    # Gio reaps short-lived signal helpers even if the desktop then goes idle.
    Gio.Subprocess.new(["pkill", "-RTMIN+9", "-x", "waybar"],
                       Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_SILENCE)


def signal_waybar() -> bool:
    global signal_timer_id, confirm_timer_id
    signal_timer_id = 0
    log("signal waybar")
    notify_waybar()
    # waybar re-runs every signal-9 module's `cat` on each signal, and its
    # custom module drops a refresh while one is already in flight. A burst of
    # signals therefore leaves some modules rendering their previous output --
    # which is how a closed popup keeps its highlighted icon. One delayed
    # confirmation picks up whatever got dropped.
    if confirm_timer_id == 0:
        confirm_timer_id = GLib.timeout_add(250, confirm_waybar_signal)
    return GLib.SOURCE_REMOVE


def confirm_waybar_signal() -> bool:
    global confirm_timer_id
    confirm_timer_id = 0
    notify_waybar()
    return GLib.SOURCE_REMOVE


def schedule_waybar_signal() -> None:
    """Coalesce a burst of module writes into one signal.

    The window was 10ms, which split a single round of sensor updates into
    seven separate signals and made waybar re-read all ~23 modules each time.
    """
    global signal_timer_id
    if signal_timer_id == 0:
        signal_timer_id = GLib.timeout_add(SIGNAL_COALESCE_MS, signal_waybar)


def write_module(name: str, text: str, classes: list) -> None:
    active_target = name.removesuffix("-connected")
    if WAYBAR_ALIAS.get(current_active, current_active) == active_target:
        classes = classes + ["active"]
    if module_state[name] == (text, classes):
        return
    import json
    path = module_json_path(name)
    # waybar re-reads these with `cat` whenever it gets RTMIN+9, and the
    # sensors here write them from their own timers. open(..., "w") truncates
    # before it writes, so a cat landing mid-write reads an empty or partial
    # document; waybar parses these as JSON, discards what it cannot read and
    # keeps rendering the PREVIOUS state. That is how a closed popup leaves
    # its tray icon highlighted. Rename a complete file into place instead, so
    # a reader only ever sees the old document or the new one.
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"text": text, "class": classes}, fh)
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return
    # Recorded only once the file really holds it: updating the cache before
    # the write meant a failed write desynced them permanently, and every
    # later call returned early on the match without ever fixing the file.
    module_state[name] = (text, classes)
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


# Peripheral probing runs off the GTK thread. Only publish from the main loop.
peripheral_refresh_running = False


def publish_peripherals(bluetooth: bool, usb: bool) -> bool:
    global peripheral_refresh_running
    for name, connected in (("bluetooth", bluetooth), ("usb", usb)):
        write_module(name + "-connected", MODULE_ICON[name] if connected else "", [])
    peripheral_refresh_running = False
    return GLib.SOURCE_REMOVE


def refresh_peripherals() -> bool:
    global peripheral_refresh_running
    if not peripheral_refresh_running:
        peripheral_refresh_running = True

        def probe():
            from waybar_devices import bluetooth_connected, external_usb_connected
            try:
                bluetooth, usb = bluetooth_connected(), external_usb_connected()
            except Exception as exc:
                log(f"peripheral probe failed: {exc}")
                bluetooth, usb = False, False
            GLib.idle_add(publish_peripherals, bluetooth, usb)

        threading.Thread(target=probe, daemon=True).start()
    return GLib.SOURCE_CONTINUE


def refresh_workspaces() -> bool:
    """Publish the current desktop's workspaces to the bar, as local
    numbers. The selection rules live in desktops.bar_slots()."""
    import desktops

    entries = workspace_entries()
    if not entries:
        # A transient IPC failure is not a signal to clear the whole bar.
        return GLib.SOURCE_REMOVE

    # bar_slots also reports whether the ytmcli workspace exists; the bar
    # deliberately does not show it (it is a background player, not a
    # place you switch to), so that half of the answer is dropped here.
    slots, _ytmcli = desktops.bar_slots(entries, len(WORKSPACE_SLOTS))
    for name, slot in zip(WORKSPACE_SLOTS, slots):
        if slot is None:
            write_module(name, "", [])       # empty text hides the module
        else:
            write_module(name, str(slot[0]), slot[1])
    return GLib.SOURCE_REMOVE


def workspace_entries() -> list:
    """Current sway workspace payload, normalised for picker commands."""
    import json

    import workspace_shots
    raw = workspace_shots.sway("-t", "get_workspaces", "-r")
    try:
        entries = json.loads(raw) if raw else []
    except ValueError:
        return []
    return entries if isinstance(entries, list) else []


# ---------------------------------------------------------------------------
# desktop picker
#
# Holding Ctrl+$mod opens it, a digit picks the desktop, a second digit
# picks that desktop's tab, and letting either modifier go closes it —
# committing whatever was picked. Every one of those keys is an ordinary
# sway binding in the default mode, and the popup itself never takes the
# keyboard, so nothing here can take the session hostage: $mod+Return
# still opens a terminal while the picker is up, and the picker is gone
# on the release binding, the popup's own close, or the timeout below,
# whichever lands first.
# ---------------------------------------------------------------------------

def desktop_state() -> tuple:
    """(groups, focused desktop, focused local) from one sway query."""
    import desktops
    entries = workspace_entries()
    focused = next((e.get("num") for e in entries
                    if isinstance(e, dict) and e.get("focused")
                    and isinstance(e.get("num"), int) and e["num"] >= 1), 1)
    groups = desktops.desktop_groups(entries, desktops.load())
    return groups, desktops.desktop_of(focused), desktops.local_of(focused)


def arm_desktop_timeout() -> None:
    global desktop_timer_id
    cancel_desktop_timeout()
    desktop_timer_id = GLib.timeout_add(DESKTOP_PICKER_TIMEOUT_MS,
                                        on_desktop_timeout)


def cancel_desktop_timeout() -> None:
    global desktop_timer_id
    if desktop_timer_id:
        GLib.source_remove(desktop_timer_id)
        desktop_timer_id = 0


def on_desktop_timeout() -> bool:
    global desktop_timer_id
    desktop_timer_id = 0
    log("desktop picker: no release seen, closing")
    close_desktop_picker()
    return GLib.SOURCE_REMOVE


def forget_desktop_picker() -> None:
    """Drop the picker's state without touching windows — called from
    hide_popup so any other route that hides the window (another popup
    opening, close-all) leaves nothing armed behind it."""
    global desktop_selection
    desktop_selection = None
    cancel_desktop_timeout()


def close_desktop_picker() -> None:
    if desktop_selection is None:
        return
    hide_popup("desktop", hide_bar=True)   # clears the state via forget_*
    clear_active()
    sway_bar("hide")


def set_desktop_picker(selected: int = 0) -> None:
    """Show every desktop, with `selected` armed for its tab digit."""
    global desktop_selection
    groups, here, local = desktop_state()
    if selected and selected not in {desktop for desktop, _locals in groups}:
        return   # no such desktop: leave the picker exactly as it was
    desktop_selection = selected
    arm_desktop_timeout()
    set_active("desktop")
    hide_others("desktop")
    sway_bar("show")
    try:
        win = ensure_window("desktop")
        install_css(win)
        win.update(groups, here, local, selected)
        win.show_all()
    except Exception:
        # Same unwind as show_popup: a popup that never appears can never
        # close itself, so nothing would hand the bar or the highlight back.
        log(f"desktop picker failed:\n{traceback.format_exc().rstrip()}")
        windows["desktop"] = None
        forget_desktop_picker()
        clear_active()
        sway_bar("hide")


def desktop_key(n: int) -> None:
    """A digit pressed while Ctrl+$mod is held."""
    if desktop_selection is None:
        # The picker is not up: its open or release binding was missed, or
        # the chord was pressed digit-first. Do the plain thing rather than
        # nothing — the key still means "go to desktop n".
        jump_to_desktop(n)
        return
    if not desktop_selection:
        set_desktop_picker(n)
        return
    select_desktop_tab(n)


def desktop_release() -> None:
    """Ctrl or $mod came back up: commit the armed desktop and close."""
    if desktop_selection is None:
        return
    target = desktop_selection
    close_desktop_picker()
    if target:
        jump_to_desktop(target)


def go_to_workspace(num: int) -> None:
    subprocess.Popen(["swaymsg", "workspace", "number", str(num)],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def jump_to_desktop(desktop: int) -> None:
    """Land on a desktop's on-screen workspace, else its lowest slot."""
    import desktops
    mine = [e.get("num") for e in workspace_entries()
            if isinstance(e, dict) and isinstance(e.get("num"), int)
            and e["num"] >= 1 and desktops.desktop_of(e["num"]) == desktop]
    visible = [e.get("num") for e in workspace_entries()
               if isinstance(e, dict) and e.get("visible")
               and isinstance(e.get("num"), int)
               and desktops.desktop_of(e["num"]) == desktop]
    target = visible[0] if visible else (min(mine) if mine
                                         else desktops.sway_num(desktop, 1))
    go_to_workspace(target)


def select_desktop_tab(local: int) -> None:
    """Complete the picker by switching to a local slot in its desktop."""
    import desktops
    desktop = desktop_selection
    if not desktop or not 1 <= local <= desktops.BAND:
        return
    close_desktop_picker()
    # An empty slot is a real destination, exactly as $mod+N is on the
    # desktop you are standing on: sway makes the workspace on arrival.
    go_to_workspace(desktops.sway_num(desktop, local))


def pick_desktop_target(desktop: int, local) -> None:
    """A click in the picker: the badge jumps to the desktop, a chip to
    one of its tabs."""
    import desktops
    close_desktop_picker()
    if local is None:
        jump_to_desktop(desktop)
    else:
        go_to_workspace(desktops.sway_num(desktop, local))


def manage_desktop_target(desktop: int, local) -> None:
    # Disarm before handing keyboard focus to the overview. Releasing
    # the picker's chord must never commit a switch behind a review.
    close_desktop_picker()
    show_popup("overview", flash=False)
    overview = windows["overview"]
    if overview is not None:
        overview.review_target(desktop, local)


def cancel_desktop_picker() -> None:
    close_desktop_picker()


def refresh_all_modules() -> None:
    for name, icon in MODULE_ICON.items():
        write_module(name, icon, [])
    refresh_sensors()
    refresh_workspaces()
    publish_peripherals(False, False)
    refresh_peripherals()


def select_tool(name: str) -> None:
    if name not in TOOL_NAMES:
        return
    show_popup(name, flash=False)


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
    log(f"active changed: {current_active!r} -> {active!r}")
    current_active = active
    # rewrite every module: exactly one gains the active class
    for name in MODULE_NAMES:
        text, classes = module_state[name]
        was_active = "active" in (classes or [])
        # `or []` guards the forced ("", None) state a failed write leaves.
        base = [c for c in (classes or []) if c != "active"]
        module_state[name] = ("", None)  # force rewrite
        write_module(name, text, base)
        now_active = "active" in (module_state[name][1] or [])
        if was_active != now_active:
            log(f"module {name}: active={now_active}")
    return GLib.SOURCE_REMOVE


def schedule_active_update(*_args) -> None:
    global active_timer_id
    if active_timer_id == 0:
        active_timer_id = GLib.timeout_add(10, on_active_changed)


def start_module_feed() -> None:
    global active_monitor
    refresh_all_modules()
    GLib.timeout_add(SENSOR_INTERVAL_MS, refresh_sensors)
    GLib.timeout_add(2000, refresh_peripherals)
    gfile = Gio.File.new_for_path(ACTIVE_FILE)
    active_monitor = gfile.monitor(Gio.FileMonitorFlags.NONE, None)
    active_monitor.connect("changed", schedule_active_update)
    schedule_active_update()


# ---------------------------------------------------------------------------
# workspace previews: the overview ($mod+Tab) shows every workspace at
# once, but sway only renders the visible one, so there is nothing to
# screenshot on the workspaces you are not looking at. popupd keeps a
# thumbnail of each workspace recaptured while it is on screen; by the
# time you switch away, the cache already holds its last frame.
#
# It lives here because popupd is the one resident process that already
# knows when a popup is covering the screen (a shot taken then would
# have the popup baked into it).
# ---------------------------------------------------------------------------

def on_workspace_event(event: dict) -> None:
    """Route the preview watcher's events without querying Sway for each window."""
    # Only workspace changes affect the numbered slots. Window events carry
    # a container instead of a workspace and can change wallpaper visibility.
    if "container" not in event:
        GLib.idle_add(refresh_workspaces)
    if ENABLE_WALLPAPER:
        import ghost_wallpaper
        GLib.idle_add(ghost_wallpaper.schedule_recompute)


def warm_gl() -> None:
    """Compile the overview's shaders once, at startup.

    They cost ~47ms the first time and ~2ms every time after — the driver
    caches them — but that first time would otherwise land on the first
    $mod+Tab of the session, in the middle of its zoom-out. Paying it here
    costs nothing anyone is waiting on.
    """
    try:
        import sphere_gl
        window = Gtk.Window()
        area = Gtk.GLArea()
        window.add(area)
        window.realize()
        area.realize()
        area.make_current()
        if area.get_error() is None:
            sphere_gl.SphereRenderer()
            log("overview shaders warm")
        window.destroy()
    except Exception as exc:
        log(f"overview shader warm-up skipped: {exc}")


def on_workspace_captured(workspace) -> None:
    """A new screenshot exists; decode it now, on the watcher's thread,
    so the overview does not have to when it opens."""
    try:
        import overview_popup
        overview_popup.precache_shot(workspace)
    except Exception as exc:
        log(f"shot pre-decode skipped: {exc}")


def start_shot_watcher():
    try:
        import workspace_shots
        watcher = workspace_shots.ShotWatcher(
            on_event=on_workspace_event, on_captured=on_workspace_captured)
        watcher.start()
        log("workspace previews watching")
        return watcher
    except Exception as exc:  # no sway, no grim — the overview degrades
        log(f"workspace previews unavailable: {exc}")
        return None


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
    if name == "desktop":
        # Whoever hid the picker — a release, another popup, close-all —
        # nothing may stay armed waiting for a digit that now goes nowhere.
        forget_desktop_picker()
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
    elif name in RESIDENT:
        win.hide()
    else:
        win.close()  # destroy; on_transient_destroyed clears the slot
        if hide_bar and name not in BAR_INDEPENDENT:
            sway_bar("hide")


def hide_others(current: str) -> None:
    for name in POPUP_NAMES:
        if name != current:
            hide_popup(name, hide_bar=False)


def show_popup(name: str, flash: bool) -> None:
    set_active(name)
    hide_others(name)
    # For transients the bar must be told to show BEFORE the window is
    # built: their bar watch polls from the constructor, and one glimpse of
    # a hidden bar closes the popup. The first build is slow enough (module
    # imports) to mask that race; rebuilds are ~30ms and lose it -- the
    # popup then only ever appears on its first open.
    showed_bar = name in TRANSIENT and name not in BAR_INDEPENDENT
    if showed_bar:
        sway_bar("show")
    # The highlight is already claimed above, and nothing below can hand it
    # back on its own: a popup that never appears is never closed, so the
    # destroy hook that normally releases it never runs and the module stays
    # lit with no way to toggle it off. Unwind it here instead. (A missing
    # gpu/libpopupgpu.so stranded the bluetooth icon exactly this way.)
    try:
        win = ensure_window(name)
        install_css(win)
        if name == "launcher":
            if not popup_is_visible(name):
                win.toggle_visibility()  # shows; owns bar state itself
        elif name in ("volume", "brightness", "power"):
            if flash:
                win.flash_signal()
            elif not popup_is_visible(name):
                win.toggle_signal()  # shows persistent (no flash deadline)
        elif name in RESIDENT:
            win.reopen()          # fresh workspaces, wheel back at the start
            win.show_all()
        else:
            win.show_all()
    except Exception:
        log(f"show {name} failed:\n{traceback.format_exc().rstrip()}")
        windows[name] = None
        clear_active()
        if showed_bar:
            sway_bar("hide")


def toggle_popup(name: str) -> None:
    log(f"toggle {name}: visible={popup_is_visible(name)} "
        f"built={windows[name] is not None}")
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

    if verb == "desktop-picker":
        set_desktop_picker()
        return
    # One verb for every digit of the chord: which stage it lands on is
    # the picker's business, not the keybinding's.
    if verb in ("desktop-key", "desktop-select", "desktop-tab") and name.isdigit():
        desktop_key(int(name))
        return
    if verb == "desktop-release":
        desktop_release()
        return
    if verb == "desktop-cancel":
        cancel_desktop_picker()
        return

    if verb == "blackout":
        if ENABLE_WALLPAPER:
            import ghost_wallpaper
            ghost_wallpaper.set_blackout(name == "on")
        return

    if name and name not in POPUP_NAMES:
        log(f"unknown popup {name!r} in {line!r}")
        return

    if verb == "tool" and not name:
        toggle_popup(current_active if current_active in TOOL_NAMES else "tools")
    elif verb == "select-tool" and name:
        select_tool(name)
    elif verb == "toggle" and name:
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

def live_popupd_pids() -> list:
    """Every running popupd except this one, found by what it is rather
    than by what the pid file claims.

    The pid file alone is not enough: this repo is also reachable through
    a stable symlink, so the same program can be started as
    `.../current/popupd.py` and as `.../repos/desktop-manager/popupd.py`
    and each looks like a different command. Two daemons then share one
    command FIFO and race for every message — half the keypresses go to
    the wrong one, which looks exactly like a popup that only sometimes
    works.
    """
    found = []
    mine = os.getpid()
    try:
        entries = os.listdir("/proc")
    except OSError:
        return found
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid == mine:
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                cmdline = fh.read().split(b"\0")
        except OSError:
            continue
        if any(part.endswith(b"popupd.py") for part in cmdline):
            found.append(pid)
    return found


def other_instance_running() -> bool:
    for pid in live_popupd_pids():
        log(f"another popupd is already running (pid {pid})")
        return True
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

    shot_watcher = start_shot_watcher()
    if ENABLE_WALLPAPER:
        import ghost_wallpaper
        ghost_wallpaper.create(watch_events=shot_watcher is None)
        log("wallpaper up")

    start_module_feed()
    GLib.idle_add(lambda: (warm_gl(), GLib.SOURCE_REMOVE)[-1])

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
