import json
import os
import pty
from pathlib import Path
import subprocess
import sys
from unittest import mock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import serial_monitor
import usb_devices


def test_identifies_embedded_board_and_debug_probe_families():
    assert usb_devices.identify_usb("303a", "1001", "USB JTAG/serial debug unit")[0] == "Espressif ESP32"
    assert usb_devices.identify_usb("1366", "0105", "J-Link")[0] == "SEGGER J-Link debug probe"
    assert "ESP32/ESP8266" in usb_devices.identify_usb("10c4", "ea60")[0]


def test_storage_discovery_only_offers_filesystems_for_mounting():
    payload = {
        "blockdevices": [
            {
                "name": "sdb", "path": "/dev/sdb", "type": "disk", "fstype": None,
                "label": None, "size": "32G", "mountpoints": [], "rm": True,
                "hotplug": True, "tran": "usb", "vendor": "ACME", "model": "Disk",
                "children": [
                    {
                        "name": "sdb1", "path": "/dev/sdb1", "type": "part", "fstype": "exfat",
                        "label": "LOGS", "size": "32G", "mountpoints": ["/run/media/LOGS"],
                        "rm": True, "hotplug": True, "tran": "usb", "vendor": None,
                        "model": None,
                    }
                ],
            }
        ]
    }
    lsblk = subprocess.CompletedProcess([], 0, json.dumps(payload), "")
    findmnt = subprocess.CompletedProcess([], 0, '{"filesystems":[{"options":"rw,nosuid,nodev"}]}', "")
    with mock.patch("usb_devices.subprocess.run", side_effect=[lsblk, findmnt]):
        devices = usb_devices.discover_storage()
    assert [(item.devnode, item.mountable, item.mounted) for item in devices] == [
        ("/dev/sdb1", True, True),
    ]
    assert [item.name for item in devices] == ["LOGS"]
    assert devices[0].detail.endswith("/run/media/LOGS (read/write)")


def test_mount_access_label_reports_read_only_mounts():
    result = subprocess.CompletedProcess([], 0, '{"filesystems":[{"options":"ro,nosuid,nodev"}]}', "")
    with mock.patch("usb_devices.subprocess.run", return_value=result):
        assert usb_devices.mount_access_label("/run/media/LOCKED") == "read-only"


def test_mount_access_label_suggests_fsck_for_read_only_fat_mounts():
    result = subprocess.CompletedProcess([], 0, '{"filesystems":[{"options":"ro,nosuid,nodev"}]}', "")
    with mock.patch("usb_devices.subprocess.run", return_value=result):
        assert usb_devices.mount_access_label("/run/media/BLUEBUS", "vfat") == "read-only; run fsck"


def test_mount_access_label_falls_back_when_findmnt_fails():
    result = subprocess.CompletedProcess([], 1, "", "not found")
    with mock.patch("usb_devices.subprocess.run", return_value=result):
        assert usb_devices.mount_access_label("/run/media/UNKNOWN") == "mounted"


def test_generic_usb_rows_keep_the_device_product_name(tmp_path: Path):
    device = tmp_path / "4-1"
    device.mkdir()
    (device / "idVendor").write_text("0781\n", encoding="ascii")
    (device / "idProduct").write_text("5581\n", encoding="ascii")
    (device / "product").write_text("Ultra\n", encoding="ascii")
    (device / "manufacturer").write_text("SanDisk\n", encoding="ascii")

    result = usb_devices.discover_usb(tmp_path)

    assert len(result) == 1
    assert result[0].name == "Ultra"


def test_mass_storage_usb_hardware_entry_is_hidden(tmp_path: Path):
    device = tmp_path / "4-1"
    interface = tmp_path / "4-1:1.0"
    device.mkdir()
    interface.mkdir()
    (device / "idVendor").write_text("0781\n", encoding="ascii")
    (device / "idProduct").write_text("5581\n", encoding="ascii")
    (device / "product").write_text("Ultra\n", encoding="ascii")
    (interface / "bInterfaceClass").write_text("08\n", encoding="ascii")

    assert usb_devices.discover_usb(tmp_path) == []


def test_serial_monitor_opens_target_read_only():
    flags = None

    def reject_open(_path, requested_flags):
        nonlocal flags
        flags = requested_flags
        raise PermissionError("test stop")

    with mock.patch("serial_monitor.os.open", side_effect=reject_open):
        with pytest.raises(PermissionError, match="test stop"):
            serial_monitor.monitor("/dev/ttyACM0")
    assert flags is not None
    assert flags & os.O_ACCMODE == os.O_RDONLY


def test_throughput_state_is_presented_as_live_rx_diagnostics(tmp_path: Path):
    with mock.patch.object(usb_devices, "RUNTIME_DIR", tmp_path):
        state = usb_devices.serial_state_path("/dev/ttyUSB0")
        state.write_text('{"rx_bps": 12500, "rx_bytes": 2500000}\n', encoding="utf-8")
        assert usb_devices.serial_throughput("/dev/ttyUSB0") == "RX 12.5 kB/s · 2.5 MB total"


def test_serial_monitor_copies_received_bytes_unchanged_and_never_reads_stdin(tmp_path: Path):
    master, slave = pty.openpty()
    devnode = os.ttyname(slave)
    env = os.environ.copy()
    env["XDG_RUNTIME_DIR"] = str(tmp_path)
    process = subprocess.Popen(
        [sys.executable, str(Path(serial_monitor.__file__)), devnode],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    try:
        deadline = __import__("time").monotonic() + 2
        while not list(tmp_path.glob("serial-monitor-*.json")):
            assert __import__("time").monotonic() < deadline
            __import__("time").sleep(0.01)
        received = b"\x00boot\r\n\xff"
        os.write(master, received)
        assert process.stdout is not None
        ready, _, _ = __import__("select").select([process.stdout], [], [], 2)
        assert ready and os.read(process.stdout.fileno(), len(received)) == received
    finally:
        process.terminate()
        process.wait(timeout=3)
        os.close(master)
        os.close(slave)
