from __future__ import annotations

import base64
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from chromium_session.storage import KeyProvider, MAGIC, SnapshotError, SnapshotStore


class SnapshotStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "state"
        self.key = base64.urlsafe_b64encode(bytes(range(32))).decode()
        self.environment = patch.dict(
            os.environ,
            {
                "WIFI_POPUP_SESSION_KEY": self.key,
                "WIFI_POPUP_DISABLE_SECRET_SERVICE": "1",
            },
        )
        self.environment.start()

    def tearDown(self) -> None:
        self.environment.stop()
        self.temp.cleanup()

    def test_encrypted_round_trip_has_no_plaintext_secrets(self) -> None:
        store = SnapshotStore(self.root)
        payload = {
            "schema": 1,
            "snapshot_id": "test-snapshot",
            "created_at": "2026-07-10T00:00:00Z",
            "sections": [{"manifest": {"url": "https://private.example/form", "value": "secret form value"}}],
            "artifacts": {"test/page.mhtml": base64.b64encode(b"private html body").decode()},
        }
        path = store.save(payload)
        raw = path.read_bytes()
        self.assertTrue(raw.startswith(MAGIC))
        self.assertNotIn(b"private.example", raw)
        self.assertNotIn(b"secret form value", raw)
        self.assertNotIn(b"private html body", raw)
        self.assertEqual(store.load(), payload)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)

    def test_tampering_is_detected(self) -> None:
        store = SnapshotStore(self.root)
        path = store.save({"schema": 1, "snapshot_id": "tamper", "sections": [], "artifacts": {}})
        data = bytearray(path.read_bytes())
        data[-1] ^= 1
        path.write_bytes(data)
        with self.assertRaisesRegex(SnapshotError, "authentication failed"):
            store.load("tamper")

    def test_rejects_path_traversal(self) -> None:
        store = SnapshotStore(self.root)
        with self.assertRaises(SnapshotError):
            store.load("../elsewhere")

    def test_existing_fallback_key_is_migrated_without_changing_it(self) -> None:
        self.root.mkdir(parents=True)
        existing = b"E" * 32
        key_path = self.root / "snapshot.key"
        key_path.write_bytes(existing)
        encoded = base64.urlsafe_b64encode(existing).decode().rstrip("=")
        with patch.dict(os.environ, {"WIFI_POPUP_SESSION_KEY": "", "WIFI_POPUP_DISABLE_SECRET_SERVICE": ""}), patch.object(
            KeyProvider, "_secret_service_lookup", side_effect=[None, encoded]
        ), patch.object(KeyProvider, "_secret_service_store", return_value=True) as store_secret:
            key, source = KeyProvider(self.root).get()
        self.assertEqual(key, existing)
        self.assertEqual(source, "secret-service")
        self.assertFalse(key_path.exists())
        store_secret.assert_called_once_with(encoded)

    def test_mismatched_secret_never_replaces_existing_fallback_key(self) -> None:
        self.root.mkdir(parents=True)
        existing = b"F" * 32
        key_path = self.root / "snapshot.key"
        key_path.write_bytes(existing)
        other = base64.urlsafe_b64encode(b"X" * 32).decode()
        with patch.dict(os.environ, {"WIFI_POPUP_SESSION_KEY": "", "WIFI_POPUP_DISABLE_SECRET_SERVICE": ""}), patch.object(
            KeyProvider, "_secret_service_lookup", return_value=other
        ), patch.object(KeyProvider, "_secret_service_store") as store_secret:
            key, source = KeyProvider(self.root).get()
        self.assertEqual(key, existing)
        self.assertEqual(source, "private-key-file-access-control-only")
        self.assertTrue(key_path.exists())
        store_secret.assert_not_called()

    def test_locked_secret_service_fails_closed_for_existing_snapshots(self) -> None:
        self.root.mkdir(parents=True)
        (self.root / "existing.wsnap").write_bytes(b"encrypted-history")
        with patch.dict(
            os.environ,
            {"WIFI_POPUP_SESSION_KEY": "", "WIFI_POPUP_DISABLE_SECRET_SERVICE": ""},
        ), patch.object(KeyProvider, "_secret_service_lookup", return_value=None), patch.object(
            KeyProvider, "_secret_service_store"
        ) as store_secret:
            with self.assertRaisesRegex(SnapshotError, "key is unavailable"):
                KeyProvider(self.root).get()
        self.assertFalse((self.root / "snapshot.key").exists())
        store_secret.assert_not_called()

    def test_locked_secret_service_also_detects_encrypted_overlay_artifacts(self) -> None:
        self.root.mkdir(parents=True)
        (self.root / "screen.png.enc").write_bytes(b"encrypted-overlay")
        with patch.dict(
            os.environ,
            {"WIFI_POPUP_SESSION_KEY": "", "WIFI_POPUP_DISABLE_SECRET_SERVICE": ""},
        ), patch.object(KeyProvider, "_secret_service_lookup", return_value=None):
            with self.assertRaisesRegex(SnapshotError, "key is unavailable"):
                KeyProvider(self.root).get()


if __name__ == "__main__":
    unittest.main()
