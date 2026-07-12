"""Authenticated encrypted snapshot container.

The persistent file contains one AES-256-GCM ciphertext.  It has no plaintext
URL, cookie, HTML, or form-value index.  A desktop Secret Service value is used
when one already exists; otherwise a mode-0600 local key is created.  The local
key fallback protects snapshots from accidental disclosure and other users,
but full protection against disk theft requires an encrypted home filesystem.
"""

from __future__ import annotations

import base64
import gzip
import json
import os
import secrets
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .paths import ensure_private_dir, state_dir

MAGIC = b"WIFI-POPUP-CHROMIUM\x00v1\n"
AAD = b"wifi-popup/chromium-session/v1"


class SnapshotError(RuntimeError):
    """A snapshot could not be safely read or written."""


def _fsync_directory(path: Path) -> None:
    """Persist directory-entry changes before a power transition."""
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    descriptor = os.open(path, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _decode_key(value: str) -> bytes:
    value = value.strip()
    try:
        key = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except Exception as exc:
        raise SnapshotError("invalid base64 session key") from exc
    if len(key) != 32:
        raise SnapshotError("session key must decode to 32 bytes")
    return key


class KeyProvider:
    def __init__(self, root: Path) -> None:
        self.root = root

    def get(self) -> tuple[bytes, str]:
        configured = os.environ.get("WIFI_POPUP_SESSION_KEY")
        if configured:
            return _decode_key(configured), "environment"

        key_path = self.root / "snapshot.key"
        try:
            data = key_path.read_bytes()
        except FileNotFoundError:
            data = None
        if data is not None:
            if len(data) != 32:
                raise SnapshotError(f"invalid key file: {key_path}")
            key_path.chmod(0o600)
            # Never switch an existing snapshot collection to a newly created
            # Secret Service value.  Migrate this exact key, verify lookup,
            # and only then remove the fallback copy.
            secret = self._valid_secret_service_key()
            if secret == data:
                key_path.unlink()
                _fsync_directory(self.root)
                return data, "secret-service"
            if secret is None:
                encoded = base64.urlsafe_b64encode(data).decode().rstrip("=")
                if self._secret_service_store(encoded) and self._valid_secret_service_key() == data:
                    key_path.unlink()
                    _fsync_directory(self.root)
                    return data, "secret-service"
            return data, "private-key-file-access-control-only"

        secret = self._valid_secret_service_key()
        if secret is not None:
            return secret, "secret-service"

        # A missing Secret Service result is ambiguous: there may never have
        # been a key, or the service/keyring may merely be locked or offline.
        # Never create a split key history when encrypted snapshots already
        # exist.  Waiting for the original key is the only lossless choice.
        if any(self.root.glob("*.wsnap")) or any(self.root.glob("*.enc")):
            raise SnapshotError(
                "encrypted snapshots exist but their key is unavailable; "
                "unlock Secret Service or restore snapshot.key"
            )

        generated = secrets.token_bytes(32)
        encoded = base64.urlsafe_b64encode(generated).decode().rstrip("=")
        if self._secret_service_store(encoded) and self._valid_secret_service_key() == generated:
            return generated, "secret-service"

        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            view = memoryview(generated)
            while view:
                written = os.write(fd, view)
                if written <= 0:
                    raise SnapshotError("could not write snapshot key")
                view = view[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
        key_path.chmod(0o600)
        _fsync_directory(self.root)
        return generated, "private-key-file-access-control-only"

    def _valid_secret_service_key(self) -> bytes | None:
        secret = self._secret_service_lookup()
        if not secret:
            return None
        try:
            return _decode_key(secret)
        except SnapshotError:
            return None

    @staticmethod
    def _secret_service_lookup() -> str | None:
        if os.environ.get("WIFI_POPUP_DISABLE_SECRET_SERVICE") or not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            return None
        try:
            result = subprocess.run(
                [
                    "secret-tool",
                    "lookup",
                    "application",
                    "wifi-popup",
                    "purpose",
                    "chromium-snapshot",
                    "uid",
                    str(os.getuid()),
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=2,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return None
        return result.stdout.strip() if result.returncode == 0 else None

    @staticmethod
    def _secret_service_store(value: str) -> bool:
        if os.environ.get("WIFI_POPUP_DISABLE_SECRET_SERVICE") or not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            return False
        try:
            result = subprocess.run(
                [
                    "secret-tool",
                    "store",
                    "--label=wifi-popup Chromium snapshot key",
                    "application",
                    "wifi-popup",
                    "purpose",
                    "chromium-snapshot",
                    "uid",
                    str(os.getuid()),
                ],
                input=value + "\n",
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0


class SnapshotStore:
    def __init__(self, root: Path | None = None) -> None:
        self.root = ensure_private_dir(root or state_dir())
        self.key, self.key_source = KeyProvider(self.root).get()

    def save(self, payload: dict[str, Any], *, update_latest: bool = True) -> Path:
        snapshot_id = str(payload.get("snapshot_id", ""))
        if not snapshot_id or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for c in snapshot_id):
            raise SnapshotError("unsafe or empty snapshot id")
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        compressed = gzip.compress(raw, compresslevel=6, mtime=0)
        nonce = secrets.token_bytes(12)
        encrypted = AESGCM(self.key).encrypt(nonce, compressed, AAD)
        target = self.root / f"{snapshot_id}.wsnap"
        fd, temp_name = tempfile.mkstemp(prefix=".snapshot-", dir=self.root)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as output:
                output.write(MAGIC)
                output.write(nonce)
                output.write(encrypted)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temp_name, target)
            target.chmod(0o600)
            _fsync_directory(self.root)
            if update_latest:
                self._write_latest(snapshot_id)
        except Exception:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass
            raise
        return target

    def load(self, snapshot_id: str | None = None) -> dict[str, Any]:
        snapshot_id = snapshot_id or self.latest_id()
        path = self._resolve(snapshot_id)
        blob = path.read_bytes()
        if not blob.startswith(MAGIC) or len(blob) < len(MAGIC) + 13:
            raise SnapshotError(f"not a wifi-popup snapshot: {path}")
        offset = len(MAGIC)
        nonce, ciphertext = blob[offset : offset + 12], blob[offset + 12 :]
        try:
            compressed = AESGCM(self.key).decrypt(nonce, ciphertext, AAD)
            payload = json.loads(gzip.decompress(compressed))
        except Exception as exc:
            raise SnapshotError(f"snapshot authentication failed: {path}") from exc
        if payload.get("schema") != 1:
            raise SnapshotError(f"unsupported snapshot schema in {path}")
        return payload

    def latest_id(self) -> str:
        try:
            value = (self.root / "latest").read_text().strip()
        except FileNotFoundError as exc:
            raise SnapshotError("no Chromium snapshot has been saved") from exc
        self._resolve(value)
        return value

    def list(self, *, include_rolling: bool = False) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for path in sorted(self.root.glob("*.wsnap"), reverse=True):
            if path.stem.startswith("rolling-") and not include_rolling:
                continue
            try:
                payload = self.load(path.stem)
            except SnapshotError:
                continue
            result.append(
                {
                    "snapshot_id": payload.get("snapshot_id", path.stem),
                    "created_at": payload.get("created_at"),
                    "sections": len(payload.get("sections", [])),
                    "path": str(path),
                }
            )
        return result

    def delete(self, snapshot_id: str) -> None:
        """Remove a snapshot file if present. Used to evict stale rolling caches."""
        try:
            path = self._resolve(snapshot_id)
        except SnapshotError:
            return
        try:
            path.unlink()
            _fsync_directory(self.root)
        except FileNotFoundError:
            pass

    def _resolve(self, snapshot_id: str) -> Path:
        if not snapshot_id or Path(snapshot_id).name != snapshot_id:
            raise SnapshotError("unsafe snapshot id")
        path = self.root / (snapshot_id if snapshot_id.endswith(".wsnap") else f"{snapshot_id}.wsnap")
        if path.suffix != ".wsnap" or not path.is_file():
            raise SnapshotError(f"snapshot not found: {snapshot_id}")
        return path

    def _write_latest(self, snapshot_id: str) -> None:
        target = self.root / "latest"
        fd, temp_name = tempfile.mkstemp(prefix=".latest-", dir=self.root, text=True)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w") as output:
                output.write(snapshot_id + "\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(temp_name, target)
            target.chmod(0o600)
            _fsync_directory(self.root)
        except Exception:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass
            raise


def new_snapshot_id() -> str:
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return f"{now.lower()}-{secrets.token_hex(4)}"
