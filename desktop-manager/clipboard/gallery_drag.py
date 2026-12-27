"""Export one original photo for a GTK file drop without changing the clipboard."""

import mimetypes
import os
import tempfile
import threading
from pathlib import Path

from gi.repository import Gio, GLib

# Drop targets can open the URI asynchronously after the drag has ended.
FILE_LIFETIME_SECONDS = 600
DROP_TIMEOUT_SECONDS = 20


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
        self.loop = GLib.MainLoop()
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
        if folder:
            GLib.timeout_add_seconds(FILE_LIFETIME_SECONDS, folder.cleanup)
        self.uri = uri
        self.finished = True
        self.loop.quit()

    def get_uri(self):
        # GTK 3 requires synchronous selection data. Keep dispatching GTK
        # events if the user dropped the photo before the worker finished.
        if not self.finished:
            timeout = GLib.timeout_source_new_seconds(DROP_TIMEOUT_SECONDS)
            timeout.set_callback(lambda *_: self.loop.quit())
            timeout.attach()
            self.loop.run()
            timeout.destroy()
        return self.uri
