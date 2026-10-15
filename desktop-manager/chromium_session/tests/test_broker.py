from __future__ import annotations

import asyncio
import base64
import json
import os
import socket
import stat
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from chromium_session.daemon import Broker, BrokerError
from chromium_session.storage import SnapshotStore


async def send(writer: asyncio.StreamWriter, value: dict) -> None:
    writer.write(json.dumps(value, separators=(",", ":")).encode() + b"\n")
    await writer.drain()


async def receive(reader: asyncio.StreamReader) -> dict:
    return json.loads(await asyncio.wait_for(reader.readline(), 5))


class BrokerIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.environment = patch.dict(
            os.environ,
            {
                "WIFI_POPUP_SESSION_KEY": base64.urlsafe_b64encode(b"K" * 32).decode(),
                "WIFI_POPUP_DISABLE_SECRET_SERVICE": "1",
                "XDG_RUNTIME_DIR": self.temp.name,
            },
        )
        self.environment.start()
        # An explicit socket path may live in an existing shared directory;
        # starting the broker must not change that directory's permissions.
        Path(self.temp.name).chmod(0o755)
        self.socket = Path(self.temp.name) / "broker.sock"
        self.store = SnapshotStore(Path(self.temp.name) / "state")
        self.broker = Broker(self.socket, self.store)
        await self.broker.start()
        self.assertEqual(stat.S_IMODE(Path(self.temp.name).stat().st_mode), 0o755)
        self.extension_reader, self.extension_writer = await asyncio.open_unix_connection(self.socket)
        await send(
            self.extension_writer,
            {
                "type": "hello",
                "role": "extension",
                "context": "regular",
                "native_host": {
                    "instance": "unit-test",
                    "user_data_dir": "/tmp/unit-test-chrome",
                    "argv": ["/usr/bin/chromium", "--user-data-dir=/tmp/unit-test-chrome"],
                    "browser_pid": 4242,
                },
            },
        )
        self.assertEqual((await receive(self.extension_reader))["type"], "hello_ack")
        self.restored_manifests: list[dict] = []
        self.capture_messages: list[dict] = []
        self.fake_task = asyncio.create_task(self._fake_extension())

    async def asyncTearDown(self) -> None:
        self.fake_task.cancel()
        try:
            await self.fake_task
        except asyncio.CancelledError:
            pass
        self.extension_writer.close()
        await self.extension_writer.wait_closed()
        await self.broker.close()
        self.environment.stop()
        self.temp.cleanup()

    async def _fake_extension(self) -> None:
        transfers: dict[str, list[bytes]] = {}
        while True:
            message = await receive(self.extension_reader)
            request_id = message.get("request_id")
            if message.get("command") == "capture":
                self.capture_messages.append(message)
                prefix = message["artifact_prefix"]
                artifact = b"MIME-Version: 1.0\r\nprivate saved HTML"
                path = f"{prefix}/window-1/tab-2.mhtml"
                await send(self.extension_writer, {"type": "artifact_begin", "request_id": request_id, "path": path})
                await send(
                    self.extension_writer,
                    {
                        "type": "artifact_chunk",
                        "request_id": request_id,
                        "path": path,
                        "seq": 0,
                        "data": base64.b64encode(artifact).decode(),
                    },
                )
                await send(self.extension_writer, {"type": "artifact_end", "request_id": request_id, "path": path})
                manifest = {
                    "schema": 1,
                    "context": "regular",
                    "windows": [
                        {
                            "id": 1,
                            "state": "normal",
                            "tabs": [
                                {
                                    "id": 2,
                                    "url": "https://example.test/form",
                                    "frames": [{"url": "https://example.test/form", "fields": [{"value": "half filled"}]}],
                                    "mhtml_artifact": path,
                                }
                            ],
                        }
                    ],
                    "cookie_stores": [],
                }
                raw = json.dumps(manifest, separators=(",", ":")).encode()
                await send(self.extension_writer, {"type": "capture_manifest_begin", "request_id": request_id})
                await send(
                    self.extension_writer,
                    {
                        "type": "capture_manifest_chunk",
                        "request_id": request_id,
                        "seq": 0,
                        "data": base64.b64encode(raw).decode(),
                    },
                )
                await send(self.extension_writer, {"type": "capture_result", "request_id": request_id, "errors": []})
            elif message.get("type") == "restore_begin":
                transfers[request_id] = []
            elif message.get("type") == "restore_manifest_chunk":
                transfers[request_id].append(base64.b64decode(message["data"]))
            elif message.get("type") == "restore_commit":
                restored = json.loads(b"".join(transfers.pop(request_id)))
                self.restored_manifests.append(restored)
                await send(
                    self.extension_writer,
                    {
                        "type": "restore_result",
                        "request_id": request_id,
                        "windows": 1,
                        "tabs": 1,
                        "errors": [],
                        "ephemeral_archives": sum(
                            bool(tab.get("archive_preferred"))
                            for window in restored.get("windows", [])
                            for tab in window.get("tabs", [])
                        ),
                    },
                )

    async def _command(
        self,
        command: str,
        snapshot_id: str | None = None,
        options: dict | None = None,
    ) -> dict:
        reader, writer = await asyncio.open_unix_connection(self.socket)
        await send(writer, {"type": "hello", "role": "cli"})
        self.assertEqual((await receive(reader))["type"], "hello_ack")
        request_id = uuid.uuid4().hex
        await send(
            writer,
            {
                "type": "command",
                "request_id": request_id,
                "command": command,
                "snapshot_id": snapshot_id,
                "options": options or {"timeout": 5},
            },
        )
        response = await receive(reader)
        writer.close()
        await writer.wait_closed()
        return response

    async def test_save_encrypts_streamed_artifact_and_latest_restore_replays_manifest(self) -> None:
        saved = await self._command("save")
        self.assertTrue(saved["ok"], saved)
        self.assertEqual(saved["windows"], 1)
        self.assertEqual(saved["tabs"], 1)
        self.assertEqual(saved["managed_browser_pids"], [4242])
        self.assertEqual(
            saved["managed_browser_window_counts"], [{"pid": 4242, "windows": 1}]
        )
        self.assertEqual(saved["managed_instances"], ["unit-test"])
        self.assertEqual(saved["managed_user_data_dirs"], ["/tmp/unit-test-chrome"])
        raw = Path(saved["path"]).read_bytes()
        self.assertNotIn(b"example.test", raw)
        self.assertNotIn(b"half filled", raw)
        self.assertNotIn(b"private saved HTML", raw)

        restored = await self._command("restore")
        self.assertTrue(restored["ok"], restored)
        self.assertEqual(restored["windows"], 1)
        self.assertEqual(restored["tabs"], 1)
        self.assertEqual(self.restored_manifests[-1]["windows"][0]["tabs"][0]["url"], "https://example.test/form")
        offline_url = self.restored_manifests[-1]["windows"][0]["tabs"][0]["offline_url"]
        self.assertTrue(offline_url.startswith("file://"))

    async def test_duplicate_is_capture_then_non_destructive_restore(self) -> None:
        result = await self._command("duplicate")
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["restore"]["duplicate"])
        self.assertEqual(result["restore"]["tabs"], 1)

    async def test_ephemeral_archive_count_is_propagated(self) -> None:
        saved = await self._command("save")
        payload = self.store.load(saved["snapshot_id"])
        payload["sections"][0]["manifest"]["windows"][0]["tabs"][0][
            "archive_preferred"
        ] = True
        self.store.save(payload)
        restored = await self._command("restore", saved["snapshot_id"])
        self.assertEqual(restored["ephemeral_archives"], 1)

    async def test_exact_url_scope_is_forwarded_to_extension(self) -> None:
        url = "https://chatgpt.com/?temporary-chat=true"
        saved = await self._command(
            "save", options={"timeout": 5, "only_urls": [url]}
        )
        self.assertTrue(saved["ok"], saved)
        self.assertEqual(self.capture_messages[-1]["options"]["only_urls"], [url])
        self.assertEqual(saved["scope"]["only_urls"], [url])

    async def test_instance_lock_prevents_a_second_broker_from_replacing_socket(self) -> None:
        original_identity = self.socket.stat().st_ino
        second = Broker(self.socket, self.store)
        with self.assertRaisesRegex(BrokerError, "instance lock is held"):
            await second.start()
        self.assertEqual(self.socket.stat().st_ino, original_identity)
        reader, writer = await asyncio.open_unix_connection(self.socket)
        writer.close()
        await writer.wait_closed()

    async def test_old_close_never_unlinks_a_replacement_socket(self) -> None:
        # Model the race which previously left several live brokers bound to
        # different inodes with the same pathname.
        old_identity = self.broker._socket_identity
        self.assertIsNotNone(old_identity)
        replacement_path = Path(self.temp.name) / "replacement.sock"
        replacement = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            replacement.bind(str(replacement_path))
            replacement_inode = replacement_path.stat().st_ino
            stale = Broker(replacement_path, self.store)
            stale._socket_identity = old_identity
            stale._unlink_owned_socket()
            self.assertTrue(replacement_path.exists())
            self.assertEqual(replacement_path.stat().st_ino, replacement_inode)
        finally:
            replacement.close()
            replacement_path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
