#!/usr/bin/env python3
"""GPU-rendered Bluetooth popup, hosted by popupd like the GTK ones.

Renders through libpopupgpu instead of GTK widgets, but keeps all the device
logic in bluetooth_popup: loading, readiness and the connect/pair/disconnect
actions are imported rather than reimplemented, so behaviour cannot drift.

See processes_gpu_popup for the popupd contract this satisfies.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "gpu"))

import bluetooth_popup as bt
from popup_theme import BAR_HEIGHT, BAR_OVERLAP, JOIN_MASK_HEIGHT

POPUP_NAME = "bluetooth-gpu"
REFRESH_MS = 1500
# bluetooth_popup's own geometry, so both popups sit identically under the bar.
VISIBLE_ROWS = bt.VISIBLE_ROWS
ROW_H = bt.ROW_HEIGHT
ROW_GAP = bt.ROW_SPACING
WIDTH = bt.WINDOW_WIDTH
SIDE_MARGIN = bt.SIDE_INSET + 6      # bluetooth_popup's content margin
SHELL_INSET = 24                     # draw_attached_shell(..., inset=24)
CONTENT_PAD = 10 + JOIN_MASK_HEIGHT + 10


#: Every glyph signal_icon() can return, so they all land in the atlas.
#: Derived from the function rather than restated, so they cannot drift.
SIGNAL_ICON_CODEPOINTS = sorted(
    {ord(bt.signal_icon(rssi)) for rssi in (None, -40, -60, -70, -90)})


def _height_for(rows: int) -> int:
    rows = max(1, min(rows, VISIBLE_ROWS))
    return rows * ROW_H + (rows - 1) * ROW_GAP + CONTENT_PAD


class BluetoothGpuPopup(Gtk.Window):
    def __init__(self, args):
        super().__init__(title="Bluetooth (GPU)")
        self.args = args
        self._popup = None
        self._timer = 0
        self._watch = 0
        self._bar_watch = 0
        self._bar_tick = 0
        self._visible = False
        self._closed = False
        self._height = 0
        self._ready = False
        self._devices = []
        self._busy = {}                # mac -> label shown while an action runs
        # Rows carry an int id. load_bluetooth_devices() sorts by RSSI, which
        # changes on every scan, so a row's position is not stable -- keying
        # the id by position would let a refresh land a click on a different
        # device. These ids are per-MAC and never reused: mac -> (connect id,
        # forget id), one per button the row can show.
        self._ids = {}
        self._next_id = 1
        # `bluetoothctl devices` only lists what is already known, so without
        # an active scan the list is just the paired devices. The GTK popup
        # holds a bluetoothctl running "scan on" for as long as it is open;
        # this does the same.
        self._scanner = None
        self._scanner_lock = threading.Lock()
        self.css_provider = Gtk.CssProvider()

    # -- popupd contract -------------------------------------------------
    def show_all(self):
        if self._visible:
            return
        self._closed = False
        from popup_gpu import GpuPopup, Layout
        try:
            self._height = _height_for(1)
            self._popup = GpuPopup(
                POPUP_NAME, BAR_HEIGHT - BAR_OVERLAP, on_end=self.on_action,
                layout=Layout(width=WIDTH, height=self._height,
                              row_h=ROW_H, row_gap=ROW_GAP,
                              col_value=0, col_meta=0, col_action=0, header=0),
                style=dict(side_margin=SIDE_MARGIN, shell_radius=SHELL_INSET,
                           row_radius=8, btn_radius=6, btn_h=24,
                           btn_auto=1, btn_pad=8),
                fonts={0: ("Adwaita Sans", 11, 600),    # device name
                       1: ("Adwaita Sans", 10, 400),    # meta line
                       4: ("Adwaita Sans", 10, 600)},   # button label
                icons=SIGNAL_ICON_CODEPOINTS)
        except Exception:
            self.release_highlight()
            raise
        self._watch = self._popup.attach(GLib, on_closed=self.on_surface_closed)
        self._visible = True
        self.start_discovery()
        self.refresh()
        self._bar_watch = GLib.timeout_add(200, self.watch_bar)

    def get_visible(self):
        return self._visible

    def close(self, *_args):
        if self._closed:
            return
        self._closed = True
        self._visible = False
        for attr in ("_timer", "_watch", "_bar_watch"):
            source_id = getattr(self, attr)
            setattr(self, attr, 0)
            if source_id:
                try:
                    GLib.source_remove(source_id)
                except (ValueError, TypeError):
                    pass
        self.stop_discovery()
        try:
            if self._popup is not None:
                self._popup.close()
        finally:
            self._popup = None
            self.release_highlight()
            self.destroy()

    # -- discovery -------------------------------------------------------
    def start_discovery(self):
        threading.Thread(target=self._discovery_worker, daemon=True).start()

    def _discovery_worker(self):
        try:
            process = subprocess.Popen(
                ["bluetoothctl"], stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        except OSError as exc:
            print(f"bluetooth-gpu: cannot start bluetoothctl: {exc}", flush=True)
            return
        with self._scanner_lock:
            if not self._visible:       # closed while we were starting up
                process.terminate()
                return
            self._scanner = process
        try:
            if process.stdin is not None:
                process.stdin.write("scan on\n")
                process.stdin.flush()
        except (BrokenPipeError, OSError):
            pass
        time.sleep(0.5)
        if process.poll() is not None:
            message = ""
            if process.stderr is not None:
                message = process.stderr.read().strip()
            print("bluetooth-gpu: discovery start failed: "
                  f"{message or 'bluetoothctl exited early'}", flush=True)

    def stop_discovery(self):
        with self._scanner_lock:
            process, self._scanner = self._scanner, None
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.write("scan off\nquit\n")
                process.stdin.flush()
        except (BrokenPipeError, OSError):
            pass
        try:
            process.terminate()
        except (ProcessLookupError, OSError):
            pass

    def on_surface_closed(self):
        self._watch = 0
        self.close()

    def watch_bar(self):
        if not self._visible:
            return False
        try:
            active = Path(bt.ACTIVE_FILE).read_text(encoding="utf-8").strip()
        except OSError:
            active = POPUP_NAME
        if active and active != POPUP_NAME:
            self.close()
            return False
        if self._bar_tick % 5 == 0 and not bt.bar_is_visible():
            self.close()
            return False
        self._bar_tick += 1
        return True

    def release_highlight(self):
        try:
            with open(bt.ACTIVE_FILE, encoding="utf-8") as fh:
                if fh.read().strip() != POPUP_NAME:
                    return
        except OSError:
            return
        try:
            os.remove(bt.ACTIVE_FILE)
        except OSError:
            pass

    # -- content ---------------------------------------------------------
    def refresh(self):
        if not self._visible:
            return False
        threading.Thread(target=self._refresh_worker, daemon=True).start()
        return False

    def _refresh_worker(self):
        try:
            ready = bt.bluetooth_is_ready()
            devices = bt.load_bluetooth_devices()
        except Exception as exc:
            print(f"bluetooth-gpu: refresh failed: {exc}", flush=True)
            ready, devices = self._ready, self._devices
        GLib.idle_add(self._finish_refresh, devices, ready)

    def _finish_refresh(self, devices, ready):
        if not self._visible:
            return False
        self._ready = ready
        if devices:
            self._devices = devices
        self._push()
        self._timer = GLib.timeout_add(REFRESH_MS, self.refresh)
        return False

    def _row_for(self, device):
        """Mirror make_device_row: meta line, button label and style."""
        from popup_gpu import Row, ACTION_ALT, ACTION_OFF, SUB_ACCENT
        meta = [bt.signal_icon(device.rssi)]
        if device.rssi is not None:
            meta.append(f"{device.rssi} dBm")
        if device.connected:
            meta.append("current")
        elif device.paired:
            meta.append("paired")
        else:
            meta.append("discovered")
        if device.blocked:
            meta.append("blocked")

        flags = SUB_ACCENT if device.connected else 0
        busy = self._busy.get(device.mac)
        if busy:
            action, flags = busy, flags | ACTION_OFF
        elif not self._ready:
            action, flags = "Loading...", flags | ACTION_OFF
        elif device.connected:
            action, flags = "Disconnect", flags | ACTION_ALT
        elif device.blocked:
            action, flags = "Blocked", flags | ACTION_OFF
        elif device.paired or device.trusted:
            action = "Reconnect"
        else:
            action = "Pair"

        # Forget only where there is a bond to drop, and not while the row is
        # mid-action: ACTION_OFF disables both buttons, so offering it then
        # would draw a button that does nothing.
        row_id, forget_id = self._ids_for(device.mac)
        forget = ("Forget" if (device.paired or device.trusted)
                  and not (flags & ACTION_OFF) else "")
        return Row(title=device.name, subtitle=" · ".join(meta),
                   action=action, id=row_id, flags=flags,
                   action2=forget, alt_id=forget_id)

    def _ids_for(self, mac: str):
        """This device's (row action, forget) click ids."""
        if mac not in self._ids:
            self._ids[mac] = (self._next_id, self._next_id + 1)
            self._next_id += 2
        return self._ids[mac]

    def _device_for(self, click_id: int):
        """The device a click belongs to, and whether Forget was the button."""
        for mac, ids in self._ids.items():
            if click_id in ids:
                device = next((d for d in self._devices if d.mac == mac), None)
                return device, click_id == ids[1]
        return None, False

    def _push(self):
        from popup_gpu import Row
        if self._devices:
            rows = [self._row_for(d) for d in self._devices]
        else:
            rows = [Row(title="No devices found" if self._ready
                        else "Waiting for Bluetooth")]
        height = _height_for(len(rows))
        if height != self._height:
            self._height = height
            self._popup.resize(height)
        self._popup.set_rows(rows)

    # -- actions ---------------------------------------------------------
    def on_action(self, row_id: int):
        device, forget = self._device_for(row_id)
        if device is None:
            return
        if forget:
            label, action = "Forgetting...", bt.run_forget
        elif device.connected:
            label, action = "Disconnecting...", bt.run_disconnect
        elif device.paired or device.trusted:
            label, action = "Connecting...", bt.run_connect
        else:
            label, action = "Pairing...", bt.run_pair
        self._busy[device.mac] = label
        self._push()

        def worker():
            try:
                action(device.mac)
            except Exception as exc:
                print(f"bluetooth-gpu: {label} failed: {exc}", flush=True)
            GLib.idle_add(self._action_done, device.mac)

        threading.Thread(target=worker, daemon=True).start()

    def _action_done(self, mac: str):
        self._busy.pop(mac, None)
        if self._visible:
            self.refresh()
        return False
