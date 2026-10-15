#!/usr/bin/env python3
import argparse
import json
import math
import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
gi.require_version("Pango", "1.0")

from gi.repository import Gdk, GLib, Gtk, GtkLayerShell, Pango

from popup_theme import BAR_HEIGHT, BAR_OVERLAP, JOIN_MASK_HEIGHT, center_popup, draw_attached_shell, themed_css


VISIBLE_ROWS = 5
PANEL_LIST_ROWS = 3     # rows kept visible while the credential panel is open
ROW_HEIGHT = 44
ROW_SPACING = 6
BODY_WIDTH = 310
BODY_HEIGHT_PAD = 12 + JOIN_MASK_HEIGHT
SIDE_INSET = 24         # width of the shoulder tab on each side of the main body
OUTER_R = 15            # rounded outer corner radius of the shoulder tabs
BOTTOM_R = OUTER_R / 2  # sharper radius for the main body's bottom corners
FILLET_R = 10           # inward-angling concave fillet where shoulder meets body
WINDOW_WIDTH = BODY_WIDTH + SIDE_INSET * 2
WINDOW_HEIGHT = (
    VISIBLE_ROWS * ROW_HEIGHT
    + (VISIBLE_ROWS - 1) * ROW_SPACING
    + BODY_HEIGHT_PAD
)
# Initial (collapsed) size — the window opens at one-row height so the first
# rendered frame matches its final size while data loads. Growing to the
# actual count via resize_to_rows is much less jarring than showing at full
# height and shrinking.
MIN_WINDOW_HEIGHT = ROW_HEIGHT + BODY_HEIGHT_PAD
MAX_LIST_HEIGHT = VISIBLE_ROWS * ROW_HEIGHT + (VISIBLE_ROWS - 1) * ROW_SPACING
BAR_ID = "mainbar"
ACTIVE_FILE = f"{os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')}/waybar-popup-active"
POPUP_NAME = "wifi"


class ScanCancelled(Exception):
    pass


@dataclass
class Network:
    ssid: str
    strength: int
    secure: bool
    connected: bool
    bars: str
    device: str | None = None
    enterprise: bool = False


DUMMY_NETWORKS = [
    Network("HomeNet-5G", 91, True, True, "󰤨"),
    Network("Campus eduroam", 84, True, False, "󰤥", enterprise=True),
    Network("Phone Hotspot", 78, True, False, "󰤥"),
    Network("Apartment Mesh", 72, True, False, "󰤢"),
    Network("Office-Secure", 64, True, False, "󰤢", enterprise=True),
    Network("Cafe Downstairs", 58, False, False, "󰤟"),
    Network("Neighbor-2.4G", 41, True, False, "󰤯"),
    Network("Printer Setup", 33, False, False, "󰤯"),
    Network("IoT Closet", 18, True, False, "󰤯"),
]


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dummy", action="store_true")
    parser.add_argument("--x", type=int)
    parser.add_argument("--y", type=int)
    parser.add_argument("--center-bar", action="store_true")
    parser.add_argument("--hosted", action="store_true",
                        help="Window is hosted by popupd; never quit the GTK main loop.")
    return parser.parse_args()


def current_pointer_position():
    display = Gdk.Display.get_default()
    if not display:
        return (0, 0)
    seat = display.get_default_seat()
    if not seat:
        return (0, 0)
    pointer = seat.get_pointer()
    if not pointer:
        return (0, 0)
    screen, x, y = pointer.get_position()
    return (x, y)


def nmcli_escape_decode(value: str) -> str:
    out = []
    i = 0
    while i < len(value):
        if value[i] == "\\" and i + 1 < len(value):
            out.append(value[i + 1])
            i += 2
        else:
            out.append(value[i])
            i += 1
    return "".join(out)


def split_nmcli_line(line: str):
    fields = []
    current = []
    escaped = False
    for ch in line:
        if escaped:
            current.append(ch)
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if ch == ":":
            fields.append("".join(current))
            current = []
            continue
        current.append(ch)
    fields.append("".join(current))
    return [nmcli_escape_decode(f) for f in fields]


def strength_icon(strength: int) -> str:
    if strength >= 80:
        return "󰤨"
    if strength >= 60:
        return "󰤥"
    if strength >= 40:
        return "󰤢"
    if strength >= 20:
        return "󰤟"
    return "󰤯"


def load_nmcli_networks(
    force_rescan=False,
    process_callback=None,
    is_cancelled=None,
):
    cmd = [
        "nmcli",
        "-t",
        "--escape",
        "yes",
        "-f",
        "IN-USE,SSID,SIGNAL,SECURITY,DEVICE",
        "device",
        "wifi",
        "list",
        "--rescan",
        "yes" if force_rescan else "no",
    ]

    def run_scan_command():
        if is_cancelled is not None and is_cancelled():
            raise ScanCancelled
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        if process_callback is not None:
            process_callback(process)
        try:
            stdout, stderr = process.communicate()
        finally:
            if process_callback is not None:
                process_callback(None)
        if is_cancelled is not None and is_cancelled():
            raise ScanCancelled
        return subprocess.CompletedProcess(
            cmd,
            process.returncode,
            stdout,
            stderr,
        )

    result = run_scan_command()
    if force_rescan and (result.returncode != 0 or not result.stdout.strip()):
        # A forced scan can be rejected while NetworkManager is already
        # scanning. Its cached AP list is still useful and includes the active
        # connection, so retry without requesting another scan.
        cmd[-1] = "no"
        result = run_scan_command()
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "nmcli scan failed")

    networks_by_key = {}
    for raw in result.stdout.splitlines():
        if not raw.strip():
            continue
        parts = split_nmcli_line(raw)
        if len(parts) < 5:
            continue
        in_use, ssid, signal, security, device = parts[:5]
        ssid = ssid.strip() or "<hidden>"
        key = (ssid, security)
        try:
            strength = int(signal or "0")
        except ValueError:
            strength = 0
        security_norm = security.strip()
        candidate = Network(
            ssid=ssid,
            strength=strength,
            secure=bool(security_norm and security_norm != "--"),
            connected=in_use.strip() == "*",
            bars=strength_icon(strength),
            device=device.strip() or None,
            # WPA/WPA2/WPA3-Enterprise advertise 802.1X in the security
            # field and need an identity (username) on top of a password.
            enterprise="802.1X" in security_norm.upper(),
        )
        current = networks_by_key.get(key)
        if current is None or candidate.connected or (
            not current.connected and candidate.strength > current.strength
        ):
            networks_by_key[key] = candidate
    networks = list(networks_by_key.values())
    networks.sort(key=lambda n: (not n.connected, -n.strength, n.ssid.lower()))
    return networks


def connection_is_secured(name: str) -> bool:
    """Whether a saved connection profile requires a password/identity.

    An open network has no ``802-11-wireless-security`` section at all, so
    querying its key-mgmt property comes back empty."""
    result = subprocess.run(
        ["nmcli", "-g", "802-11-wireless-security.key-mgmt", "connection", "show", "id", name],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0 and bool(result.stdout.strip())


def ensure_autoconnect(name: str):
    """Arm or disarm auto-reconnect for a saved profile based on its security.

    For secured networks, ``autoconnect-retries 0`` means retry forever
    instead of giving up after a few attempts (the cause of a known network
    sitting there showing only a reconnect prompt), and ``autoconnect yes``
    re-arms a profile whose auto-connect NetworkManager had switched off
    after a failed attempt.

    Open (passwordless) networks are the opposite: anyone can stand up an AP
    with the same SSID and no auth, so we never let one rejoin hands-off —
    autoconnect is forced off and joining always requires an explicit click."""
    if not connection_is_secured(name):
        subprocess.run(
            ["nmcli", "connection", "modify", "id", name, "connection.autoconnect", "no"],
            capture_output=True,
            text=True,
            check=False,
        )
        return
    subprocess.run(
        [
            "nmcli", "connection", "modify", "id", name,
            "connection.autoconnect", "yes",
            "connection.autoconnect-retries", "0",
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def reenable_saved_autoconnect():
    """Sync auto-connect on every saved Wi-Fi profile at startup.

    Machines "forget" to reconnect when NetworkManager has disabled
    auto-connect on a saved network (e.g. after an earlier auth failure or a
    manual disconnect). Walk the saved connections and let ensure_autoconnect
    turn auto-connect back on for secured profiles (so recognised networks
    join automatically again) and force it off for open ones (so a
    passwordless network never rejoins silently), regardless of its current
    state."""
    result = subprocess.run(
        ["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return
    for raw in result.stdout.splitlines():
        if not raw.strip():
            continue
        parts = split_nmcli_line(raw)
        if len(parts) < 2:
            continue
        name, ctype = parts[0], parts[1]
        if "wireless" not in ctype:
            continue
        ensure_autoconnect(name)


def run_connect_enterprise(ssid: str, username: str, password: str | None,
                           device: str | None = None):
    """Connect to a WPA-Enterprise (802.1X) network.

    ``nmcli device wifi connect`` can only carry a PSK, so it cannot join a
    network that needs a username. Build/refresh a wpa-eap profile
    (PEAP/MSCHAPv2, the near-universal default) with the identity and bring it
    up. An existing profile of the same name is deleted first so freshly typed
    credentials always win."""
    con_name = ssid
    subprocess.run(
        ["nmcli", "connection", "delete", "id", con_name],
        capture_output=True,
        text=True,
        check=False,
    )
    add = [
        "nmcli", "connection", "add", "type", "wifi",
        "con-name", con_name, "ssid", ssid,
        "connection.autoconnect", "yes",
        "connection.autoconnect-retries", "0",
        "wifi-sec.key-mgmt", "wpa-eap",
        "802-1x.eap", "peap",
        "802-1x.phase2-auth", "mschapv2",
        "802-1x.identity", username,
    ]
    if password:
        add.extend(["802-1x.password", password])
    if device:
        add.extend(["ifname", device])
    result = subprocess.run(add, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return result
    return subprocess.run(
        ["nmcli", "connection", "up", "id", con_name],
        capture_output=True,
        text=True,
        check=False,
    )


def replace_saved_psk(ssid: str, password: str):
    """Put a freshly typed password on a saved profile and bring it up.

    `nmcli device wifi connect` reuses a saved profile's stale password
    rather than updating it, so a new one has to be written explicitly or the
    join keeps failing no matter what is typed. Deleting the profile and
    letting NetworkManager recreate it is the obvious way to do that, and it
    is why this used to lose networks: the delete lands before the join, so a
    join that then fails leaves nothing at all behind, and the network is
    forgotten along with its priority, its retry count and any static
    addressing. That is not a rare path — wpa_supplicant reports a 4-way
    handshake timeout as WRONG_KEY, so an AP that merely stalls asks for a
    password that was correct all along, and the retype is what destroys it.

    Overwriting the secret in place keeps the profile whichever way the join
    goes. It also keeps the security NetworkManager detected when the profile
    was first created — WPA2 against WPA3/SAE — which a hand-built
    replacement profile would have to guess at."""
    modify = subprocess.run(
        ["nmcli", "connection", "modify", "id", ssid, "wifi-sec.psk", password],
        capture_output=True,
        text=True,
        check=False,
    )
    if modify.returncode != 0:
        # Nothing was changed, so the profile is still there to try again.
        return modify
    return subprocess.run(
        ["nmcli", "connection", "up", "id", ssid],
        capture_output=True,
        text=True,
        check=False,
    )


def run_connect(ssid: str, password: str | None, username: str | None = None,
                device: str | None = None):
    if username:
        return run_connect_enterprise(ssid, username, password, device)
    if password and connection_is_secured(ssid):
        result = replace_saved_psk(ssid, password)
    else:
        if password:
            # Either nothing is saved under this name, or what is saved
            # carries no secret — an open network's profile, which
            # `device wifi connect` would reuse as-is and fail on. Neither
            # holds anything worth keeping, so clear the way and let
            # NetworkManager build a profile around the security it detects
            # on the air.
            subprocess.run(
                ["nmcli", "connection", "delete", "id", ssid],
                capture_output=True,
                text=True,
                check=False,
            )
        cmd = ["nmcli", "device", "wifi", "connect", ssid]
        if password:
            cmd.extend(["password", password])
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    # Whether or not the join worked: `nmcli device wifi connect` commits the
    # profile before it activates (connection-add-activate), so a failed join
    # still leaves one saved — and NetworkManager defaults it to autoconnect
    # yes. On an open network that is a profile armed to rejoin silently,
    # which is precisely what must be disarmed.
    ensure_autoconnect(ssid)
    return result


def run_disconnect(device: str):
    return subprocess.run(
        ["nmcli", "device", "disconnect", device],
        capture_output=True,
        text=True,
        check=False,
    )


def get_focused_output_rect():
    result = subprocess.run(
        ["swaymsg", "-t", "get_outputs"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    try:
        outputs = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    for output in outputs:
        if output.get("focused"):
            rect = output.get("rect") or {}
            return rect.get("x", 0), rect.get("y", 0), rect.get("width", 0), rect.get("height", 0)
    return None


def bar_is_visible():
    waybar = subprocess.run(
        ["pgrep", "-x", "waybar"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if waybar.returncode != 0:
        return False
    result = subprocess.run(
        ["swaymsg", "-t", "get_bar_config", BAR_ID],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return True
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return True
    return payload.get("hidden_state") == "show" or payload.get("mode") == "dock"


class WifiPopup(Gtk.Window):
    def __init__(self, args):
        super().__init__(title="Wi-Fi")
        self.args = args
        self._hosted = bool(args.hosted)
        self._closing = False
        self._scan_process = None
        self._scan_process_lock = threading.Lock()
        self._refresh_lock = threading.Lock()
        self._refresh_in_progress = False
        self._refresh_pending = False
        self._refresh_pending_force = False
        self._password_entry_active = False
        self._busy_networks = {}
        self._known_networks = set()
        self._last_networks = []
        self._last_row_count = 1
        self._displayed_networks = set()
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_app_paintable(True)
        self.set_default_size(WINDOW_WIDTH, MIN_WINDOW_HEIGHT)
        self.set_size_request(WINDOW_WIDTH, MIN_WINDOW_HEIGHT)
        self.set_type_hint(Gdk.WindowTypeHint.POPUP_MENU)
        self.connect("destroy", self.on_destroy)

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)

        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.TOP)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.ON_DEMAND)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.TOP, True)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.LEFT, True)

        self.list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=ROW_SPACING)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_overlay_scrolling(False)
        scroller.set_min_content_height(0)
        scroller.set_max_content_height(MAX_LIST_HEIGHT)
        scroller.set_size_request(-1, ROW_HEIGHT)
        scroller.add(self.list_box)
        scroller.get_style_context().add_class("popup-scroller")
        self.scroller = scroller

        # Inline credential panel that expands below the network list when a
        # secured network needs a password (and a username, for Enterprise).
        # Kept out of the scroller so it is always fully visible.
        self.cred_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.cred_panel.get_style_context().add_class("cred-panel")
        self.cred_panel.set_no_show_all(True)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        content.set_margin_top(6 + JOIN_MASK_HEIGHT)
        content.set_margin_bottom(6)
        content.set_margin_start(SIDE_INSET + 6)
        content.set_margin_end(SIDE_INSET + 6)
        content.pack_start(scroller, False, False, 0)
        content.pack_start(self.cred_panel, False, False, 0)
        content.set_halign(Gtk.Align.FILL)
        content.set_valign(Gtk.Align.FILL)

        self.shell = Gtk.DrawingArea()
        self.shell.set_size_request(WINDOW_WIDTH, BODY_HEIGHT_PAD + ROW_HEIGHT)
        self.shell.connect("draw", self.on_shell_draw)

        overlay = Gtk.Overlay()
        overlay.add(self.shell)
        overlay.add_overlay(content)
        overlay.set_overlay_pass_through(content, False)

        self.add(overlay)

        self.apply_css()
        self.position_window()
        self.start_bar_watch()
        self.refresh_networks()
        self.start_network_listener()

    def on_destroy(self, *_args):
        self._closing = True
        with self._scan_process_lock:
            scan_process = self._scan_process
        if scan_process is not None and scan_process.poll() is None:
            try:
                scan_process.terminate()
            except ProcessLookupError:
                pass
        if not self._hosted:
            Gtk.main_quit()

    def on_shell_draw(self, widget, cr):
        return draw_attached_shell(cr, float(widget.get_allocated_width()),
                                   float(widget.get_allocated_height()), inset=24)


    def apply_css(self):
        css = b"""
        window, .popup-shell, .wifi-popup, .popup-scroller,
        .popup-scroller viewport {
          background: transparent;
          background-image: none;
        }
        label {
          color: #cdd6f4;
        }
        .network-row {
          background: #1e1e2e;
          border-radius: 8px;
          padding: 4px 8px;
        }
        .ssid {
          color: #cdd6f4;
          font: 600 11px "Adwaita Sans";
        }
        .meta {
          color: #a6adc8;
          font: 10px "Adwaita Sans";
        }
        .connected {
          color: #a6e3a1;
        }
        entry {
          background: #181825;
          color: #cdd6f4;
          border: 1px solid #585b70;
          border-radius: 8px;
          padding: 6px;
        }
        .cred-panel {
          padding: 8px 2px 2px 2px;
        }
        .cred-title {
          color: #cdd6f4;
          font: 600 11px "Adwaita Sans";
        }
        .cred-label {
          color: #a6adc8;
          font: 600 10px "Adwaita Sans";
          margin-left: 2px;
        }
        button {
          background: #45475a;
          color: #cdd6f4;
          border-radius: 6px;
          border: 1px solid transparent;
          box-shadow: none;
          outline: none;
          padding: 2px 8px;
          min-height: 24px;
          font: 600 10px "Adwaita Sans";
        }
        button:hover {
          background: #585b70;
        }
        button:focus,
        button:focus-visible,
        button:active {
          border: 1px solid transparent;
          box-shadow: none;
          outline: none;
          background-image: none;
        }
        button.connected-btn {
          background: #45475a;
          color: #a6e3a1;
        }
        button.secondary {
          background: #45475a;
          color: #cdd6f4;
        }
        scrollbar slider {
          background: #6c7086;
          border-radius: 9999px;
        }
        """
        provider = Gtk.CssProvider()
        provider.load_from_data(themed_css(css))
        # popupd swaps this provider in/out on show/hide so the popups'
        # screen-global selectors (*, label, button...) never cross-style
        # each other inside one process.
        self.css_provider = provider
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def position_window(self):
        if self.args.center_bar and center_popup(self):
            return
        if self.args.center_bar:
            rect = get_focused_output_rect()
            if rect:
                ox, oy, ow, _oh = rect
                x = ox + (ow // 2) - (WINDOW_WIDTH // 2)
                # Shoulder tabs tuck 10px under the waybar so the
                # fillet's inward curve meets the bar edge.
                y = oy + BAR_HEIGHT - BAR_OVERLAP
            else:
                x, y = current_pointer_position()
        else:
            x = self.args.x
            y = self.args.y
            if x is None or y is None:
                x, y = current_pointer_position()

        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.LEFT, max(x, 0))
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, max(y, 0))

    def start_bar_watch(self):
        threading.Thread(target=self._bar_watch_worker, daemon=True).start()

    def _bar_watch_worker(self):
        while not self._closing:
            if os.path.exists(ACTIVE_FILE):
                try:
                    active_popup = open(ACTIVE_FILE, "r", encoding="utf-8").read().strip()
                except OSError:
                    active_popup = POPUP_NAME
                if active_popup and active_popup != POPUP_NAME:
                    GLib.idle_add(self.close)
                    return
            if not bar_is_visible():
                GLib.idle_add(self.close)
                return
            time.sleep(0.2)

    def start_network_listener(self):
        if self.args.dummy:
            return
        # Re-arm auto-connect on saved Wi-Fi profiles so recognised networks
        # rejoin on their own instead of getting stuck showing a reconnect
        # prompt. Runs off the UI thread since it shells out to nmcli.
        threading.Thread(target=reenable_saved_autoconnect, daemon=True).start()
        # The initial cached refresh is already running. Queue a forced scan;
        # each completed scan queues the next one while this window is alive.
        self.refresh_networks(force_scan=True)

    def _track_scan_process(self, process):
        with self._scan_process_lock:
            self._scan_process = process
        if process is not None and self._closing and process.poll() is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass

    def clear_rows(self):
        for child in list(self.list_box.get_children()):
            self.list_box.remove(child)

    def _apply_size(self, list_height: int, extra: int = 0):
        list_height = min(MAX_LIST_HEIGHT, list_height)
        window_height = list_height + BODY_HEIGHT_PAD + extra
        self.scroller.set_min_content_height(list_height)
        self.scroller.set_max_content_height(MAX_LIST_HEIGHT)
        self.scroller.set_size_request(-1, list_height)
        self.shell.set_size_request(WINDOW_WIDTH, window_height)
        self.set_default_size(WINDOW_WIDTH, window_height)
        self.set_size_request(WINDOW_WIDTH, window_height)
        self.resize(WINDOW_WIDTH, window_height)

    def resize_to_rows(self, row_count: int):
        self._last_row_count = row_count
        visible_rows = max(1, row_count)
        list_height = (
            visible_rows * ROW_HEIGHT + max(0, visible_rows - 1) * ROW_SPACING
        )
        self._apply_size(list_height)

    def _size_with_panel(self):
        # Keep the list compact (a few rows) while the credential panel is open
        # so the whole panel stays on screen, then grow the window by the
        # panel's natural height.
        if not self._password_entry_active:
            return GLib.SOURCE_REMOVE
        panel_rows = min(max(1, self._last_row_count), PANEL_LIST_ROWS)
        list_height = (
            panel_rows * ROW_HEIGHT + max(0, panel_rows - 1) * ROW_SPACING
        )
        _min_h, nat_h = self.cred_panel.get_preferred_height()
        self._apply_size(list_height, nat_h + 6)
        return GLib.SOURCE_REMOVE

    def refresh_networks(self, force_scan=False):
        if self._closing:
            return GLib.SOURCE_REMOVE
        with self._refresh_lock:
            if self._refresh_in_progress:
                self._refresh_pending = True
                self._refresh_pending_force |= force_scan
                return GLib.SOURCE_REMOVE
            self._refresh_in_progress = True
        threading.Thread(
            target=self._refresh_networks_worker,
            args=(force_scan,),
            daemon=True,
        ).start()
        return GLib.SOURCE_REMOVE

    def _refresh_networks_worker(self, force_scan):
        try:
            if self.args.dummy:
                networks = list(DUMMY_NETWORKS)
            else:
                networks = load_nmcli_networks(
                    force_rescan=force_scan,
                    process_callback=self._track_scan_process,
                    is_cancelled=lambda: self._closing,
                )
            GLib.idle_add(self._finish_network_refresh, networks, None)
        except ScanCancelled:
            return
        except Exception as exc:
            fallback = list(DUMMY_NETWORKS) if self.args.dummy else []
            GLib.idle_add(self._finish_network_refresh, fallback, str(exc))

    def _finish_network_refresh(self, networks, error):
        with self._refresh_lock:
            self._refresh_in_progress = False
            refresh_again = self._refresh_pending
            force_scan = self._refresh_pending_force
            self._refresh_pending = False
            self._refresh_pending_force = False
        if self._closing:
            return GLib.SOURCE_REMOVE
        if error:
            print(f"wifi-popup: network refresh failed: {error}", flush=True)
            if self._last_networks:
                networks = self._last_networks
        elif networks:
            self._last_networks = networks
        self.populate_networks(networks, error)
        if refresh_again:
            self.refresh_networks(force_scan=force_scan)
        elif not self.args.dummy:
            self.refresh_networks(force_scan=True)
        return GLib.SOURCE_REMOVE

    def populate_networks(self, networks, error):
        self._known_networks.update(
            network.ssid for network in networks if network.connected
        )
        if self._password_entry_active:
            return GLib.SOURCE_REMOVE
        display_rows = max(1, len(networks))
        self.resize_to_rows(display_rows)
        network_keys = {(network.ssid, network.secure) for network in networks}
        discovered = (
            network_keys - self._displayed_networks
            if self._displayed_networks
            else set()
        )
        self._displayed_networks = network_keys
        adjustment = self.scroller.get_vadjustment()
        next_scroll = adjustment.get_lower() if discovered else adjustment.get_value()
        if discovered:
            names = ", ".join(sorted(ssid for ssid, _secure in discovered))
            print(f"wifi-popup: discovered networks: {names}", flush=True)
        self.clear_rows()

        if not networks:
            placeholder = Gtk.Label(label="No networks found")
            placeholder.set_xalign(0)
            placeholder.get_style_context().add_class("meta")
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.get_style_context().add_class("network-row")
            row.set_size_request(-1, ROW_HEIGHT)
            row.pack_start(placeholder, True, True, 0)
            self.list_box.pack_start(row, False, False, 0)

        for network in networks:
            self.list_box.pack_start(self.make_network_row(network), False, False, 0)

        self.list_box.show_all()
        GLib.idle_add(self._restore_scroll_position, next_scroll)
        return GLib.SOURCE_REMOVE

    def _restore_scroll_position(self, value):
        if self._closing:
            return GLib.SOURCE_REMOVE
        adjustment = self.scroller.get_vadjustment()
        maximum = max(
            adjustment.get_lower(),
            adjustment.get_upper() - adjustment.get_page_size(),
        )
        adjustment.set_value(min(value, maximum))
        return GLib.SOURCE_REMOVE

    def make_network_row(self, network: Network):
        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        outer.get_style_context().add_class("network-row")
        outer.set_size_request(-1, ROW_HEIGHT)
        outer.set_valign(Gtk.Align.CENTER)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        info.set_hexpand(True)

        ssid = Gtk.Label()
        ssid.set_xalign(0)
        ssid.set_text(network.ssid)
        ssid.get_style_context().add_class("ssid")
        ssid.set_ellipsize(Pango.EllipsizeMode.END)
        ssid.set_max_width_chars(20)
        ssid.set_hexpand(True)

        security_text = "secured" if network.secure else "open"
        if network.connected:
            security_text += " · current"
        meta = Gtk.Label()
        meta.set_xalign(0)
        meta.set_text(f"{network.bars} {network.strength}% {security_text}")
        meta.get_style_context().add_class("meta")
        if network.connected:
            meta.get_style_context().add_class("connected")
        meta.set_hexpand(True)

        info.pack_start(ssid, False, False, 0)
        info.pack_start(meta, False, False, 0)

        outer.pack_start(info, True, True, 0)

        busy_action = self._busy_networks.get(network.ssid)
        if busy_action:
            btn = Gtk.Button(label=busy_action)
            btn.set_sensitive(False)
            outer.pack_end(btn, False, False, 0)
            return outer

        if network.connected:
            btn = Gtk.Button(label="Disconnect")
            btn.get_style_context().add_class("connected-btn")
            btn.connect(
                "clicked",
                lambda *_: self.disconnect_network(network, btn),
            )
            outer.pack_end(btn, False, False, 0)
            return outer

        button_label = (
            "Reconnect" if network.ssid in self._known_networks else "Connect"
        )
        connect_btn = Gtk.Button(label=button_label)
        if network.secure and network.ssid not in self._known_networks:
            connect_btn.connect(
                "clicked",
                lambda *_: self.open_credentials(network, connect_btn),
            )
        else:
            connect_btn.connect(
                "clicked",
                lambda *_: self.connect_network(network, None, connect_btn),
            )
        outer.pack_end(connect_btn, False, False, 0)
        return outer

    def _make_credential_field(self, label_text, placeholder, visible):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        label = Gtk.Label()
        label.set_xalign(0)
        label.set_text(label_text)
        label.get_style_context().add_class("cred-label")
        entry = Gtk.Entry()
        entry.set_visibility(visible)
        entry.set_placeholder_text(placeholder)
        entry.set_hexpand(True)
        box.pack_start(label, False, False, 0)
        box.pack_start(entry, False, False, 0)
        return box, entry

    def open_credentials(self, network: Network, button: Gtk.Button):
        # Layer-shell popups can't reliably host a modal Gtk.Dialog — expand an
        # inline panel below the list with labelled fields instead. Enterprise
        # (802.1X) networks get Username + Password; plain WPA networks get a
        # single Password field.
        if self._password_entry_active:
            return
        self._password_entry_active = True

        for child in list(self.cred_panel.get_children()):
            self.cred_panel.remove(child)

        title = Gtk.Label()
        title.set_xalign(0)
        title.set_text(f"Connect to {network.ssid}")
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.get_style_context().add_class("cred-title")
        self.cred_panel.pack_start(title, False, False, 0)

        username_entry = None
        if network.enterprise:
            user_box, username_entry = self._make_credential_field(
                "Username", "username", visible=True
            )
            self.cred_panel.pack_start(user_box, False, False, 0)

        pass_box, password_entry = self._make_credential_field(
            "Password", "password", visible=False
        )
        self.cred_panel.pack_start(pass_box, False, False, 0)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        actions.set_halign(Gtk.Align.END)
        cancel_btn = Gtk.Button(label="Cancel")
        cancel_btn.get_style_context().add_class("secondary")
        connect_btn = Gtk.Button(label="Connect")
        actions.pack_start(cancel_btn, False, False, 0)
        actions.pack_start(connect_btn, False, False, 0)
        self.cred_panel.pack_start(actions, False, False, 0)

        def submit(*_):
            password = password_entry.get_text()
            username = username_entry.get_text() if username_entry else None
            if network.enterprise and not username:
                return
            if not network.enterprise and not password:
                return
            self.close_credentials(refresh=False)
            self.connect_network(network, password, button, username=username)

        def cancel(*_):
            self.close_credentials(refresh=True)

        connect_btn.connect("clicked", submit)
        cancel_btn.connect("clicked", cancel)
        if username_entry is not None:
            username_entry.connect(
                "activate", lambda *_: password_entry.grab_focus()
            )
        password_entry.connect("activate", submit)

        self.cred_panel.set_no_show_all(False)
        self.cred_panel.show_all()
        GLib.idle_add(self._size_with_panel)
        (username_entry or password_entry).grab_focus()

    def close_credentials(self, refresh):
        self._password_entry_active = False
        self.cred_panel.hide()
        self.cred_panel.set_no_show_all(True)
        for child in list(self.cred_panel.get_children()):
            self.cred_panel.remove(child)
        if refresh:
            self.refresh_networks()
        else:
            self.resize_to_rows(max(1, self._last_row_count))

    def connect_network(self, network: Network, password, button: Gtk.Button,
                        username=None):
        self._busy_networks[network.ssid] = "Connecting…"
        button.set_sensitive(False)
        button.set_label("Connecting…")
        threading.Thread(
            target=self._connect_worker,
            args=(network.ssid, password, username, network.device),
            daemon=True,
        ).start()

    def _connect_worker(self, ssid, password, username, device):
        if self.args.dummy:
            result = subprocess.CompletedProcess([], 0, "", "")
        else:
            result = run_connect(ssid, password, username, device)
        GLib.idle_add(self._on_connect_result, ssid, result)

    def _on_connect_result(self, ssid, result):
        self._busy_networks.pop(ssid, None)
        if result.returncode == 0:
            self._known_networks.add(ssid)
        else:
            print(f"wifi-popup: connect to {ssid!r} failed: "
                  f"{result.stderr.strip() or 'unknown error'}",
                  flush=True)
        self.refresh_networks(force_scan=True)
        return GLib.SOURCE_REMOVE

    def disconnect_network(self, network: Network, button: Gtk.Button):
        if not network.device:
            print(f"wifi-popup: no Wi-Fi device found for {network.ssid!r}", flush=True)
            return
        self._known_networks.add(network.ssid)
        self._busy_networks[network.ssid] = "Disconnecting…"
        button.set_sensitive(False)
        button.set_label("Disconnecting…")
        threading.Thread(
            target=self._disconnect_worker,
            args=(network.ssid, network.device),
            daemon=True,
        ).start()

    def _disconnect_worker(self, ssid, device):
        result = run_disconnect(device)
        GLib.idle_add(self._on_disconnect_result, ssid, result)

    def _on_disconnect_result(self, ssid, result):
        self._busy_networks.pop(ssid, None)
        if result.returncode != 0:
            print(f"wifi-popup: disconnect from {ssid!r} failed: "
                  f"{result.stderr.strip() or 'unknown error'}",
                  flush=True)
        self.refresh_networks(force_scan=True)
        return GLib.SOURCE_REMOVE


def main():
    args = parse_args()
    win = WifiPopup(args)
    signal.signal(signal.SIGTERM, lambda *_: GLib.idle_add(win.close))
    signal.signal(signal.SIGINT, lambda *_: GLib.idle_add(win.close))
    win.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
