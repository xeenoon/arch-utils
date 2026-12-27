"""Originals sent to a drop target are private, validated, temporary files."""

import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import unquote, urlparse

from gi.repository import GLib

from clipboard import gallery_drag
from clipboard.clipboard_popup import FocusedWindow, focused_window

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
            gallery_drag.stage_image(
                self.folder, "photo.png", b"Error accessing provider"
            )
        self.assertFalse(list(self.folder.iterdir()))

    def test_drop_waits_for_original_and_schedules_cleanup_only_once(self):
        link = Mock()
        link.fetch_gallery_image.return_value = PNG
        item = Mock()
        item.name = "image.png"
        with patch.object(GLib, "timeout_add_seconds") as expiry:
            drag = gallery_drag.GalleryDrag(link, item)
            before, after = Mock(), Mock()
            drag.when_ready(before)
            uri = drag.get_uri()
            drag.when_ready(after)
            before.assert_called_once_with(uri)
            after.assert_called_once_with(uri)
            self.assertTrue(uri)
            file = Path(unquote(urlparse(uri).path))
            self.assertEqual(file.read_bytes(), PNG)
            self.assertEqual(file.parent.stat().st_mode & 0o077, 0)
            self.assertEqual(drag.get_uri(), uri)
            link.fetch_gallery_image.assert_called_once_with(item)
            expiry.assert_called_once()
            expiry.call_args.args[1](*expiry.call_args.args[2:])
            self.assertFalse(file.exists())
            self.assertIsNone(drag.get_uri())

    def test_offline_device_does_not_offer_a_broken_uri(self):
        link = Mock()
        link.fetch_gallery_image.return_value = None
        self.assertIsNone(gallery_drag.GalleryDrag(link, Mock()).get_uri())

    def test_late_original_is_discarded_after_timeout(self):
        callback = Mock()
        with patch.object(gallery_drag.threading, "Thread"):
            drag = gallery_drag.GalleryDrag(Mock(), Mock())
        drag.when_ready(callback)
        drag._ready(None, None)
        folder = Mock()
        drag._ready(folder, "file:///late.png")
        callback.assert_called_once_with(None)
        folder.cleanup.assert_called_once()
        self.assertIsNone(drag.get_uri())


class ChatDropTests(unittest.TestCase):
    def setUp(self):
        self.target = FocusedWindow(8, "Chatgpt", 42, (-1600, 60), (51, 40, 700, 500))
        self.uri = "file:///private/Test%20image.png"

    def test_floating_client_bounds_are_relative_to_the_popup_output(self):
        client = {
            "id": 8,
            "type": "floating_con",
            "focused": True,
            "window": 42,
            "window_properties": {"class": "Chatgpt"},
            "rect": {"x": -1550, "y": 80},
            "window_rect": {"x": 1, "y": 20, "width": 700, "height": 500},
        }
        output = {
            "type": "output",
            "rect": {"x": -1600, "y": 60},
            "floating_nodes": [client],
        }
        self.assertEqual(focused_window({"nodes": [output]}), self.target)
        client.update(window=None, app_id="chrome")
        native = focused_window(output)
        self.assertIsNone(native.xid)
        self.assertEqual(native.app, "chrome")

    def test_changed_destination_never_receives_a_delayed_photo(self):
        with (
            patch.object(gallery_drag, "focused_window_info", return_value=None),
            patch.object(gallery_drag, "notify_drop") as notify,
            patch.object(gallery_drag.subprocess, "run") as send,
        ):
            gallery_drag._send_x11(self.target, (40, 65), self.uri)
            send.assert_not_called()
            notify.assert_called_once()

    def test_x11_drop_uses_only_the_original_window_and_private_stdin(self):
        with (
            patch.object(gallery_drag, "focused_window_info", return_value=self.target),
            patch.object(gallery_drag.subprocess, "run") as send,
        ):
            gallery_drag._send_x11(self.target, (40, 65), self.uri)
            send.assert_called_once()
            command = send.call_args.args[0]
            self.assertEqual(command[-3:], ["42", "40", "65"])
            self.assertNotIn(self.uri, command)
            self.assertEqual(send.call_args.kwargs["input"], self.uri)
            self.assertEqual(send.call_args.kwargs["env"]["GDK_BACKEND"], "x11")
            self.assertGreater(send.call_args.kwargs["timeout"], 0)

    def test_unavailable_photo_does_not_start_a_drop(self):
        with (
            patch.object(gallery_drag.threading, "Thread") as worker,
            patch.object(gallery_drag, "notify_drop") as notify,
        ):
            gallery_drag.deliver_x11(self.target, (1, 2), None)
            worker.assert_not_called()
            notify.assert_called_once()
