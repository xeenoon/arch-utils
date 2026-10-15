"""Device ordering for the Bluetooth popups.

A scan turns up dozens of anonymous addresses, so the devices that actually
advertised a name have to come first or the list is unusable.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bluetooth_popup import Device, has_real_name


def device(mac, name, connected=False, paired=False, rssi=None):
    return Device(mac=mac, name=name, paired=paired, trusted=False,
                  connected=connected, blocked=False, rssi=rssi)


class TestHasRealName:
    def test_advertised_name(self):
        assert has_real_name(device("90:7A:58:D4:07:31", "WH-XB910N"))

    def test_address_with_dashes_is_not_a_name(self):
        # bluetoothctl's fallback when a device advertises nothing.
        assert not has_real_name(device("29:4A:B9:7F:4F:62", "29-4A-B9-7F-4F-62"))

    def test_address_in_any_punctuation_is_not_a_name(self):
        for text in ("29:4A:B9:7F:4F:62", "294ab97f4f62", "29 4a b9 7f 4f 62"):
            assert not has_real_name(device("29:4A:B9:7F:4F:62", text)), text

    def test_missing_name(self):
        assert not has_real_name(device("29:4A:B9:7F:4F:62", ""))

    def test_name_that_merely_contains_digits(self):
        assert has_real_name(device("29:4A:B9:7F:4F:62", "Pixel 8"))

    def test_address_of_a_different_device(self):
        assert has_real_name(device("AA:BB:CC:DD:EE:FF", "AA-BB-CC-DD-EE-F0"))


def sort_key(d):
    """Mirrors load_bluetooth_devices()'s ordering."""
    return (not d.connected, not d.paired, not has_real_name(d),
            d.rssi is None, -(d.rssi or -999), d.name.lower())


class TestOrdering:
    def test_named_devices_come_before_bare_addresses(self):
        devices = [device("29:4A:B9:7F:4F:62", "29-4A-B9-7F-4F-62"),
                   device("90:7A:58:D4:07:31", "WH-XB910N"),
                   device("30:95:7A:FD:1A:37", "30-95-7A-FD-1A-37"),
                   device("AA:11:22:33:44:55", "EDIFIER BLE")]
        names = [d.name for d in sorted(devices, key=sort_key)]
        assert names[:2] == ["EDIFIER BLE", "WH-XB910N"]

    def test_connected_outranks_a_name(self):
        devices = [device("90:7A:58:D4:07:31", "WH-XB910N"),
                   device("29:4A:B9:7F:4F:62", "29-4A-B9-7F-4F-62",
                          connected=True, paired=True)]
        assert sorted(devices, key=sort_key)[0].connected

    def test_a_name_outranks_signal_strength(self):
        devices = [device("29:4A:B9:7F:4F:62", "29-4A-B9-7F-4F-62", rssi=-40),
                   device("90:7A:58:D4:07:31", "WH-XB910N", rssi=-90)]
        assert sorted(devices, key=sort_key)[0].name == "WH-XB910N"
