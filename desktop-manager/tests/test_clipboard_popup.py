from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from clipboard.clipboard_popup import ClipEntry, ClipboardBackend, HistoryStore


class ClipboardPopupTests(unittest.TestCase):
    def test_attached_sandbox_uses_its_own_virtual_keyboard(self):
        backend = ClipboardBackend(Path("clipboard_popup.py"))
        command = backend.paste_command("text", "wlroots")
        self.assertTrue(command[0].endswith("/scripts/paste-attached"))
        self.assertEqual(command[1], "text")

    def test_local_terminal_uses_ctrl_shift_v_for_text(self):
        backend = ClipboardBackend(Path("clipboard_popup.py"))
        with mock.patch("clipboard.clipboard_popup.shutil.which", return_value="/usr/bin/wtype"):
            command = backend.paste_command("text", "foot")
        self.assertEqual(command[1:7], ["-M", "ctrl", "-M", "shift", "-k", "v"])

    def test_repeated_clip_moves_to_front_without_duplication(self):
        with tempfile.TemporaryDirectory() as root:
            store = HistoryStore(Path(root))
            first = ClipEntry("first", "text", "text/plain", 1, text="same", sha256="same")
            other = ClipEntry("other", "text", "text/plain", 2, text="other", sha256="other")
            repeated = ClipEntry("repeated", "text", "text/plain", 3, text="same", sha256="same")
            self.assertTrue(store.add(first))
            self.assertTrue(store.add(other))
            self.assertTrue(store.add(repeated))
            self.assertEqual([entry.entry_id for entry in store.all()], ["repeated", "other"])


if __name__ == "__main__":
    unittest.main()
