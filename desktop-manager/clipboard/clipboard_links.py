"""Remote clipboard/gallery sources ("links") for clipboard-popup.

A link is any other device whose clipboard and/or photo gallery should show up
as extra tabs in the popup. Links are declared in
~/.config/clipboard-popup/links.json, nothing device-specific lives in code:

    {
      "links": [
        {
          "name": "Phone",
          "type": "adb",
          "serials": ["USBSERIAL123"],
          "wireless": true,
          "clipboard": true,
          "gallery": {"limit": 60}
        }
      ]
    }

Each link type implements the same small surface (start, status, clipboard
store, gallery items, fetch_gallery_image), so new transports can be added
without touching the GUI. Only "adb" exists today: it works over USB or over
adb-over-TCP (e.g. through Tailscale), whichever serial answers first.

GTK-free on purpose; the daemon imports it, worker threads post updates back
through the on_change callback (the GUI wraps it in GLib.idle_add)."""

import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

if __package__:
    from .clipboard_popup import ClipEntry, HistoryStore, log, state_dir
else:
    from clipboard_popup import ClipEntry, HistoryStore, log, state_dir


SCRCPY_SERVER_PATHS = (
    "/usr/share/scrcpy/scrcpy-server",
    "/usr/local/share/scrcpy/scrcpy-server",
)
DEVICE_SERVER_PATH = "/data/local/tmp/clipboard-popup-server.jar"
CLIPBOARD_POLL_SECONDS = 1.0
GALLERY_REFRESH_SECONDS = 60.0
GALLERY_DEFAULT_LIMIT = 60
THUMB_WORKERS = 4
RECONNECT_MAX_SECONDS = 30.0
TLS_SERVICE = "_adb-tls-connect._tcp"

# scrcpy control protocol (server/src/main/java/.../control/ControlMessage.java)
SCRCPY_GET_CLIPBOARD = 8
SCRCPY_DEVICE_MSG_CLIPBOARD = 0
SCRCPY_DEVICE_MSG_ACK_CLIPBOARD = 1


def config_path() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "clipboard-popup" / "links.json"


def wireless_services(listing: str, serials: list[str]):
    """Only Android TLS debugging services for explicitly configured USB devices."""
    for line in listing.splitlines():
        # Android can append " (2)" while the old mDNS record is expiring.
        fields = line.strip().rsplit(None, 2)
        if len(fields) != 3 or fields[1].rstrip(".") != TLS_SERVICE:
            continue
        name = fields[0]
        match = re.fullmatch(r"adb-([A-Za-z0-9_.-]+)-[A-Za-z0-9]+(?: \([0-9]+\))?", name)
        if match and match[1] in serials:
            yield f"{name}.{TLS_SERVICE}", match[1]


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "link"


@dataclass
class GalleryItem:
    media_id: str
    name: str
    modified: int
    mime: str
    thumb_path: Path | None = None


class Link:
    """Base class: one remote device feeding clipboard and/or gallery tabs."""

    def __init__(self, config: dict, on_change: Callable[["Link", str], None]) -> None:
        self.name = config.get("name") or "Link"
        self.slug = slugify(self.name)
        self.config = config
        self.on_change = on_change
        self.root = state_dir() / "links" / self.slug
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.has_clipboard = bool(config.get("clipboard", True))
        gallery = config.get("gallery", False)
        self.has_gallery = bool(gallery)
        self.gallery_limit = int((gallery or {}).get("limit", GALLERY_DEFAULT_LIMIT)) if isinstance(gallery, dict) else GALLERY_DEFAULT_LIMIT
        self.store: HistoryStore | None = HistoryStore(self.root / "clipboard") if self.has_clipboard else None
        self.status = "not started"
        self.gallery_lock = threading.Lock()
        self.gallery_items: list[GalleryItem] = []
        self.gallery_version = 0

    def start(self) -> None:
        raise NotImplementedError

    def fetch_gallery_image(self, item: GalleryItem) -> bytes | None:
        raise NotImplementedError

    def gallery(self) -> list[GalleryItem]:
        with self.gallery_lock:
            return list(self.gallery_items)

    def _set_status(self, status: str) -> None:
        if status != self.status:
            self.status = status
            log(f"link {self.name}: {status}")
            self.on_change(self, "status")


class AdbLink(Link):
    def __init__(self, config: dict, on_change) -> None:
        super().__init__(config, on_change)
        serials = config.get("serials") or ([config["serial"]] if config.get("serial") else [])
        self.serials: list[str] = [str(s) for s in serials]
        self.serial: str | None = None
        self.serial_lock = threading.Lock()
        self.thumbs_dir = self.root / "thumbs"
        self.thumbs_dir.mkdir(parents=True, exist_ok=True)
        self._load_gallery_cache()

    # ---- device selection -------------------------------------------------

    def _adb(self, *args: str, serial: str | None = None, timeout: float = 20, binary: bool = False):
        cmd = ["adb"]
        target = serial or self.serial
        if target:
            cmd += ["-s", target]
        cmd += list(args)
        return subprocess.run(cmd, capture_output=True, check=False, text=not binary, timeout=timeout)

    def _device_state(self, serial: str) -> str:
        try:
            proc = subprocess.run(["adb", "-s", serial, "get-state"], capture_output=True, check=False, text=True, timeout=5)
        except subprocess.TimeoutExpired:
            return "timeout"
        if proc.stdout.strip():
            return proc.stdout.strip()
        return "unauthorized" if "unauthorized" in proc.stderr else "offline"

    def _connect(self) -> str | None:
        """Return the first configured serial that is an authorized device."""
        for serial in self.serials:
            if self._device_state(serial) == "device":
                return serial
            if ":" in serial:
                try:
                    subprocess.run(["adb", "connect", serial], capture_output=True, check=False, timeout=10)
                except subprocess.TimeoutExpired:
                    continue
                # adbd answers "unauthorized" for a moment after connect even
                # when the key is already trusted; give the handshake a beat.
                for _ in range(10):
                    if self._device_state(serial) == "device":
                        return serial
                    time.sleep(0.5)
        if self.config.get("wireless") is True:
            return self._connect_wireless()
        return None

    def _connect_wireless(self) -> str | None:
        # Use the service name so ADB resolves Android's changing TLS port.
        # Never trust an advertised name alone or open a legacy TCP listener.
        try:
            listing = subprocess.run(
                ["adb", "mdns", "services"], capture_output=True, check=False, text=True, timeout=5
            )
        except subprocess.TimeoutExpired:
            return None
        for service, expected in wireless_services(listing.stdout, self.serials):
            try:
                if self._device_state(service) != "device":
                    subprocess.run(
                        ["adb", "connect", service], capture_output=True, check=False, timeout=5
                    )
                identity = self._adb("shell", "getprop", "ro.serialno", serial=service, timeout=5)
                if identity.returncode == 0 and identity.stdout.strip() == expected:
                    return service
            except subprocess.TimeoutExpired:
                continue
        return None

    def _ensure_serial(self) -> str | None:
        with self.serial_lock:
            if self.serial and self._device_state(self.serial) == "device":
                return self.serial
            self.serial = self._connect()
            if self.serial:
                transport = "Wi-Fi" if self.serial.endswith(TLS_SERVICE) else "ADB"
                self._set_status(f"connected via {transport}")
            else:
                self._set_status("not connected")
            return self.serial

    def _drop_serial(self) -> None:
        with self.serial_lock:
            self.serial = None

    # ---- lifecycle --------------------------------------------------------

    def start(self) -> None:
        if not shutil.which("adb"):
            self._set_status("adb not installed")
            return
        if self.has_clipboard:
            threading.Thread(target=self._clipboard_loop, name=f"{self.slug}-clip", daemon=True).start()
        if self.has_gallery:
            threading.Thread(target=self._gallery_loop, name=f"{self.slug}-gallery", daemon=True).start()

    # ---- clipboard (scrcpy-server control channel) ------------------------

    def _server_jar(self) -> tuple[str, str] | None:
        jar = self.config.get("scrcpy_server") or next((p for p in SCRCPY_SERVER_PATHS if Path(p).exists()), None)
        if not jar or not shutil.which("scrcpy"):
            return None
        version = self.config.get("scrcpy_version")
        if not version:
            try:
                out = subprocess.run(["scrcpy", "--version"], capture_output=True, check=False, text=True, timeout=5).stdout
            except subprocess.TimeoutExpired:
                return None
            match = re.search(r"scrcpy\s+(\S+)", out)
            if not match:
                return None
            version = match.group(1)
        return jar, version

    def _clipboard_loop(self) -> None:
        backoff = 2.0
        while True:
            try:
                if self._run_clipboard_session():
                    backoff = 2.0
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                log(f"link {self.name}: clipboard session error {exc!r}")
            time.sleep(backoff)
            backoff = min(RECONNECT_MAX_SECONDS, backoff * 2)

    def _run_clipboard_session(self) -> bool:
        server = self._server_jar()
        if server is None:
            self._set_status("scrcpy-server not found (install scrcpy)")
            return False
        jar, version = server
        serial = self._ensure_serial()
        if not serial:
            return False

        push = self._adb("push", jar, DEVICE_SERVER_PATH, serial=serial, timeout=60)
        if push.returncode != 0:
            log(f"link {self.name}: push failed {push.stderr.strip()}")
            self._drop_serial()
            return False

        scid = secrets.randbits(31)
        abstract = f"scrcpy_{scid:08x}"
        fwd = self._adb("forward", "tcp:0", f"localabstract:{abstract}", serial=serial)
        if fwd.returncode != 0 or not fwd.stdout.strip().isdigit():
            log(f"link {self.name}: forward failed {fwd.stderr.strip()}")
            return False
        port = int(fwd.stdout.strip())

        # Control channel only: no video, no audio, nothing shown on the
        # device. With clipboard_autosync off, GET_CLIPBOARD answers with
        # the current clip, which we poll; Android only lets the shell user
        # read it while the phone is unlocked, so locked polls come back empty.
        server_cmd = (
            f"CLASSPATH={DEVICE_SERVER_PATH} app_process / com.genymobile.scrcpy.Server {version} "
            f"scid={scid:08x} log_level=warn video=false audio=false control=true "
            "tunnel_forward=true send_device_meta=false send_dummy_byte=true "
            "clipboard_autosync=false cleanup=false"
        )
        proc = subprocess.Popen(
            ["adb", "-s", serial, "shell", server_cmd],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        sock = None
        try:
            sock = self._open_control_socket(port, proc)
            if sock is None:
                log(f"link {self.name}: server did not come up")
                return False
            log(f"link {self.name}: clipboard channel up on tcp:{port}")
            self._poll_clipboard(sock)
            return True
        finally:
            if sock is not None:
                sock.close()
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
            self._adb("forward", "--remove", f"tcp:{port}", serial=serial)

    def _open_control_socket(self, port: int, proc: subprocess.Popen) -> socket.socket | None:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and proc.poll() is None:
            try:
                sock = socket.create_connection(("127.0.0.1", port), timeout=5)
            except OSError:
                time.sleep(0.2)
                continue
            # adb accepts the local connection even before the server listens;
            # the dummy byte is the server's "really connected" signal.
            try:
                if sock.recv(1) == b"\x00":
                    sock.settimeout(None)
                    return sock
            except OSError:
                pass
            sock.close()
            time.sleep(0.2)
        return None

    def _poll_clipboard(self, sock: socket.socket) -> None:
        reader = threading.Thread(target=self._read_device_messages, args=(sock,), daemon=True)
        reader.start()
        request = bytes([SCRCPY_GET_CLIPBOARD, 0])
        while reader.is_alive():
            try:
                sock.sendall(request)
            except OSError:
                break
            reader.join(CLIPBOARD_POLL_SECONDS)

    def _read_device_messages(self, sock: socket.socket) -> None:
        def read_exact(count: int) -> bytes:
            buf = b""
            while len(buf) < count:
                chunk = sock.recv(count - len(buf))
                if not chunk:
                    raise ConnectionError("closed")
                buf += chunk
            return buf

        last_digest = None
        try:
            while True:
                kind = read_exact(1)[0]
                if kind == SCRCPY_DEVICE_MSG_CLIPBOARD:
                    (length,) = struct.unpack(">I", read_exact(4))
                    text = read_exact(length).decode("utf-8", errors="replace")
                    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
                    if digest == last_digest or not text.strip():
                        continue
                    last_digest = digest
                    self._add_clip(text, digest)
                elif kind == SCRCPY_DEVICE_MSG_ACK_CLIPBOARD:
                    read_exact(8)
                else:
                    log(f"link {self.name}: unknown device message {kind}, dropping channel")
                    return
        except (OSError, ConnectionError):
            return

    def _add_clip(self, text: str, digest: str) -> None:
        entry = ClipEntry(
            entry_id=uuid.uuid4().hex,
            kind="text",
            mime="text/plain;charset=utf-8",
            created_at=time.time(),
            text=text,
            sha256=digest,
        )
        if self.store is not None and self.store.add(entry):
            log(f"link {self.name}: new clip")
            self.on_change(self, "clipboard")

    # ---- gallery (MediaStore over `content`) ------------------------------

    def _gallery_index_path(self) -> Path:
        return self.root / "gallery.json"

    def _load_gallery_cache(self) -> None:
        # Show the last known gallery immediately on daemon start, before the
        # device has even been reached.
        try:
            data = json.loads(self._gallery_index_path().read_text())
        except (OSError, ValueError):
            return
        items = []
        for row in data:
            thumb = self.thumbs_dir / f"{row['media_id']}.jpg"
            items.append(GalleryItem(row["media_id"], row["name"], row["modified"], row["mime"], thumb if thumb.exists() else None))
        self.gallery_items = items
        self.gallery_version += 1

    def _save_gallery_cache(self, items: list[GalleryItem]) -> None:
        rows = [{"media_id": i.media_id, "name": i.name, "modified": i.modified, "mime": i.mime} for i in items]
        self._gallery_index_path().write_text(json.dumps(rows))

    def _gallery_loop(self) -> None:
        while True:
            try:
                self._refresh_gallery()
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                log(f"link {self.name}: gallery refresh error {exc!r}")
            time.sleep(GALLERY_REFRESH_SECONDS)

    def _query_images(self, serial: str) -> list[GalleryItem]:
        # _display_name goes last so commas inside file names cannot break
        # the row parsing; head trims on-device so only `limit` rows travel.
        cmd = (
            "content query --uri content://media/external/images/media "
            "--projection _id:date_modified:mime_type:_display_name "
            f"--sort 'date_modified DESC' | head -n {self.gallery_limit}"
        )
        proc = self._adb("shell", cmd, serial=serial, timeout=30)
        if proc.returncode != 0:
            return []
        pattern = re.compile(r"_id=(\d+), date_modified=(\d+|NULL), mime_type=([^,]*), _display_name=(.*)$")
        items = []
        for line in proc.stdout.splitlines():
            match = pattern.search(line.strip())
            if not match:
                continue
            media_id, modified, mime, name = match.groups()
            items.append(GalleryItem(media_id, name, int(modified) if modified.isdigit() else 0, mime))
        return items

    def _fetch_thumb(self, serial: str, item: GalleryItem) -> Path | None:
        target = self.thumbs_dir / f"{item.media_id}.jpg"
        if target.exists() and target.stat().st_size > 0:
            return target
        uri = f"content://media/external/images/media/{item.media_id}/thumbnail"
        try:
            proc = self._adb("exec-out", "content", "read", "--uri", uri, serial=serial, timeout=30, binary=True)
        except subprocess.TimeoutExpired:
            return None
        if proc.returncode != 0 or not proc.stdout.startswith(b"\xff\xd8"):
            return None
        tmp = target.with_suffix(".part")
        tmp.write_bytes(proc.stdout)
        tmp.replace(target)
        return target

    def _refresh_gallery(self) -> None:
        serial = self._ensure_serial()
        if not serial:
            return
        items = self._query_images(serial)
        if not items:
            return
        for item in items:
            thumb = self.thumbs_dir / f"{item.media_id}.jpg"
            if thumb.exists():
                item.thumb_path = thumb

        def signature(rows: list[GalleryItem]) -> list:
            return [(i.media_id, i.thumb_path) for i in rows]

        if signature(items) != signature(self.gallery()):
            self._publish_gallery(items)
        self._save_gallery_cache(items)

        missing = [i for i in items if i.thumb_path is None]
        if missing:
            log(f"link {self.name}: fetching {len(missing)} thumbnails")
        # Each `content read` pays an app_process start on the phone (~1s), so
        # fetch a few in parallel and publish in small batches as they land.
        with ThreadPoolExecutor(max_workers=THUMB_WORKERS) as pool:
            paths = pool.map(lambda item: self._fetch_thumb(serial, item), missing)
            for done, (item, path) in enumerate(zip(missing, paths, strict=True), start=1):
                item.thumb_path = path
                if done % THUMB_WORKERS == 0 or done == len(missing):
                    self._publish_gallery(items)

        wanted = {f"{i.media_id}.jpg" for i in items}
        for stale in self.thumbs_dir.glob("*.jpg"):
            if stale.name not in wanted:
                stale.unlink(missing_ok=True)

    def _publish_gallery(self, items: list[GalleryItem]) -> None:
        with self.gallery_lock:
            self.gallery_items = [GalleryItem(i.media_id, i.name, i.modified, i.mime, i.thumb_path) for i in items]
            self.gallery_version += 1
        self.on_change(self, "gallery")

    def fetch_gallery_image(self, item: GalleryItem) -> bytes | None:
        serial = self._ensure_serial()
        if not serial:
            return None
        uri = f"content://media/external/images/media/{item.media_id}"
        try:
            proc = self._adb("exec-out", "content", "read", "--uri", uri, serial=serial, timeout=120, binary=True)
        except subprocess.TimeoutExpired:
            return None
        if proc.returncode != 0 or not proc.stdout:
            return None
        return proc.stdout


LINK_TYPES = {"adb": AdbLink}


def load_links(on_change: Callable[[Link, str], None]) -> list[Link]:
    path = config_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        log(f"links config unreadable {path}: {exc!r}")
        return []
    links = []
    seen = set()
    for config in data.get("links", []):
        if config.get("enabled", True) is False:
            continue
        cls = LINK_TYPES.get(config.get("type", ""))
        if cls is None:
            log(f"links config: unknown type {config.get('type')!r} for {config.get('name')!r}")
            continue
        link = cls(config, on_change)
        if link.slug in seen:
            log(f"links config: duplicate name {link.name!r}, skipping")
            continue
        seen.add(link.slug)
        links.append(link)
    return links
