import os
import sys


sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import usb_popup


def test_usb_rows_use_compact_dimensions():
    assert usb_popup.ROW_HEIGHT == 34
    assert usb_popup.ROW_SPACING == 3


def test_usb_popup_height_is_capped_at_half_the_output():
    list_height, window_height = usb_popup.popup_geometry(
        device_count=20,
        output_height=800,
        message_height=41,
    )

    assert window_height == 400
    assert list_height < 20 * usb_popup.ROW_HEIGHT


def test_short_usb_inventory_keeps_its_natural_height():
    list_height, window_height = usb_popup.popup_geometry(
        device_count=2,
        output_height=1200,
    )

    assert list_height == usb_popup.ROW_HEIGHT * 2 + usb_popup.ROW_SPACING
    assert window_height < 600


def test_mount_command_requests_user_writable_exfat_mount():
    device = usb_popup.Device(
        "storage:/dev/sdb1",
        "storage",
        "LOGS",
        "/dev/sdb1 · 32G · exfat · not mounted",
        "/dev/sdb1",
        mountable=True,
        fstype="exfat",
    )

    command = usb_popup.udisksctl_command(device, "mount")

    assert command == [
        "udisksctl",
        "mount",
        "--block-device",
        "/dev/sdb1",
        "--no-user-interaction",
        "--options",
        f"rw,uid={os.getuid()},gid={os.getgid()},umask=0022",
    ]


def test_mount_command_uses_generic_rw_for_posix_filesystems():
    device = usb_popup.Device(
        "storage:/dev/sdc1",
        "storage",
        "BACKUP",
        "/dev/sdc1 · 64G · ext4 · not mounted",
        "/dev/sdc1",
        mountable=True,
        fstype="ext4",
    )

    assert usb_popup.udisksctl_command(device, "mount")[-2:] == ["--options", "rw"]


def test_unmount_command_does_not_include_mount_options():
    device = usb_popup.Device(
        "storage:/dev/sdb1",
        "storage",
        "LOGS",
        "/dev/sdb1 · 32G · exfat · /run/media/LOGS",
        "/dev/sdb1",
        mounted=True,
        mountpoint="/run/media/LOGS",
        mountable=True,
        fstype="exfat",
    )

    assert usb_popup.udisksctl_command(device, "unmount") == [
        "udisksctl",
        "unmount",
        "--block-device",
        "/dev/sdb1",
        "--no-user-interaction",
    ]
