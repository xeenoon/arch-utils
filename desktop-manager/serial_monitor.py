#!/usr/bin/env python3
"""Copy a serial device to stdout without ever opening it for writing."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import select
import signal
import tempfile
import termios
import time

from usb_devices import serial_state_path


def write_state(path: Path, *, devnode: str, rx_bytes: int, rx_bps: float, active: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"device": devnode, "rx_bytes": rx_bytes, "rx_bps": round(rx_bps, 1), "active": active}, handle)
            handle.write("\n")
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def monitor(devnode: str) -> int:
    # O_RDONLY is the core safety guarantee: neither terminal keystrokes nor
    # this process can transmit bytes to the attached target.
    fd = os.open(devnode, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
    original_attrs = termios.tcgetattr(fd)
    raw_attrs = list(original_attrs)
    raw_attrs[6] = list(original_attrs[6])
    # Preserve baud, data bits, parity, stop bits, and hardware flow control,
    # while disabling the tty line discipline's input translations. That makes
    # stdout a byte-for-byte copy of the received stream.
    raw_attrs[0] = 0
    raw_attrs[1] = 0
    raw_attrs[3] = 0
    raw_attrs[6][termios.VMIN] = 0
    raw_attrs[6][termios.VTIME] = 0
    termios.tcsetattr(fd, termios.TCSANOW, raw_attrs)
    state = serial_state_path(devnode)
    running = True

    def stop(*_args):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    total = interval_bytes = 0
    interval_started = time.monotonic()
    write_state(state, devnode=devnode, rx_bytes=0, rx_bps=0, active=True)
    try:
        while running:
            readable, _, _ = select.select([fd], [], [], 0.25)
            if readable:
                try:
                    data = os.read(fd, 65536)
                except BlockingIOError:
                    data = b""
                if data:
                    os.write(1, data)
                    total += len(data)
                    interval_bytes += len(data)
            now = time.monotonic()
            elapsed = now - interval_started
            if elapsed >= 1.0:
                write_state(state, devnode=devnode, rx_bytes=total, rx_bps=interval_bytes / elapsed, active=True)
                interval_started, interval_bytes = now, 0
    finally:
        try:
            termios.tcsetattr(fd, termios.TCSANOW, original_attrs)
        except OSError:
            pass
        os.close(fd)
        write_state(state, devnode=devnode, rx_bytes=total, rx_bps=0, active=False)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("device")
    args = parser.parse_args()
    return monitor(args.device)


if __name__ == "__main__":
    raise SystemExit(main())
