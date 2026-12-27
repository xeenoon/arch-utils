"""Export one original photo for a GTK file drop without changing the clipboard."""

import mimetypes
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from gi.repository import Gio, GLib

if __package__:
    from .clipboard_popup import focused_window_info
else:
    from clipboard_popup import focused_window_info

# Drop targets can open the URI asynchronously after the drag has ended.
FILE_LIFETIME_SECONDS = 600
DROP_TIMEOUT_SECONDS = 20


def notify_drop(message: str) -> None:
    if shutil.which("notify-send"):
        subprocess.Popen(["notify-send", "Gallery", message])


def deliver_x11(target, point, uri):
    """Start one bounded X11 client only after an actual drop.

    GTK 3 can crash when processing events from both Wayland and X11 on
    the same main loop. Pass the private URI through stdin, never argv.
    """
    if not uri:
        notify_drop("Unable to fetch photo. Check the device connection.")
        return

    threading.Thread(target=_send_x11, args=(target, point, uri), daemon=True).start()


def _send_x11(target, point, uri):
    if focused_window_info() != target:
        notify_drop("The destination changed. Drag the photo again.")
        return
    helper = Path(__file__).with_name("gallery_x11.py")
    try:
        subprocess.run(
            [sys.executable, str(helper), str(target.xid), *map(str, point)],
            input=uri,
            text=True,
            env=dict(os.environ, GDK_BACKEND="x11"),
            check=True,
            timeout=4,
        )
    except (OSError, subprocess.SubprocessError):
        notify_drop("This area did not accept the photo. Try the message box.")


def stage_image(directory: Path, name: str, data: bytes) -> str:
    """Only offer actual images. Never trust a remote path or executable suffix."""
    mime, uncertain = Gio.content_type_guess(None, data[:8192])
    if uncertain or not mime.startswith("image/"):
        raise ValueError("Unexpected gallery payload")
    filename = Path(name).name
    if not filename or mimetypes.guess_type(filename)[0] != mime:
        filename = "photo" + (mimetypes.guess_extension(mime) or ".img")
    path = directory / filename
    with path.open("xb") as handle:
        handle.write(data)
    return path.as_uri()


class GalleryDrag:
    """Start on drag-begin, so the transfer overlaps the pointer movement."""

    def __init__(self, link, item):
        self.uri = None
        self.finished = False
        self._callbacks = []
        self._loop = GLib.MainLoop()
        self._timeout = GLib.timeout_add(
            DROP_TIMEOUT_SECONDS * 1000, self._ready, None, None
        )
        threading.Thread(target=self._fetch, args=(link, item), daemon=True).start()

    def _fetch(self, link, item):
        folder = None
        uri = None
        try:
            data = link.fetch_gallery_image(item)
            if data:
                folder = tempfile.TemporaryDirectory(
                    prefix="gallery-", dir=os.getenv("XDG_RUNTIME_DIR")
                )
                uri = stage_image(Path(folder.name), item.name, data)
        except (OSError, ValueError, GLib.Error):
            pass
        finally:
            GLib.idle_add(self._ready, folder, uri)

    def _ready(self, folder, uri):
        if self.finished:  # A slow device answered after the drop timed out.
            if folder:
                folder.cleanup()
            return
        GLib.source_remove(self._timeout)
        if folder:
            GLib.timeout_add_seconds(FILE_LIFETIME_SECONDS, self._expire, folder)
        self.uri = uri
        self.finished = True
        self._loop.quit()
        callbacks, self._callbacks = self._callbacks, []
        for callback in callbacks:
            callback(uri)

    def _expire(self, folder):
        self.uri = None
        folder.cleanup()

    @property
    def awaiting_uri(self) -> bool:
        return self._loop.is_running() and not self.finished

    def when_ready(self, callback):
        """Run once on the GTK thread, including for already prepared photos."""
        if self.finished:
            callback(self.uri)
        else:
            self._callbacks.append(callback)

    def get_uri(self):
        # GTK 3 requires synchronous selection data. Keep dispatching GTK
        # events if the user dropped the photo before the worker finished.
        if not self.finished:
            self._loop.run()
        return self.uri
