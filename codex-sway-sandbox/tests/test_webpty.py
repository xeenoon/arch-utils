#!/usr/bin/env python3
"""Protocol and resize regression test for the native PTY bridge."""

from __future__ import annotations

import os
from pathlib import Path
import select
import struct
import subprocess
import sys
import time


def read_until(stream, needle: bytes, timeout: float = 5) -> bytes:
    output = bytearray()
    deadline = time.monotonic() + timeout
    while needle not in output and time.monotonic() < deadline:
        ready, _, _ = select.select([stream], [], [], 0.1)
        if ready:
            chunk = os.read(stream.fileno(), 4096)
            if not chunk:
                break
            output.extend(chunk)
    if needle not in output:
        raise AssertionError(f"did not receive {needle!r}; output was {bytes(output)!r}")
    return bytes(output)


def frame(kind: bytes, payload: bytes) -> bytes:
    return kind + struct.pack("!I", len(payload)) + payload


def main() -> int:
    helper = Path(sys.argv[1]).resolve()
    command = 'stty size; read value; stty size; printf "VALUE=%s\\n" "$value"'
    process = subprocess.Popen(
        [str(helper), "17", "73", "/bin/sh", "-c", command],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert process.stdin and process.stdout and process.stderr
    initial = read_until(process.stdout, b"17 73")
    process.stdin.write(frame(b"R", struct.pack("!II", 22, 90)))
    process.stdin.flush()
    process.stdin.write(frame(b"D", b"cockpit\n"))
    process.stdin.flush()
    value = read_until(process.stdout, b"VALUE=cockpit")
    assert b"22 90" in value, value
    process.stdin.close()
    exit_code = process.wait(timeout=5)
    errors = process.stderr.read()
    assert exit_code == 0, (exit_code, errors, initial, value)
    print("PASS: PTY byte input and dynamic window resize")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
