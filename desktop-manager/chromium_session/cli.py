"""Command-line client for encrypted Chromium session snapshots."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from . import PROTOCOL_VERSION, __version__
from .daemon import MANAGED_APP_IDS
from .paths import socket_path


async def _connect(path: Path, autostart: bool = True) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    last_error: Exception | None = None
    for attempt in range(150):
        try:
            return await asyncio.open_unix_connection(path, limit=2 * 1024 * 1024)
        except (ConnectionRefusedError, FileNotFoundError, OSError) as exc:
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
            await asyncio.sleep(0.1)
    raise ConnectionError(f"cannot connect to Chromium session broker at {path}: {last_error}")


async def request(command: str, args: argparse.Namespace) -> dict[str, Any]:
    path = Path(args.socket) if args.socket else socket_path()
    reader, writer = await _connect(path, autostart=command != "shutdown")
    request_id = uuid.uuid4().hex
    hello = {
        "type": "hello",
        "role": "cli",
        "protocol": PROTOCOL_VERSION,
        "version": __version__,
        "pid": os.getpid(),
    }
    options: dict[str, Any] = {}
    if command in {"save", "snapshot", "duplicate"}:
        options.update(
            {
                "include_mhtml": not getattr(args, "no_mhtml", False),
                "include_screenshots": not getattr(args, "no_screenshots", False),
                "include_passwords": getattr(args, "include_passwords", False),
                "rolling_only": getattr(args, "fast", False),
                "only_urls": getattr(args, "only_url", []) or [],
            }
        )
    if command in {"restore", "duplicate"}:
        options.update(
            {
                "offline": getattr(args, "offline", "fallback"),
                "reload_after_storage": not getattr(args, "no_storage_reload", False),
                "launch_timeout": getattr(args, "launch_timeout", 20),
            }
        )
    if hasattr(args, "timeout"):
        options["timeout"] = args.timeout
    message = {
        "type": "command",
        "request_id": request_id,
        "command": command,
        "snapshot_id": getattr(args, "snapshot_id", None),
        "options": options,
    }
    try:
        for value in (hello, message):
            writer.write(json.dumps(value, separators=(",", ":")).encode() + b"\n")
        await writer.drain()
        while True:
            line = await asyncio.wait_for(reader.readline(), timeout=max(30, float(options.get("timeout", 180)) + 30))
            if not line:
                raise ConnectionError("Chromium session broker closed the connection")
            response = json.loads(line)
            if response.get("type") == "response" and response.get("request_id") == request_id:
                return response
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except (ConnectionError, BrokenPipeError):
            pass


def _add_capture_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--no-mhtml", action="store_true", help="do not archive page HTML/resources")
    parser.add_argument("--no-screenshots", action="store_true", help="do not capture active-tab fallback images")
    parser.add_argument(
        "--include-passwords",
        action="store_true",
        help="explicitly include password input values in the encrypted snapshot",
    )
    parser.add_argument(
        "--fast",
        action="store_true",
        help="commit the continuously encrypted rolling cache without a final full recapture",
    )
    parser.add_argument(
        "--only-url",
        action="append",
        default=[],
        metavar="URL",
        help="capture only an exact URL (repeatable; intended for scoped proof/recovery)",
    )
    parser.add_argument("--timeout", type=float, default=180, help="extension operation timeout in seconds")


def _add_restore_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--offline", choices=("fallback", "always", "never"), default="fallback")
    parser.add_argument("--no-storage-reload", action="store_true", help="do not reload after restoring web storage")
    parser.add_argument("--launch-timeout", type=float, default=20, help="seconds to wait for a relaunched browser")
    parser.add_argument("--timeout", type=float, default=180, help="extension operation timeout in seconds")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", help="override private broker socket")
    subparsers = parser.add_subparsers(dest="command", required=True)
    save = subparsers.add_parser("save", help="capture and encrypt all connected Chromium contexts")
    _add_capture_options(save)
    snapshot = subparsers.add_parser("snapshot", help="alias for save")
    _add_capture_options(snapshot)
    restore = subparsers.add_parser("restore", help="restore the latest or named encrypted snapshot")
    restore.add_argument("snapshot_id", nargs="?")
    _add_restore_options(restore)
    duplicate = subparsers.add_parser("duplicate", help="duplicate live windows or a named snapshot")
    duplicate.add_argument("snapshot_id", nargs="?")
    _add_capture_options(duplicate)
    # argparse cannot add --timeout twice; duplicate needs restore options except timeout.
    duplicate.add_argument("--offline", choices=("fallback", "always", "never"), default="fallback")
    duplicate.add_argument("--no-storage-reload", action="store_true")
    duplicate.add_argument("--launch-timeout", type=float, default=20)
    subparsers.add_parser("status", help="show connected regular/incognito extension contexts")
    subparsers.add_parser("list", help="list encrypted snapshots without exposing page data")
    subparsers.add_parser("shutdown", help="stop the per-user broker")
    daemon = subparsers.add_parser("daemon", help="run the broker in the foreground")
    daemon.add_argument("--foreground", action="store_true", help=argparse.SUPPRESS)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "daemon":
        from .daemon import main as daemon_main

        daemon_args = ["--socket", args.socket] if args.socket else []
        return daemon_main(daemon_args)
    command = "save" if args.command == "snapshot" else args.command
    try:
        response = asyncio.run(request(command, args))
    except Exception as exc:
        response = {"ok": False, "command": command, "error": str(exc), "managed_app_ids": MANAGED_APP_IDS}
    print(json.dumps(response, ensure_ascii=False, separators=(",", ":")))
    return 0 if response.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
