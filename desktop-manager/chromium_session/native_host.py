"""Chrome native-messaging bridge to the private Unix broker socket."""

from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, BinaryIO

from .paths import socket_path

MAX_NATIVE_MESSAGE = 64 * 1024 * 1024


def browser_process_metadata(start_pid: int | None = None) -> dict[str, Any]:
    """Find the launching browser without reading or changing its profile."""
    inherited_argv: list[str] = []
    try:
        value = json.loads(os.environ.get("WIFI_POPUP_BROWSER_ARGV_JSON", "[]"))
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            inherited_argv = value
    except json.JSONDecodeError:
        pass
    pid = start_pid if start_pid is not None else os.getppid()
    seen: set[int] = set()
    candidate: list[str] = []
    while pid > 1 and pid not in seen:
        seen.add(pid)
        try:
            argv = [x.decode(errors="replace") for x in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0") if x]
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            break
        if argv:
            name = Path(argv[0]).name.lower()
            if any(token in name for token in ("chromium", "chrome", "brave")):
                candidate = argv
                if not any(arg.startswith("--type=") for arg in argv):
                    break
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
            pid = int(stat.rsplit(")", 1)[1].split()[1])
        except (FileNotFoundError, PermissionError, ValueError, IndexError):
            break
    if inherited_argv:
        candidate = inherited_argv
    user_data_dir = os.environ.get("WIFI_POPUP_BROWSER_USER_DATA_DIR") or next(
        (a.split("=", 1)[1] for a in candidate if a.startswith("--user-data-dir=")), None
    )
    profile = os.environ.get("WIFI_POPUP_BROWSER_PROFILE_DIRECTORY") or next(
        (a.split("=", 1)[1] for a in candidate if a.startswith("--profile-directory=")), None
    )
    return {
        "argv": candidate,
        "user_data_dir": user_data_dir,
        "profile_directory": profile,
        "instance": os.environ.get("WIFI_POPUP_BROWSER_INSTANCE"),
        "browser_pid": int(os.environ["WIFI_POPUP_BROWSER_PID"])
        if os.environ.get("WIFI_POPUP_BROWSER_PID", "").isdigit()
        else (pid if candidate else None),
        "host_pid": os.getpid(),
    }


def read_native_message(stream: BinaryIO) -> dict[str, Any] | None:
    header = stream.read(4)
    if not header:
        return None
    if len(header) != 4:
        raise EOFError("truncated native-message header")
    length = struct.unpack("<I", header)[0]
    if length > MAX_NATIVE_MESSAGE:
        raise ValueError(f"native message too large: {length}")
    body = stream.read(length)
    if len(body) != length:
        raise EOFError("truncated native-message body")
    value = json.loads(body)
    if not isinstance(value, dict):
        raise ValueError("native message must be a JSON object")
    return value


def write_native_message(stream: BinaryIO, message: dict[str, Any], lock: threading.Lock | None = None) -> None:
    raw = json.dumps(message, separators=(",", ":")).encode()
    if len(raw) > MAX_NATIVE_MESSAGE:
        raise ValueError(f"native message too large: {len(raw)}")
    if lock:
        lock.acquire()
    try:
        stream.write(struct.pack("<I", len(raw)))
        stream.write(raw)
        stream.flush()
    finally:
        if lock:
            lock.release()


def _connect(autostart: bool = True) -> socket.socket:
    path = socket_path()
    last_error: OSError | None = None
    for attempt in range(150):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.connect(str(path))
            return sock
        except OSError as exc:
            sock.close()
            last_error = exc
            if attempt == 0 and autostart:
                subprocess.Popen(
                    [sys.executable, "-m", "chromium_session.daemon"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    close_fds=True,
                )
            time.sleep(0.1)
    raise ConnectionError(f"cannot connect to {path}: {last_error}")


def main() -> int:
    try:
        sock = _connect()
    except Exception:
        return 1
    output_lock = threading.Lock()
    browser = browser_process_metadata()
    stop = threading.Event()

    def socket_to_chrome() -> None:
        try:
            with sock.makefile("rb") as source:
                for line in source:
                    message = json.loads(line)
                    write_native_message(sys.stdout.buffer, message, output_lock)
        except Exception:
            pass
        finally:
            stop.set()

    thread = threading.Thread(target=socket_to_chrome, daemon=True)
    thread.start()
    try:
        while not stop.is_set():
            message = read_native_message(sys.stdin.buffer)
            if message is None:
                break
            if message.get("type") == "hello" and message.get("role") == "extension":
                message["native_host"] = browser
            sock.sendall(json.dumps(message, separators=(",", ":")).encode() + b"\n")
    except (BrokenPipeError, ConnectionError, EOFError, ValueError, json.JSONDecodeError):
        pass
    finally:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        sock.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
