"""Same-UID session broker for Chromium extension contexts and CLI clients."""

from __future__ import annotations

import argparse
import asyncio
import base64
import copy
import fcntl
import hashlib
import json
import os
import shutil
import shlex
import socket
import stat
import struct
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import PROTOCOL_VERSION, __version__
from .paths import ensure_private_dir, runtime_dir, socket_path
from .storage import SnapshotError, SnapshotStore, new_snapshot_id

MANAGED_APP_IDS = ["chromium", "chromium-browser", "google-chrome", "google-chrome-stable"]
MAX_LINE = 2 * 1024 * 1024
MESSAGE_CHUNK = 192 * 1024


class BrokerError(RuntimeError):
    pass


def current_boot_id() -> str:
    """Stable identifier for the running kernel boot, or 'unknown'."""
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return "unknown"


def running_browser_roots() -> list[dict[str, Any]]:
    """Return same-user Chromium root processes, excluding renderers/helpers."""
    names = {"chromium", "chromium-browser", "chrome", "google-chrome", "google-chrome-stable", "brave", "brave-browser"}
    result: list[dict[str, Any]] = []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            status = (proc / "status").read_text()
            uid_line = next(line for line in status.splitlines() if line.startswith("Uid:"))
            if int(uid_line.split()[1]) != os.getuid():
                continue
            argv = [part.decode(errors="replace") for part in (proc / "cmdline").read_bytes().split(b"\0") if part]
        except (FileNotFoundError, PermissionError, ProcessLookupError, StopIteration, ValueError):
            continue
        if not argv or Path(argv[0]).name.lower() not in names:
            continue
        if any(arg.startswith("--type=") for arg in argv[1:]):
            continue
        result.append({"pid": int(proc.name), "executable": argv[0]})
    return result


@dataclass(eq=False)
class Peer:
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    uid: int
    peer_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    role: str = "unknown"
    context: str | None = None
    hello: dict[str, Any] = field(default_factory=dict)
    connected_at: float = field(default_factory=time.monotonic)
    write_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def send(self, value: dict[str, Any]) -> None:
        raw = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
        if len(raw) > MAX_LINE:
            raise BrokerError(f"broker message too large ({len(raw)} bytes)")
        async with self.write_lock:
            self.writer.write(raw + b"\n")
            await self.writer.drain()

    @property
    def browser(self) -> dict[str, Any]:
        value = self.hello.get("native_host")
        return value if isinstance(value, dict) else {}


class Broker:
    def __init__(self, path: Path | None = None, store: SnapshotStore | None = None) -> None:
        self._custom_socket_path = path is not None
        self.path = path or socket_path()
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self._lock_fd: int | None = None
        self._socket_identity: tuple[int, int] | None = None
        self.store = store or SnapshotStore()
        self.server: asyncio.AbstractServer | None = None
        self.peers: set[Peer] = set()
        self.pending: dict[str, asyncio.Queue[dict[str, Any]]] = {}
        self.capture_lock = asyncio.Lock()
        self.rolling_transfers: dict[str, dict[str, Any]] = {}
        self.rolling_cache: dict[str, dict[str, Any]] = {}
        self.boot_id = current_boot_id()
        self.started_at = datetime.now(timezone.utc).isoformat()
        self._stopping = asyncio.Event()
        self._load_rolling_cache()

    async def start(self) -> None:
        try:
            if self._custom_socket_path:
                # `--socket /tmp/name.sock` must never chmod an existing shared
                # parent such as /tmp.  A newly created dedicated parent is still
                # private.
                if not self.path.parent.exists():
                    self.path.parent.mkdir(mode=0o700, parents=True)
            else:
                ensure_private_dir(self.path.parent)
            self._acquire_instance_lock()
            if self.path.exists():
                try:
                    _reader, writer = await asyncio.wait_for(
                        asyncio.open_unix_connection(self.path), 0.25
                    )
                except (ConnectionRefusedError, FileNotFoundError):
                    metadata = os.lstat(self.path)
                    if not stat.S_ISSOCK(metadata.st_mode):
                        raise BrokerError(f"refusing non-socket broker path: {self.path}")
                    self.path.unlink()
                except (asyncio.TimeoutError, OSError) as exc:
                    raise BrokerError(
                        f"cannot safely claim existing broker socket {self.path}: {exc}"
                    ) from exc
                else:
                    writer.close()
                    await writer.wait_closed()
                    raise BrokerError(f"broker already running at {self.path}")
            self.server = await asyncio.start_unix_server(
                self._accept, path=self.path, limit=MAX_LINE
            )
            self.path.chmod(0o600)
            metadata = os.lstat(self.path)
            self._socket_identity = (metadata.st_dev, metadata.st_ino)
            restore_root = runtime_dir() / "restored"
            if restore_root.exists():
                shutil.rmtree(restore_root, ignore_errors=True)
            ensure_private_dir(restore_root)
        except BaseException:
            if self.server is not None:
                self.server.close()
                await self.server.wait_closed()
                self.server = None
            self._unlink_owned_socket()
            self._release_instance_lock()
            raise

    def _acquire_instance_lock(self) -> None:
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(self.lock_path, flags, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, BlockingIOError) as exc:
            os.close(descriptor)
            raise BrokerError(f"broker instance lock is held: {self.lock_path}") from exc
        self._lock_fd = descriptor

    def _release_instance_lock(self) -> None:
        descriptor, self._lock_fd = self._lock_fd, None
        if descriptor is None:
            return
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)

    def _unlink_owned_socket(self) -> None:
        if self._socket_identity is None:
            return
        try:
            metadata = os.lstat(self.path)
        except FileNotFoundError:
            return
        if (metadata.st_dev, metadata.st_ino) == self._socket_identity:
            self.path.unlink(missing_ok=True)
        self._socket_identity = None

    async def close(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()
        for peer in list(self.peers):
            peer.writer.close()
        self._unlink_owned_socket()
        self._release_instance_lock()
        self._stopping.set()

    async def serve(self) -> None:
        await self.start()
        assert self.server
        async with self.server:
            await self._stopping.wait()

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        sock = writer.get_extra_info("socket")
        uid = -1
        try:
            credentials = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            _, uid, _ = struct.unpack("3i", credentials)
        except (AttributeError, OSError, struct.error):
            pass
        if uid != os.getuid():
            writer.close()
            await writer.wait_closed()
            return
        peer = Peer(reader=reader, writer=writer, uid=uid)
        try:
            line = await asyncio.wait_for(reader.readline(), timeout=10)
            hello = self._decode_line(line)
            if hello.get("type") != "hello" or hello.get("role") not in {"cli", "extension"}:
                raise BrokerError("first message must identify a CLI or extension")
            peer.role = hello["role"]
            peer.context = hello.get("context")
            peer.hello = hello
            if peer.role == "extension" and peer.context not in {"regular", "incognito"}:
                raise BrokerError("extension context must be regular or incognito")
            self.peers.add(peer)
            await peer.send(
                {
                    "type": "hello_ack",
                    "protocol": PROTOCOL_VERSION,
                    "peer_id": peer.peer_id,
                    "version": __version__,
                }
            )
            while not reader.at_eof():
                line = await reader.readline()
                if not line:
                    break
                message = self._decode_line(line)
                if peer.role == "extension":
                    request_id = str(message.get("request_id", ""))
                    queue = self.pending.get(request_id)
                    if queue:
                        await queue.put(message)
                    else:
                        await self._handle_unsolicited_extension(peer, message)
                else:
                    if message.get("type") != "command":
                        await peer.send({"type": "error", "error": "expected command"})
                        continue
                    try:
                        result = await self.handle_command(message)
                        await peer.send({"type": "response", "request_id": message.get("request_id"), "ok": True, **result})
                    except Exception as exc:
                        await peer.send(
                            {
                                "type": "response",
                                "request_id": message.get("request_id"),
                                "ok": False,
                                "error": str(exc),
                                "managed_app_ids": MANAGED_APP_IDS,
                            }
                        )
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError, BrokenPipeError, BrokerError, json.JSONDecodeError, ValueError):
            pass
        finally:
            self.peers.discard(peer)
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, BrokenPipeError):
                pass

    @staticmethod
    def _decode_line(line: bytes) -> dict[str, Any]:
        if not line:
            raise BrokerError("empty broker message")
        if len(line) > MAX_LINE:
            raise BrokerError("broker message exceeds limit")
        value = json.loads(line)
        if not isinstance(value, dict):
            raise BrokerError("broker message must be an object")
        return value

    async def handle_command(self, message: dict[str, Any]) -> dict[str, Any]:
        command = message.get("command")
        options = message.get("options") if isinstance(message.get("options"), dict) else {}
        if command in {"save", "snapshot"}:
            async with self.capture_lock:
                return await self.capture(options)
        if command == "restore":
            return await self.restore(message.get("snapshot_id"), options)
        if command == "duplicate":
            snapshot_id = message.get("snapshot_id")
            if snapshot_id:
                return await self.restore(str(snapshot_id), {**options, "duplicate": True})
            async with self.capture_lock:
                captured = await self.capture(options)
            restored = await self.restore(captured["snapshot_id"], {**options, "duplicate": True})
            return {"command": "duplicate", "capture": captured, "restore": restored, "managed_app_ids": MANAGED_APP_IDS}
        if command == "status":
            extensions = [self._peer_description(p) for p in self._extension_peers()]
            return {
                "command": "status",
                "running": True,
                "socket": str(self.path),
                "started_at": self.started_at,
                "extensions": extensions,
                "rolling_contexts": len(self.rolling_cache),
                "managed_app_ids": MANAGED_APP_IDS,
                "encryption_key_source": self.store.key_source,
            }
        if command == "list":
            return {"command": "list", "snapshots": self.store.list(), "managed_app_ids": MANAGED_APP_IDS}
        if command == "shutdown":
            asyncio.get_running_loop().call_soon(asyncio.create_task, self.close())
            return {"command": "shutdown", "managed_app_ids": MANAGED_APP_IDS}
        raise BrokerError(f"unknown command: {command}")

    def _extension_peers(self) -> list[Peer]:
        return sorted((p for p in self.peers if p.role == "extension"), key=lambda p: p.connected_at)

    @staticmethod
    def _peer_description(peer: Peer) -> dict[str, Any]:
        browser = peer.browser
        return {
            "peer_id": peer.peer_id,
            "context": peer.context,
            "extension_version": peer.hello.get("extension_version"),
            "user_data_dir": browser.get("user_data_dir"),
            "profile_directory": browser.get("profile_directory"),
            "instance": browser.get("instance"),
        }

    def _unique_extension_peers(self) -> list[Peer]:
        latest: dict[tuple[Any, ...], Peer] = {}
        for peer in self._extension_peers():
            browser = peer.browser
            key = (
                peer.context,
                browser.get("instance"),
                browser.get("user_data_dir"),
                browser.get("profile_directory"),
            )
            latest[key] = peer
        return list(latest.values())

    async def capture(self, options: dict[str, Any]) -> dict[str, Any]:
        peers = self._unique_extension_peers()
        if options.get("rolling_only"):
            return self._save_rolling_snapshot()
        if not peers:
            browsers = running_browser_roots()
            if browsers:
                raise BrokerError(
                    "Chromium is running but the session extension is not connected; refusing to report a saved session"
                )
            if self.rolling_cache:
                return self._save_rolling_snapshot()
            return {
                "command": "save",
                "saved": False,
                "reason": "no Chromium process is running",
                "contexts": 0,
                "windows": 0,
                "tabs": 0,
                "artifacts": 0,
                "managed_app_ids": MANAGED_APP_IDS,
            }
        snapshot_id = new_snapshot_id()
        jobs = [self._capture_one(peer, snapshot_id, index, options) for index, peer in enumerate(peers)]
        captures = await asyncio.gather(*jobs, return_exceptions=True)
        sections: list[dict[str, Any]] = []
        artifacts: dict[str, str] = {}
        failed: list[str] = []
        warnings: list[str] = []
        for capture in captures:
            if isinstance(capture, BaseException):
                failed.append(str(capture))
                continue
            section, captured_artifacts = capture
            sections.append(section)
            warnings.extend(str(value) for value in section.get("errors", []))
            artifacts.update({name: base64.b64encode(data).decode() for name, data in captured_artifacts.items()})
        if not sections:
            raise BrokerError("all Chromium contexts failed capture: " + "; ".join(failed))
        payload = {
            "schema": 1,
            "snapshot_id": snapshot_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "sections": sections,
            "artifacts": artifacts,
            "capture_errors": failed,
        }
        path = self.store.save(payload)
        windows = sum(len(section.get("manifest", {}).get("windows", [])) for section in sections)
        tabs = sum(
            len(window.get("tabs", []))
            for section in sections
            for window in section.get("manifest", {}).get("windows", [])
        )
        managed_pids = sorted(
            {
                int(section.get("browser", {}).get("browser_pid"))
                for section in sections
                if str(section.get("browser", {}).get("browser_pid", "")).isdigit()
                and int(section.get("browser", {}).get("browser_pid")) > 1
            }
        )
        windows_by_pid: dict[int, int] = {}
        for section in sections:
            raw_pid = section.get("browser", {}).get("browser_pid")
            if not str(raw_pid or "").isdigit() or int(raw_pid) <= 1:
                continue
            pid = int(raw_pid)
            windows_by_pid[pid] = windows_by_pid.get(pid, 0) + len(
                section.get("manifest", {}).get("windows", [])
            )
        managed_instances = sorted(
            {str(section["browser"]["instance"]) for section in sections if section.get("browser", {}).get("instance")}
        )
        managed_user_data_dirs = sorted(
            {
                str(section["browser"]["user_data_dir"])
                for section in sections
                if section.get("browser", {}).get("user_data_dir")
            }
        )
        return {
            "command": "save",
            "saved": True,
            "snapshot_id": snapshot_id,
            "path": str(path),
            "contexts": len(sections),
            "windows": windows,
            "tabs": tabs,
            "artifacts": len(artifacts),
            "warnings": failed + warnings,
            "encrypted": True,
            "encryption_key_source": self.store.key_source,
            "managed_app_ids": MANAGED_APP_IDS,
            "managed_browser_pids": managed_pids,
            "managed_browser_window_counts": [
                {"pid": pid, "windows": windows_by_pid[pid]}
                for pid in sorted(windows_by_pid)
            ],
            "managed_instances": managed_instances,
            "managed_user_data_dirs": managed_user_data_dirs,
            "scope": {"only_urls": options.get("only_urls", [])},
        }

    def _rolling_identity(self, peer: Peer) -> str:
        browser = peer.browser
        value = json.dumps(
            [peer.context, browser.get("instance"), browser.get("user_data_dir"), browser.get("profile_directory")],
            separators=(",", ":"),
        )
        return hashlib.sha256(value.encode()).hexdigest()[:16]

    def _load_rolling_cache(self) -> None:
        try:
            items = self.store.list(include_rolling=True)
        except Exception:
            return
        for item in items:
            snapshot_id = str(item.get("snapshot_id", ""))
            if not snapshot_id.startswith("rolling-"):
                continue
            try:
                payload = self.store.load(snapshot_id)
            except SnapshotError:
                continue
            # A rolling snapshot is a live, in-session incremental buffer. One
            # written under a previous boot describes tabs that are no longer
            # open; adopting it makes a later capture (when the extension is not
            # connected) commit and then "restore" pages from a session that
            # ended long ago. Only continue a rolling buffer from the current
            # boot, and drop the stale files so they can never be replayed.
            if payload.get("boot_id") != self.boot_id:
                self.store.delete(snapshot_id)
                continue
            self.rolling_cache[snapshot_id.removeprefix("rolling-")] = payload

    async def _handle_unsolicited_extension(self, peer: Peer, message: dict[str, Any]) -> None:
        kind = message.get("type")
        request_id = str(message.get("request_id", ""))
        if kind == "rolling_remove":
            await self._remove_rolling_tab(peer, message.get("tab_id"))
            return
        if kind == "rolling_begin":
            self.rolling_transfers[request_id] = {
                "peer": peer,
                "manifest_parts": [],
                "artifact_parts": {},
                "artifacts": {},
                "meta": message,
            }
            return
        transfer = self.rolling_transfers.get(request_id)
        if not transfer or transfer.get("peer") is not peer:
            return
        if kind == "rolling_manifest_begin":
            transfer["manifest_parts"] = []
        elif kind == "rolling_manifest_chunk":
            transfer["manifest_parts"].append(base64.b64decode(message.get("data", ""), validate=True))
        elif kind == "artifact_begin":
            name = self._safe_artifact_name(message.get("path"), f"rolling-{peer.context}")
            transfer["artifact_parts"][name] = []
        elif kind == "artifact_chunk":
            name = self._safe_artifact_name(message.get("path"), f"rolling-{peer.context}")
            if name in transfer["artifact_parts"]:
                transfer["artifact_parts"][name].append(base64.b64decode(message.get("data", ""), validate=True))
        elif kind == "artifact_end":
            name = self._safe_artifact_name(message.get("path"), f"rolling-{peer.context}")
            transfer["artifacts"][name] = b"".join(transfer["artifact_parts"].pop(name, []))
        elif kind == "rolling_result":
            self.rolling_transfers.pop(request_id, None)
            if not transfer["manifest_parts"]:
                return
            manifest = json.loads(b"".join(transfer["manifest_parts"]))
            await self._merge_rolling(peer, manifest, transfer["artifacts"], message.get("errors", []))

    async def _merge_rolling(
        self, peer: Peer, manifest: dict[str, Any], artifacts: dict[str, bytes], errors: list[Any]
    ) -> None:
        identity = self._rolling_identity(peer)
        snapshot_id = f"rolling-{identity}"
        payload = self.rolling_cache.get(identity)
        if not payload:
            payload = {
                "schema": 1,
                "snapshot_id": snapshot_id,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "boot_id": self.boot_id,
                "rolling": True,
                "sections": [
                    {
                        "section_id": f"rolling-{peer.context}",
                        "context": peer.context,
                        "browser": peer.browser,
                        "manifest": {"schema": 1, "context": peer.context, "windows": [], "cookie_stores": []},
                        "errors": [],
                    }
                ],
                "artifacts": {},
            }
            self.rolling_cache[identity] = payload
        payload["created_at"] = datetime.now(timezone.utc).isoformat()
        section = payload["sections"][0]
        section["browser"] = peer.browser
        section["errors"] = [str(value) for value in errors]
        destination_windows = section["manifest"].setdefault("windows", [])
        for incoming_window in manifest.get("windows", []):
            destination = next((w for w in destination_windows if w.get("id") == incoming_window.get("id")), None)
            if destination is None:
                destination = {**incoming_window, "tabs": []}
                destination_windows.append(destination)
            else:
                for key, value in incoming_window.items():
                    if key != "tabs":
                        destination[key] = value
            tabs = destination.setdefault("tabs", [])
            for incoming_tab in incoming_window.get("tabs", []):
                old = next((t for t in tabs if t.get("id") == incoming_tab.get("id")), None)
                if old:
                    # A lightweight form checkpoint should retain the last MHTML/PNG
                    # for the same URL until a navigation/deactivation refreshes it.
                    if old.get("url") == incoming_tab.get("url"):
                        for field in ("mhtml_artifact", "screenshot_artifact"):
                            if field not in incoming_tab and field in old:
                                incoming_tab[field] = old[field]
                    tabs.remove(old)
                tabs.append(incoming_tab)
        payload_artifacts = payload.setdefault("artifacts", {})
        payload_artifacts.update({name: base64.b64encode(data).decode() for name, data in artifacts.items()})
        await asyncio.to_thread(self.store.save, payload, update_latest=False)

    async def _remove_rolling_tab(self, peer: Peer, tab_id: Any) -> None:
        identity = self._rolling_identity(peer)
        payload = self.rolling_cache.get(identity)
        if not payload:
            return
        changed = False
        references: set[str] = set()
        for section in payload.get("sections", []):
            for window in section.get("manifest", {}).get("windows", []):
                kept = []
                for tab in window.get("tabs", []):
                    if tab.get("id") == tab_id:
                        changed = True
                        references.update(
                            str(tab[field]) for field in ("mhtml_artifact", "screenshot_artifact") if tab.get(field)
                        )
                    else:
                        kept.append(tab)
                window["tabs"] = kept
        if changed:
            for name in references:
                payload.get("artifacts", {}).pop(name, None)
            await asyncio.to_thread(self.store.save, payload, update_latest=False)

    def _save_rolling_snapshot(self) -> dict[str, Any]:
        if not self.rolling_cache:
            raise BrokerError("no encrypted rolling Chromium checkpoint is available")
        snapshot_id = new_snapshot_id()
        sections: list[dict[str, Any]] = []
        artifacts: dict[str, str] = {}
        for identity, rolling in self.rolling_cache.items():
            for section_index, section in enumerate(rolling.get("sections", [])):
                copied = copy.deepcopy(section)
                old_prefix = str(copied.get("section_id", f"rolling-{section_index}"))
                new_prefix = f"section-{len(sections)}-{copied.get('context', 'regular')}"
                copied["section_id"] = new_prefix
                # Artifact names can stay rolling-prefixed; they remain internal,
                # validated keys in this authenticated snapshot.
                sections.append(copied)
            artifacts.update(rolling.get("artifacts", {}))
        payload = {
            "schema": 1,
            "snapshot_id": snapshot_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "sections": sections,
            "artifacts": artifacts,
            "capture_errors": ["saved from encrypted rolling cache; cookies may be older than live browser state"],
        }
        path = self.store.save(payload)
        windows = sum(len(s.get("manifest", {}).get("windows", [])) for s in sections)
        tabs = sum(len(w.get("tabs", [])) for s in sections for w in s.get("manifest", {}).get("windows", []))
        managed_pids = sorted(
            {
                int(section.get("browser", {}).get("browser_pid"))
                for section in sections
                if str(section.get("browser", {}).get("browser_pid", "")).isdigit()
                and int(section.get("browser", {}).get("browser_pid")) > 1
            }
        )
        windows_by_pid: dict[int, int] = {}
        for section in sections:
            raw_pid = section.get("browser", {}).get("browser_pid")
            if not str(raw_pid or "").isdigit() or int(raw_pid) <= 1:
                continue
            pid = int(raw_pid)
            windows_by_pid[pid] = windows_by_pid.get(pid, 0) + len(
                section.get("manifest", {}).get("windows", [])
            )
        return {
            "command": "save",
            "saved": True,
            "snapshot_id": snapshot_id,
            "path": str(path),
            "contexts": len(sections),
            "windows": windows,
            "tabs": tabs,
            "artifacts": len(artifacts),
            "warnings": payload["capture_errors"],
            "encrypted": True,
            "rolling_cache": True,
            "encryption_key_source": self.store.key_source,
            "managed_app_ids": MANAGED_APP_IDS,
            "managed_browser_pids": managed_pids,
            "managed_browser_window_counts": [
                {"pid": pid, "windows": windows_by_pid[pid]}
                for pid in sorted(windows_by_pid)
            ],
        }

    async def _capture_one(
        self, peer: Peer, snapshot_id: str, index: int, options: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, bytes]]:
        request_id = uuid.uuid4().hex
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.pending[request_id] = queue
        prefix = f"section-{index}-{peer.context}"
        artifacts: dict[str, bytes] = {}
        artifact_parts: dict[str, list[bytes]] = {}
        manifest_parts: list[bytes] = []
        errors: list[str] = []
        timeout = float(options.get("timeout", 180))
        deadline = time.monotonic() + max(10, min(timeout, 900))
        try:
            await peer.send(
                {
                    "type": "command",
                    "command": "capture",
                    "request_id": request_id,
                    "snapshot_id": snapshot_id,
                    "artifact_prefix": prefix,
                    "options": {
                        "include_mhtml": options.get("include_mhtml", True),
                        "include_screenshots": options.get("include_screenshots", True),
                        # Omission must be the conservative path even for a
                        # hand-written/native protocol client.
                        "include_passwords": options.get("include_passwords", False),
                        "only_urls": options.get("only_urls", []),
                    },
                }
            )
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise BrokerError(f"capture timed out in {peer.context} context")
                message = await asyncio.wait_for(queue.get(), remaining)
                kind = message.get("type")
                if kind == "capture_manifest_begin":
                    manifest_parts = []
                elif kind == "capture_manifest_chunk":
                    manifest_parts.append(base64.b64decode(message.get("data", ""), validate=True))
                elif kind == "artifact_begin":
                    name = self._safe_artifact_name(message.get("path"), prefix)
                    artifact_parts[name] = []
                elif kind == "artifact_chunk":
                    name = self._safe_artifact_name(message.get("path"), prefix)
                    if name not in artifact_parts:
                        raise BrokerError(f"artifact chunk before begin: {name}")
                    artifact_parts[name].append(base64.b64decode(message.get("data", ""), validate=True))
                elif kind == "artifact_end":
                    name = self._safe_artifact_name(message.get("path"), prefix)
                    artifacts[name] = b"".join(artifact_parts.pop(name, []))
                elif kind == "capture_result":
                    errors.extend(str(x) for x in message.get("errors", []))
                    if not manifest_parts:
                        raise BrokerError(f"{peer.context} capture returned no manifest")
                    manifest = json.loads(b"".join(manifest_parts))
                    section = {
                        "section_id": prefix,
                        "context": peer.context,
                        "browser": peer.browser,
                        "manifest": manifest,
                        "errors": errors,
                    }
                    return section, artifacts
                elif kind == "capture_error":
                    raise BrokerError(str(message.get("error", "extension capture failed")))
        finally:
            self.pending.pop(request_id, None)

    @staticmethod
    def _safe_artifact_name(value: Any, prefix: str) -> str:
        name = str(value or "")
        path = Path(name)
        if not name.startswith(prefix + "/") or path.is_absolute() or ".." in path.parts:
            raise BrokerError(f"unsafe artifact path: {name}")
        return name

    async def restore(self, snapshot_id: Any, options: dict[str, Any]) -> dict[str, Any]:
        try:
            payload = self.store.load(str(snapshot_id) if snapshot_id else None)
        except SnapshotError as exc:
            if not snapshot_id and "no Chromium snapshot has been saved" in str(exc):
                return {
                    "command": "restore",
                    "restored": False,
                    "reason": "no Chromium snapshot has been saved",
                    "contexts": 0,
                    "windows": 0,
                    "tabs": 0,
                    "managed_app_ids": MANAGED_APP_IDS,
                }
            raise
        sections = payload.get("sections", [])
        if not sections:
            raise BrokerError("snapshot contains no browser contexts")
        await self._ensure_restore_clients(sections, float(options.get("launch_timeout", 20)))
        restored: list[dict[str, Any]] = []
        failed: list[str] = []
        for section in sections:
            peer = self._find_peer(section)
            if not peer:
                failed.append(f"no {section.get('context')} extension context for {section.get('section_id')}")
                continue
            try:
                result = await self._restore_one(peer, section, payload, options)
                restored.append(result)
            except Exception as exc:
                failed.append(f"{section.get('section_id')}: {exc}")
        if not restored:
            raise BrokerError("all Chromium contexts failed restore: " + "; ".join(failed))
        return {
            "command": "restore",
            "restored": True,
            "snapshot_id": payload.get("snapshot_id"),
            "contexts": len(restored),
            "windows": sum(int(x.get("windows", 0)) for x in restored),
            "tabs": sum(int(x.get("tabs", 0)) for x in restored),
            "warnings": failed + [warning for x in restored for warning in x.get("errors", [])],
            "ephemeral_archives": sum(
                int(item.get("ephemeral_archives", 0) or 0) for item in restored
            ),
            "duplicate": bool(options.get("duplicate", False)),
            "managed_app_ids": MANAGED_APP_IDS,
        }

    async def _ensure_restore_clients(self, sections: list[dict[str, Any]], timeout: float) -> None:
        if all(self._find_peer(section) for section in sections):
            return
        launched: set[tuple[Any, ...]] = set()
        for section in sections:
            if self._find_peer(section):
                continue
            browser = section.get("browser", {})
            key = (browser.get("instance"), browser.get("user_data_dir"), browser.get("profile_directory"))
            if key not in launched and not self._has_matching_browser_peer(section):
                self._launch_browser(browser)
                launched.add(key)
        deadline = time.monotonic() + max(1, min(timeout, 120))
        incognito_requested = any(s.get("context") == "incognito" for s in sections)
        bootstrapped = False
        while time.monotonic() < deadline:
            if all(self._find_peer(section) for section in sections):
                return
            if incognito_requested and not bootstrapped:
                regular = next((p for p in self._extension_peers() if p.context == "regular"), None)
                if regular:
                    try:
                        await regular.send(
                            {
                                "type": "command",
                                "command": "ensure_incognito",
                                "request_id": uuid.uuid4().hex,
                            }
                        )
                        bootstrapped = True
                    except (ConnectionError, BrokerError):
                        pass
            await asyncio.sleep(0.2)

    def _has_matching_browser_peer(self, section: dict[str, Any]) -> bool:
        browser = section.get("browser", {})
        for peer in self._extension_peers():
            other = peer.browser
            if browser.get("user_data_dir") and other.get("user_data_dir") == browser.get("user_data_dir"):
                return True
            if browser.get("instance") and other.get("instance") == browser.get("instance"):
                return True
        return False

    def _find_peer(self, section: dict[str, Any]) -> Peer | None:
        context = section.get("context")
        browser = section.get("browser", {})
        candidates = [p for p in self._extension_peers() if p.context == context]
        if not candidates:
            return None
        instance = browser.get("instance")
        user_data_dir = browser.get("user_data_dir")
        profile = browser.get("profile_directory")
        for peer in reversed(candidates):
            other = peer.browser
            if instance and other.get("instance") == instance:
                return peer
            if user_data_dir and other.get("user_data_dir") == user_data_dir and other.get("profile_directory") == profile:
                return peer
        return candidates[-1] if not (instance or user_data_dir) else None

    @staticmethod
    def _launch_browser(browser: dict[str, Any]) -> None:
        configured = os.environ.get("WIFI_POPUP_CHROMIUM_COMMAND")
        if configured:
            argv = shlex.split(configured)
        else:
            original = browser.get("argv") if isinstance(browser.get("argv"), list) else []
            executable = str(original[0]) if original else shutil.which("chromium") or "chromium"
            name = Path(executable).name.lower()
            if not any(token in name for token in ("chromium", "chrome", "brave")):
                raise BrokerError(f"refusing saved non-browser executable: {executable}")
            allowed = (
                "--user-data-dir=",
                "--profile-directory=",
                "--load-extension=",
                "--disable-extensions-except=",
                "--ozone-platform=",
                "--enable-features=",
                "--disable-features=",
            )
            preserved = [arg for arg in original[1:] if any(arg.startswith(prefix) for prefix in allowed)]
            if browser.get("user_data_dir") and not any(arg.startswith("--user-data-dir=") for arg in preserved):
                preserved.append(f"--user-data-dir={browser['user_data_dir']}")
            if browser.get("profile_directory") and not any(arg.startswith("--profile-directory=") for arg in preserved):
                preserved.append(f"--profile-directory={browser['profile_directory']}")
            launcher = Path(__file__).resolve().parent / "bin" / "chromium-with-session"
            argv = [str(launcher), *preserved]
        if not argv:
            raise BrokerError("empty Chromium launch command")
        if not any(arg == "--no-first-run" for arg in argv):
            argv.append("--no-first-run")
        argv.append("about:blank")
        env = os.environ.copy()
        if not configured:
            env["WIFI_POPUP_CHROMIUM_BIN"] = executable
        if browser.get("instance"):
            env["WIFI_POPUP_BROWSER_INSTANCE"] = str(browser["instance"])
        subprocess.Popen(
            argv,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )

    async def _restore_one(
        self, peer: Peer, section: dict[str, Any], payload: dict[str, Any], options: dict[str, Any]
    ) -> dict[str, Any]:
        request_id = uuid.uuid4().hex
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.pending[request_id] = queue
        manifest = self._manifest_with_offline_urls(section, payload)
        raw = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode()
        timeout = max(10, min(float(options.get("timeout", 180)), 900))
        try:
            await peer.send(
                {
                    "type": "restore_begin",
                    "request_id": request_id,
                    "encoding": "base64-json",
                    "duplicate": bool(options.get("duplicate", False)),
                    "offline": options.get("offline", "fallback"),
                    "reload_after_storage": options.get("reload_after_storage", True),
                }
            )
            for sequence, offset in enumerate(range(0, len(raw), MESSAGE_CHUNK)):
                await peer.send(
                    {
                        "type": "restore_manifest_chunk",
                        "request_id": request_id,
                        "seq": sequence,
                        "data": base64.b64encode(raw[offset : offset + MESSAGE_CHUNK]).decode(),
                    }
                )
            await peer.send({"type": "restore_commit", "request_id": request_id})
            deadline = time.monotonic() + timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise BrokerError(f"restore timed out in {peer.context} context")
                message = await asyncio.wait_for(queue.get(), remaining)
                if message.get("type") == "restore_result":
                    return {
                        "context": peer.context,
                        "windows": message.get("windows", 0),
                        "tabs": message.get("tabs", 0),
                        "errors": [str(x) for x in message.get("errors", [])],
                        "ephemeral_archives": int(message.get("ephemeral_archives", 0) or 0),
                    }
                if message.get("type") == "restore_error":
                    raise BrokerError(str(message.get("error", "extension restore failed")))
        finally:
            self.pending.pop(request_id, None)

    def _manifest_with_offline_urls(self, section: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        manifest = copy.deepcopy(section.get("manifest", {}))
        artifacts = payload.get("artifacts", {})
        root = ensure_private_dir(runtime_dir() / "restored" / str(payload.get("snapshot_id")))
        for window in manifest.get("windows", []):
            for tab in window.get("tabs", []):
                name = tab.get("mhtml_artifact")
                encoded = artifacts.get(name) if name else None
                if not encoded:
                    continue
                data = base64.b64decode(encoded, validate=True)
                filename = f"{uuid.uuid4().hex}.mhtml"
                path = root / filename
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                try:
                    view = memoryview(data)
                    while view:
                        written = os.write(fd, view)
                        if written <= 0:
                            raise BrokerError(f"could not materialize offline archive: {path}")
                        view = view[written:]
                    os.fsync(fd)
                finally:
                    os.close(fd)
                tab["offline_url"] = path.as_uri()
        return manifest


async def _run(path: Path | None = None) -> int:
    broker = Broker(path=path)
    loop = asyncio.get_running_loop()
    for signal_name in ("SIGTERM", "SIGINT"):
        signal_value = getattr(__import__("signal"), signal_name)
        try:
            loop.add_signal_handler(signal_value, lambda: asyncio.create_task(broker.close()))
        except NotImplementedError:
            pass
    try:
        await broker.serve()
    except BrokerError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", type=Path, help="override broker socket path")
    args = parser.parse_args(argv)
    return asyncio.run(_run(args.socket))


if __name__ == "__main__":
    raise SystemExit(main())
