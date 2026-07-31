"""Regression tests for volume_popup sink parsing."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from volume_popup import SINK_LINE


def _match(line):
    return SINK_LINE.match(line.replace("│", " ").strip())


def test_plain_sink_line():
    m = _match(" │      57. Ryzen HD Audio Controller Speaker   [vol: 0.00]")
    assert m is not None
    active, sid, name, vol, state = m.groups()
    assert active == ""
    assert sid == "57"
    assert name == "Ryzen HD Audio Controller Speaker"
    assert vol == "0.00"
    assert state == ""


def test_active_muted_sink_line():
    # wpctl appends " MUTED" inside the brackets for muted sinks; the parser
    # must still match it (regression: Bluetooth headset vanished when muted).
    m = _match(" │  *   48. WH-XB910N                           [vol: 0.33 MUTED]")
    assert m is not None
    active, sid, name, vol, state = m.groups()
    assert active == "*"
    assert sid == "48"
    assert name == "WH-XB910N"
    assert vol == "0.33"
    assert state.strip() == "MUTED"
