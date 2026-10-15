"""Regression tests for volume-popup parsing and MPRIS ownership."""
import os
import sys
from types import SimpleNamespace

import volume_popup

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


def test_now_playing_queries_only_the_local_ytmcli_player(monkeypatch):
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(
            returncode=0,
            stdout="ytmcli\x1fPlaying\x1fLocal song\x1fLocal artist\x1fLocal album\n",
        )

    monkeypatch.setattr(volume_popup.subprocess, "run", run)

    now_playing = volume_popup.load_now_playing()

    assert calls[0][0] == [
        "playerctl", "--player", "ytmcli", "metadata", "--format", volume_popup._NP_FORMAT,
    ]
    assert now_playing == volume_popup.NowPlaying(
        player="ytmcli",
        status="Playing",
        title="Local song",
        artist="Local artist",
        album="Local album",
    )
