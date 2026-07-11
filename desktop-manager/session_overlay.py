#!/usr/bin/env python3
"""Encrypted screenshot veil for perceived-instant Sway session restore.

``save`` captures each active output after the power popup has hidden.  PNGs
are encrypted before leaving ``$XDG_RUNTIME_DIR``.  ``restore`` starts a
layer-shell process which paints those screenshots immediately and fades them
once the saved number of application windows has returned (or after a bounded
timeout).  It is visual continuity only; interaction resumes as real windows
appear underneath.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import tempfile
import time
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from chromium_session.storage import KeyProvider


APP_NAME = "wifi-popup"
MAGIC = b"WIFI-POPUP-OVERLAY\x00v1\n"
SKIP_IDENTITIES = (
    "waybar",
    "swaybg",
    "swaynag",
    "wifi-popup",
    "clipboard_popup",
    "session-restore-overlay",
)


def state_dir() -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    return base / APP_NAME / "overlay"


def runtime_dir() -> Path:
    base = Path(os.environ.get("XDG_RUNTIME_DIR", f"/tmp/{APP_NAME}-{os.getuid()}"))
    return base / APP_NAME / "overlay"


def private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path


def fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def atomic_bytes(path: Path, body: bytes) -> None:
    private_dir(path.parent)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        path.chmod(0o600)
        fsync_directory(path.parent)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def atomic_json(path: Path, value: dict[str, Any]) -> None:
    atomic_bytes(path, (json.dumps(value, indent=2, sort_keys=True) + "\n").encode())


def command_json(argv: list[str]) -> Any:
    result = subprocess.run(argv, text=True, capture_output=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"{argv[0]} failed")
    return json.loads(result.stdout)


def window_identity(node: dict[str, Any]) -> str:
    app_id = node.get("app_id")
    if app_id:
        return str(app_id)
    properties = node.get("window_properties") or {}
    return str(properties.get("class") or properties.get("instance") or "")


def leaf_window_count(tree: dict[str, Any]) -> int:
    count = 0

    def walk(node: dict[str, Any]) -> None:
        nonlocal count
        children = (node.get("nodes") or []) + (node.get("floating_nodes") or [])
        identity = window_identity(node).lower()
        if (
            node.get("pid")
            and not children
            and node.get("type") in {"con", "floating_con"}
            and not any(skip in identity for skip in SKIP_IDENTITIES)
        ):
            count += 1
        for child in children:
            if isinstance(child, dict):
                walk(child)

    walk(tree)
    return count


class OverlayCipher:
    def __init__(self, root: Path) -> None:
        self.key, self.key_source = KeyProvider(private_dir(root)).get()

    @staticmethod
    def aad(output_name: str) -> bytes:
        return f"wifi-popup/session-overlay/v1/{output_name}".encode()

    def encrypt(self, output_name: str, plain: bytes) -> bytes:
        nonce = secrets.token_bytes(12)
        return MAGIC + nonce + AESGCM(self.key).encrypt(nonce, plain, self.aad(output_name))

    def decrypt(self, output_name: str, encrypted: bytes) -> bytes:
        if not encrypted.startswith(MAGIC) or len(encrypted) <= len(MAGIC) + 12:
            raise RuntimeError("invalid overlay ciphertext")
        offset = len(MAGIC)
        nonce = encrypted[offset : offset + 12]
        return AESGCM(self.key).decrypt(
            nonce, encrypted[offset + 12 :], self.aad(output_name)
        )


def active_outputs() -> list[dict[str, Any]]:
    outputs = command_json(["swaymsg", "-t", "get_outputs", "-r"])
    return [
        output
        for output in outputs
        if output.get("active") and output.get("dpms", output.get("power", True))
    ]


def save_overlay() -> dict[str, Any]:
    root = private_dir(state_dir())
    temporary_root = private_dir(runtime_dir() / "capture")
    cipher = OverlayCipher(root)
    tree = command_json(["swaymsg", "-t", "get_tree", "-r"])
    saved_outputs: list[dict[str, Any]] = []
    errors: list[str] = []
    for output in active_outputs():
        name = str(output.get("name", ""))
        if not name:
            continue
        token = hashlib.sha256(name.encode()).hexdigest()[:16]
        temporary = temporary_root / f"{token}.png"
        target = root / f"{token}.png.enc"
        try:
            result = subprocess.run(
                ["grim", "-o", name, str(temporary)],
                text=True,
                capture_output=True,
                check=False,
                timeout=10,
            )
            if result.returncode != 0:
                raise RuntimeError(result.stderr.strip() or "grim failed")
            plain = temporary.read_bytes()
            atomic_bytes(target, cipher.encrypt(name, plain))
            saved_outputs.append(
                {
                    "name": name,
                    "rect": output.get("rect") or {},
                    "scale": output.get("scale", 1),
                    "transform": output.get("transform", "normal"),
                    "artifact": target.name,
                    "plain_sha256": hashlib.sha256(plain).hexdigest(),
                    "encrypted_size": target.stat().st_size,
                }
            )
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            errors.append(f"{name}: {exc}")
        finally:
            temporary.unlink(missing_ok=True)
    manifest = {
        "schema": 1,
        "saved_at": time.time(),
        "outputs": saved_outputs,
        "window_count": leaf_window_count(tree),
        "encryption_key_source": cipher.key_source,
        "errors": errors,
    }
    atomic_json(root / "manifest.json", manifest)
    return {
        "ok": bool(saved_outputs),
        "action": "save",
        "outputs": len(saved_outputs),
        "window_count": manifest["window_count"],
        "encrypted": True,
        "encryption_key_source": cipher.key_source,
        "errors": errors,
        "manifest": str(root / "manifest.json"),
    }


def load_manifest() -> dict[str, Any]:
    path = state_dir() / "manifest.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RuntimeError("no saved overlay") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"cannot read overlay manifest: {exc}") from exc
    if value.get("schema") != 1 or not isinstance(value.get("outputs"), list):
        raise RuntimeError("unsupported overlay manifest")
    return value


def read_pid() -> int | None:
    try:
        value = int((runtime_dir() / "overlay.pid").read_text().strip())
        os.kill(value, 0)
        return value
    except (OSError, ValueError):
        return None


def dismiss_overlay() -> dict[str, Any]:
    pid = read_pid()
    if pid:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pid = None
    return {"ok": True, "action": "dismiss", "pid": pid}


def restore_overlay(timeout: float = 20.0, minimum: float = 1.0) -> dict[str, Any]:
    manifest = load_manifest()
    if not manifest.get("outputs"):
        return {"ok": True, "action": "restore", "shown": False, "reason": "no_outputs"}
    if not os.environ.get("WAYLAND_DISPLAY"):
        return {"ok": True, "action": "restore", "shown": False, "reason": "no_wayland"}
    dismiss_overlay()
    process = subprocess.Popen(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "show",
            "--timeout",
            str(timeout),
            "--minimum",
            str(minimum),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )
    return {
        "ok": True,
        "action": "restore",
        "shown": True,
        "pid": process.pid,
        "outputs": len(manifest["outputs"]),
        "target_window_count": manifest.get("window_count", 0),
    }


def _show_overlay(timeout: float, minimum: float) -> int:
    # Keep imports out of save/status paths so headless unit tests do not need
    # an initialized display.
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    gi.require_version("GdkPixbuf", "2.0")
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, GtkLayerShell

    manifest = load_manifest()
    root = state_dir()
    cipher = OverlayCipher(root)
    display = Gdk.Display.get_default()
    if display is None:
        return 1
    run_root = private_dir(runtime_dir())
    pid_path = run_root / "overlay.pid"
    atomic_bytes(pid_path, f"{os.getpid()}\n".encode())
    windows: list[Gtk.Window] = []
    started = time.monotonic()
    fading = False

    class Screenshot(Gtk.DrawingArea):
        def __init__(self, pixbuf: GdkPixbuf.Pixbuf):
            super().__init__()
            self.pixbuf = pixbuf
            self.connect("draw", self.on_draw)

        def on_draw(self, widget, cr):
            allocation = widget.get_allocation()
            width = max(1, allocation.width)
            height = max(1, allocation.height)
            cr.save()
            cr.scale(width / self.pixbuf.get_width(), height / self.pixbuf.get_height())
            Gdk.cairo_set_source_pixbuf(cr, self.pixbuf, 0, 0)
            cr.paint()
            cr.restore()
            return False

    def matching_monitor(rect: dict[str, Any]):
        best = None
        best_score = None
        for index in range(display.get_n_monitors()):
            monitor = display.get_monitor(index)
            geometry = monitor.get_geometry()
            score = sum(
                abs(a - b)
                for a, b in (
                    (geometry.x, int(rect.get("x", 0))),
                    (geometry.y, int(rect.get("y", 0))),
                    (geometry.width, int(rect.get("width", 0))),
                    (geometry.height, int(rect.get("height", 0))),
                )
            )
            if best_score is None or score < best_score:
                best, best_score = monitor, score
        return best

    for entry in manifest["outputs"]:
        try:
            encrypted = (root / entry["artifact"]).read_bytes()
            plain = cipher.decrypt(entry["name"], encrypted)
            loader = GdkPixbuf.PixbufLoader.new_with_type("png")
            loader.write(plain)
            loader.close()
            pixbuf = loader.get_pixbuf()
            if pixbuf is None:
                raise RuntimeError("PNG decoder returned no image")
        except Exception:
            continue
        window = Gtk.Window(title="Session restore overlay")
        window.set_name("session-restore-overlay")
        window.set_decorated(False)
        window.set_accept_focus(False)
        GtkLayerShell.init_for_window(window)
        GtkLayerShell.set_namespace(window, "session-restore-overlay")
        GtkLayerShell.set_layer(window, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.NONE)
        monitor = matching_monitor(entry.get("rect") or {})
        if monitor is not None:
            GtkLayerShell.set_monitor(window, monitor)
        for edge in (
            GtkLayerShell.Edge.TOP,
            GtkLayerShell.Edge.RIGHT,
            GtkLayerShell.Edge.BOTTOM,
            GtkLayerShell.Edge.LEFT,
        ):
            GtkLayerShell.set_anchor(window, edge, True)
        window.add(Screenshot(pixbuf))
        window.show_all()
        windows.append(window)
    if not windows:
        pid_path.unlink(missing_ok=True)
        return 1

    target_count = int(manifest.get("window_count", 0))

    def begin_fade() -> bool:
        nonlocal fading
        if fading:
            return False
        fading = True
        fade_started = time.monotonic()

        def fade_step() -> bool:
            progress = min(1.0, (time.monotonic() - fade_started) / 0.35)
            for window in windows:
                window.set_opacity(1.0 - progress)
            if progress >= 1.0:
                Gtk.main_quit()
                return False
            return True

        GLib.timeout_add(25, fade_step)
        return False

    def poll_ready() -> bool:
        elapsed = time.monotonic() - started
        if elapsed >= timeout:
            begin_fade()
            return False
        if elapsed < minimum:
            return True
        try:
            current = leaf_window_count(command_json(["swaymsg", "-t", "get_tree", "-r"]))
        except Exception:
            return True
        if target_count > 0 and current >= target_count:
            begin_fade()
            return False
        return True

    def on_signal(_signum, _frame) -> None:
        GLib.idle_add(begin_fade)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    GLib.timeout_add(250, poll_ready)
    try:
        Gtk.main()
    finally:
        pid_path.unlink(missing_ok=True)
    return 0


def status() -> dict[str, Any]:
    try:
        manifest = load_manifest()
    except RuntimeError as exc:
        return {"ok": True, "action": "status", "available": False, "reason": str(exc)}
    return {
        "ok": True,
        "action": "status",
        "available": bool(manifest.get("outputs")),
        "outputs": len(manifest.get("outputs", [])),
        "window_count": manifest.get("window_count", 0),
        "saved_at": manifest.get("saved_at"),
        "running_pid": read_pid(),
        "encrypted": True,
        "encryption_key_source": manifest.get("encryption_key_source"),
        "errors": manifest.get("errors", []),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="action", required=True)
    subparsers.add_parser("save")
    restore = subparsers.add_parser("restore")
    restore.add_argument("--timeout", type=float, default=20)
    restore.add_argument("--minimum", type=float, default=1)
    show = subparsers.add_parser("show", help=argparse.SUPPRESS)
    show.add_argument("--timeout", type=float, default=20)
    show.add_argument("--minimum", type=float, default=1)
    subparsers.add_parser("dismiss")
    subparsers.add_parser("status")
    return parser


def main(argv: list[str] | None = None) -> int:
    os.umask(0o077)
    args = build_parser().parse_args(argv)
    try:
        if args.action == "save":
            result = save_overlay()
        elif args.action == "restore":
            result = restore_overlay(args.timeout, args.minimum)
        elif args.action == "show":
            return _show_overlay(args.timeout, args.minimum)
        elif args.action == "dismiss":
            result = dismiss_overlay()
        else:
            result = status()
    except Exception as exc:
        result = {"ok": False, "action": args.action, "error": str(exc)}
    print(json.dumps(result, separators=(",", ":")))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
