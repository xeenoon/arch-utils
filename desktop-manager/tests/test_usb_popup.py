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
