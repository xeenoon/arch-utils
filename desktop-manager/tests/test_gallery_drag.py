"""Originals sent to a drop target are private, validated, temporary files."""

import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import unquote, urlparse

from gi.repository import GLib

from clipboard import gallery_drag

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class GalleryDragTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_stages_only_the_basename_and_preserves_original_bytes(self):
        uri = gallery_drag.stage_image(self.folder, "../../photo #1.png", PNG)
        self.assertEqual(uri, (self.folder / "photo #1.png").as_uri())
        self.assertEqual((self.folder / "photo #1.png").read_bytes(), PNG)

    def test_replaces_misleading_extensions_and_never_overwrites(self):
        uri = gallery_drag.stage_image(self.folder, "unsafe.desktop", PNG)
        self.assertEqual(uri, (self.folder / "photo.png").as_uri())
        with self.assertRaises(FileExistsError):
            gallery_drag.stage_image(self.folder, "photo.png", PNG)

    def test_adb_error_text_cannot_become_a_fake_photo(self):
        with self.assertRaises(ValueError):
            gallery_drag.stage_image(self.folder, "photo.png", b"Error accessing provider")
        self.assertFalse(list(self.folder.iterdir()))

    def test_drop_waits_for_original_and_schedules_cleanup_only_once(self):
        link = Mock()
        link.fetch_gallery_image.return_value = PNG
        item = Mock()
        item.name = "image.png"
        with patch.object(GLib, "timeout_add_seconds") as expiry:
            drag = gallery_drag.GalleryDrag(link, item)
            uri = drag.get_uri()
            self.assertTrue(uri)
            file = Path(unquote(urlparse(uri).path))
            self.assertEqual(file.read_bytes(), PNG)
            self.assertEqual(file.parent.stat().st_mode & 0o077, 0)
            self.assertEqual(drag.get_uri(), uri)
            link.fetch_gallery_image.assert_called_once_with(item)
            expiry.assert_called_once()
            expiry.call_args.args[1]()
            self.assertFalse(file.exists())

    def test_offline_device_does_not_offer_a_broken_uri(self):
        link = Mock()
        link.fetch_gallery_image.return_value = None
        self.assertIsNone(gallery_drag.GalleryDrag(link, Mock()).get_uri())
