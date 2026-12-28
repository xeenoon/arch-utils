#!/usr/bin/env python3
"""CLI and daemon plumbing for clipboard-popup.

The toggle keybinding uses this module without paying the GTK import cost.
Only the daemon imports clipboard_gui.
"""

import os
import socket
import sys


def _fast_socket_path() -> str:
    override = os.environ.get("CLIPBOARD_POPUP_SOCK")
    if override:
        return override
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        return os.path.join(runtime, "clipboard-popup.sock")
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "clipboard-popup", "clipboard-popup.sock")


def _fast_send(command: str) -> bool:
    try:
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(1.0)
        client.connect(_fast_socket_path())
        client.sendall(command.encode("utf-8"))
        client.shutdown(socket.SHUT_WR)
        response = client.recv(4096)
        client.close()
        return bool(response.strip())
    except OSError:
        return False


# Keep the toggle keybinding on the fast path when the daemon is up.
if __name__ == "__main__" and sys.argv[1:] == ["toggle"] and _fast_send("toggle"):
    os._exit(0)

import argparse
import fcntl
import hashlib
import json
import select
import shutil
import signal
import struct
import subprocess
import threading
import time
import uuid
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

MAX_ENTRIES = 200
MAX_TEXT_BYTES = 4 * 1024 * 1024
MAX_IMAGE_BYTES = 64 * 1024 * 1024
OFFER_TIMEOUT = 5
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PAGE_SIZE = 50
POPUP_WIDTH = 252
POPUP_DEFAULT_HEIGHT = 260
POPUP_EDGE_GAP = 20
POPUP_VERTICAL_FRACTION = 3
IMAGE_PREVIEW_MAX_HEIGHT = 100
POSITION_FALLBACK_MS = 100
FOCUS_RESTORE_DELAY_MS = 50

TERMINAL_APP_IDS = (
    "terminal",
    "foot",
    "kitty",
    "alacritty",
    "wezterm",
    "ghostty",
    "konsole",
    "gnome-terminal",
    "org.gnome.terminal",
    "xterm",
    "urxvt",
    "rxvt",
    "st-256color",
    "terminator",
    "tilix",
    "xfce4-terminal",
    "rio",
    "contour",
)

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SIBLING_SANDBOX = _REPO_ROOT.parent / "codex-sway-sandbox"
SANDBOX_MANAGER_DIR = Path(os.environ.get(
    "SANDBOX_MANAGER_DIR",
    _SIBLING_SANDBOX if _SIBLING_SANDBOX.is_dir()
    else Path.home() / "repos" / "codex-sway-sandbox",
))


def is_terminal_app(app: str | None) -> bool:
    if not app:
        return False
    lowered = app.lower()
    return any(name in lowered for name in TERMINAL_APP_IDS)


def state_dir() -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    return base / "clipboard-popup"


def socket_path() -> Path:
    override = os.environ.get("CLIPBOARD_POPUP_SOCK")
    if override:
        return Path(override)
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        return Path(runtime) / "clipboard-popup.sock"
    return state_dir() / "clipboard-popup.sock"


def log_path() -> Path:
    return state_dir() / "clipboard-popup.log"


def visibility_path() -> Path:
    return state_dir() / "visibility"


def log(message: str) -> None:
    try:
        log_path().parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        with log_path().open("a") as handle:
            handle.write(f"{stamp} {message}\n")
    except (OSError, UnicodeError):
        return


def acquire_daemon_lock():
    path = state_dir() / "daemon.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_file = path.open("a+")
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_file.close()
        return None
    lock_file.seek(0)
    lock_file.truncate()
    lock_file.write(str(os.getpid()))
    lock_file.flush()
    return lock_file


def watcher_path() -> Path:
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return data / "desktop-manager/clipboard/offer-watch"


def capture_version() -> bytes:
    files = (Path(__file__), Path(__file__).with_name("clipboard_gui.py"), watcher_path())
    try:
        return b"offer " + b" ".join(str(path.stat().st_mtime_ns).encode() for path in files)
    except OSError:
        return b"offer unavailable"


def _argv(pid: int) -> list[str]:
    args = Path(f"/proc/{pid}/cmdline").read_bytes().rstrip(b"\0").split(b"\0")
    return [os.fsdecode(arg) for arg in args]


def _stop_owned(fd: int) -> bool:
    poller = select.poll()
    poller.register(fd, select.POLLIN)
    try:
        signal.pidfd_send_signal(fd, signal.SIGTERM)
    except ProcessLookupError:
        return True
    return bool(poller.poll(1200))


def _stop_legacy_watch(proc, script):
    # Old wl-paste --watch has no parent-death signal. Match its full command
    # and parent. Leave clipboard owners and other watches alone.
    children = proc / "task" / proc.name / "children"
    for child in children.read_text().split():
        with suppress(ProcessLookupError, FileNotFoundError):
            child_fd = os.pidfd_open(int(child))
            try:
                argv = _argv(int(child))
                if (len(argv) == 5 and Path(argv[0]).name == "wl-paste"
                        and argv[1] == "--watch" and Path(argv[2]).samefile(sys.executable)
                        and Path(argv[3]).resolve() == script and argv[4] == "capture-hook"
                        and not _stop_owned(child_fd)):
                    return False
            finally:
                os.close(child_fd)
    return True


def migrate_daemon() -> bool:
    """On reload, replace only our older daemon on this display."""
    if not os.environ.get("WAYLAND_DISPLAY") or not os.access(watcher_path(), os.X_OK):
        return False
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(1)
            client.connect(str(socket_path()))
            creds = client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            pid, uid, _ = struct.unpack("3i", creds)
            if uid != os.getuid() or pid <= 1:
                return False
            owner = os.pidfd_open(pid)
            try:
                proc = Path(f"/proc/{pid}")
                args = _argv(pid)
                script = Path(__file__).resolve()
                if (len(args) != 3 or args[2] != "daemon"
                        or (proc / "cwd" / args[1]).resolve() != script
                        or not (proc / "exe").samefile(sys.executable)
                        or b"WAYLAND_DISPLAY=" + os.environb[b"WAYLAND_DISPLAY"]
                        not in (proc / "environ").read_bytes().split(b"\0")):
                    return False
                client.sendall(b"capture-version")
                client.shutdown(socket.SHUT_WR)
                version = client.recv(256).strip()
                # The original control server replies 'ok' to every unknown command.
                if version == b"ok":
                    if not _stop_legacy_watch(proc, script):
                        return False
                elif not version.startswith(b"offer ") or version == capture_version():
                    return False
                return _stop_owned(owner)
            finally:
                os.close(owner)
    except OSError:
        return False


@dataclass
class ClipEntry:
    entry_id: str
    kind: str
    mime: str
    created_at: float
    text: str | None = None
    image_path: str | None = None
    sha256: str = ""


class HistoryStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.images_dir = self.root / "images"
        self.index_path = self.root / "history.json"
        self.lock = threading.Lock()
        self.version = 0
        self.root.mkdir(parents=True, exist_ok=True)
        self.images_dir.mkdir(parents=True, exist_ok=True)
        self.entries = self._load()

    def _load(self) -> list[ClipEntry]:
        if not self.index_path.exists():
            return []
        try:
            data = json.loads(self.index_path.read_text())
            return [ClipEntry(**item) for item in data]
        except (OSError, ValueError, TypeError):
            return []

    def _save(self) -> None:
        self.index_path.write_text(json.dumps([asdict(entry) for entry in self.entries], indent=2))

    def add(self, entry: ClipEntry) -> bool:
        with self.lock:
            for index, existing in enumerate(self.entries):
                if existing.sha256 != entry.sha256 or existing.kind != entry.kind:
                    continue
                if index == 0:
                    return False
                self.entries.pop(index)
                self.entries.insert(0, entry)
                self._save()
                self.version += 1
                return True
            self.entries.insert(0, entry)
            stale = self.entries[MAX_ENTRIES:]
            self.entries = self.entries[:MAX_ENTRIES]
            for item in stale:
                if item.image_path:
                    with suppress(OSError):
                        (self.root / item.image_path).unlink(missing_ok=True)
            self._save()
            self.version += 1
            return True

    def delete(self, entry_id: str) -> bool:
        with self.lock:
            for index, entry in enumerate(self.entries):
                if entry.entry_id != entry_id:
                    continue
                removed = self.entries.pop(index)
                if removed.image_path and not any(item.image_path == removed.image_path for item in self.entries):
                    with suppress(OSError):
                        (self.root / removed.image_path).unlink(missing_ok=True)
                self._save()
                self.version += 1
                return True
        return False

    def all(self) -> list[ClipEntry]:
        with self.lock:
            return list(self.entries)

    def resolve_image_path(self, entry: ClipEntry) -> Path | None:
        if not entry.image_path:
            return None
        return self.root / entry.image_path


class ClipboardBackend:
    def __init__(self, watcher: Path | None = None) -> None:
        self.watcher = watcher or watcher_path()

    @staticmethod
    def read_offer(fd: int, limit: int) -> bytes | None:
        deadline = time.monotonic() + OFFER_TIMEOUT
        data = bytearray()
        os.set_inheritable(fd, False)
        os.set_blocking(fd, False)
        poller = select.poll()
        poller.register(fd, select.POLLIN)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not poller.poll(remaining * 1000):
                return None
            try:
                chunk = os.read(fd, 65536)
            except BlockingIOError:
                continue
            if not chunk:
                return bytes(data)
            data.extend(chunk)
            if len(data) > limit:
                return None

    @staticmethod
    def capture_offer(store: HistoryStore, kind: bytes, data: bytes) -> bool:
        if kind == b"i":
            if not data.startswith(PNG_SIGNATURE):
                return False
            digest = hashlib.sha256(data).hexdigest()
            filename = store.images_dir / f"{digest}.png"
            if not filename.exists():
                filename.write_bytes(data)
            entry = ClipEntry(
                entry_id=uuid.uuid4().hex,
                kind="image",
                mime="image/png",
                created_at=time.time(),
                image_path=str(filename.relative_to(store.root)),
                sha256=digest,
            )
            return store.add(entry)

        if kind != b"t" or b"\0" in data:
            return False
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return False
        if not text.strip():
            return False
        entry = ClipEntry(
            entry_id=uuid.uuid4().hex,
            kind="text",
            mime="text/plain;charset=utf-8",
            created_at=time.time(),
            text=text,
            sha256=hashlib.sha256(data).hexdigest(),
        )
        return store.add(entry)

    def _receive_offers(self, channel, store, changed):
        with channel:
            while True:
                kind, descriptors, _, _ = socket.recv_fds(channel, 1, 1)
                if not descriptors:
                    return
                with os.fdopen(descriptors[0], "rb") as offer, suppress(OSError):
                    self._capture_pipe(offer.fileno(), store, changed, kind)

    def _capture_pipe(self, fd, store, changed, kind):
        limit = MAX_IMAGE_BYTES if kind == b"i" else MAX_TEXT_BYTES
        data = self.read_offer(fd, limit)
        if data and self.capture_offer(store, kind, data):
            changed()

    def _watch_worker(self, proc, channel, store, changed):
        try:
            self._receive_offers(channel, store, changed)
        finally:
            try:
                status = proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
                status = proc.wait(timeout=1)
            log(f"Clipboard watcher stopped ({status}). Check Wayland ext-data-control-v1 and reload Sway.")

    def restore(self, entry: ClipEntry, store: HistoryStore) -> None:
        if entry.kind == "image":
            image_path = store.resolve_image_path(entry)
            if image_path and image_path.exists():
                subprocess.run(["wl-copy", "--type", "image/png"], input=image_path.read_bytes(), check=False)
            return
        subprocess.run(["wl-copy"], input=(entry.text or "").encode("utf-8"), check=False)

    def start_watch(self, store: HistoryStore, changed) -> subprocess.Popen | None:
        # Only the worker reads payloads and writes history. GTK receives a
        # change signal. Never fall back to querying a later selection.
        reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        try:
            with writer:
                proc = subprocess.Popen(
                    [str(self.watcher), str(os.getpid())],
                    stdout=writer,
                    stderr=subprocess.DEVNULL,
                )
        except OSError:
            reader.close()
            log("Clipboard capture unavailable. Run make -C clipboard.")
            return None
        threading.Thread(
            target=self._watch_worker, args=(proc, reader, store, changed), daemon=True
        ).start()
        return proc

    def paste_command(self, kind: str, app: str | None) -> list[str] | None:
        if (app or "").lower() == "wlroots":
            # Host virtual-keyboard events are re-encoded by the nested
            # compositor. Inject the paste chord on the sandbox's own seat.
            return [str(SANDBOX_MANAGER_DIR / "scripts" / "paste-attached"), kind]
        # Terminals paste with Ctrl+Shift+V; plain Ctrl+V is a literal control
        # byte there, and TUIs like Codex bind it to image-attach. Image
        # entries still get Ctrl+V so that image-attach path keeps working.
        use_shift = is_terminal_app(app) and kind != "image"
        if shutil.which("wtype"):
            if use_shift:
                return ["wtype", "-M", "ctrl", "-M", "shift", "-k", "v", "-m", "shift", "-m", "ctrl"]
            return ["wtype", "-M", "ctrl", "-k", "v", "-m", "ctrl"]
        if shutil.which("ydotool"):
            if use_shift:
                return ["ydotool", "key", "29:1", "42:1", "47:1", "47:0", "42:0", "29:0"]
            return ["ydotool", "key", "29:1", "47:1", "47:0", "29:0"]
        return None


def format_timestamp(ts: float) -> str:
    now = time.time()
    delta = max(0, int(now - ts))
    if delta < 60:
        unit = "second" if delta == 1 else "seconds"
        return f"{delta} {unit} ago"
    if delta < 3600:
        minutes = delta // 60
        unit = "minute" if minutes == 1 else "minutes"
        return f"{minutes} {unit} ago"
    return datetime.fromtimestamp(ts).strftime("%H:%M")


def text_preview(text: str, limit: int = 160) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1] + "…"


@dataclass(frozen=True)
class FocusedWindow:
    con_id: int
    app: str
    xid: int | None
    # The popup spans one output. X11 uses global desktop coordinates.
    output_origin: tuple[int, int]
    bounds: tuple[int, int, int, int]


def focused_window(tree: dict) -> FocusedWindow | None:
    def walk(node, origin):
        rect = node.get("rect", {})
        if node.get("type") == "output":
            origin = rect["x"], rect["y"]
        if node.get("focused") and node.get("type") in ("con", "floating_con"):
            app = node.get("app_id") or (node.get("window_properties") or {}).get("class") or ""
            client = node["window_rect"]
            bounds = (
                rect["x"] + client["x"] - origin[0],
                rect["y"] + client["y"] - origin[1],
                client["width"],
                client["height"],
            )
            return FocusedWindow(node["id"], app, node.get("window"), origin, bounds)
        for child in node.get("nodes", []) + node.get("floating_nodes", []):
            found = walk(child, origin)
            if found is not None:
                return found
        return None

    return walk(tree, (0, 0))


def focused_window_info() -> FocusedWindow | None:
    try:
        result = subprocess.run(
            ["swaymsg", "-rt", "get_tree"], capture_output=True, timeout=1, check=True
        )
        return focused_window(json.loads(result.stdout))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return None


def request_command(command: str) -> tuple[int, str]:
    sock = socket_path()
    if not sock.exists():
        return 1, ""
    try:
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(1.0)
        client.connect(str(sock))
        client.sendall(command.encode("utf-8"))
        client.shutdown(socket.SHUT_WR)
        response = client.recv(4096).decode("utf-8").strip()
        client.close()
        if not response:
            return 1, ""
        return 0, response
    except OSError:
        return 1, ""


def send_command(command: str) -> int:
    code, _response = request_command(command)
    return code


def ensure_daemon() -> int:
    if send_command("ping") == 0:
        return 0
    log_path().parent.mkdir(parents=True, exist_ok=True)
    log = log_path().open("a")
    proc = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "daemon"],
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    log.close()
    for _attempt in range(30):
        if send_command("ping") == 0:
            return 0
        if proc.poll() is not None:
            return proc.returncode or 1
        time.sleep(0.1)
    return 1


def cmd_daemon(_args) -> int:
    lock_file = acquire_daemon_lock()
    if lock_file is None and migrate_daemon():
        lock_file = acquire_daemon_lock()
    if lock_file is None:
        log("daemon already running, exiting")
        return 0
    from clipboard_gui import ClipboardApp

    app = ClipboardApp()
    app.lock_file = lock_file
    app.start()
    return 0


def cmd_toggle(_args) -> int:
    if send_command("toggle") == 0:
        return 0
    if ensure_daemon() != 0:
        return 1
    return send_command("toggle")


def cmd_copy_debug(_args) -> int:
    data = subprocess.run(["wl-paste", "--list-types"], capture_output=True, text=True, check=False)
    print(data.stdout)
    return data.returncode


def cmd_status(_args) -> int:
    code, response = request_command("status")
    if code != 0:
        print("stopped")
        return code
    print(response or "unknown")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("daemon")
    sub.add_parser("toggle")
    sub.add_parser("copy-debug")
    sub.add_parser("status")
    args = parser.parse_args()

    commands = {
        "daemon": cmd_daemon,
        "toggle": cmd_toggle,
        "copy-debug": cmd_copy_debug,
        "status": cmd_status,
    }
    return commands[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
