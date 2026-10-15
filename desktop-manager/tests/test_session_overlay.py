import tempfile
from pathlib import Path
import unittest

import session_overlay


class LeafWindowCountTests(unittest.TestCase):
    def test_counts_tiled_and_floating_apps_but_not_helpers(self):
        tree = {
            "type": "root",
            "nodes": [
                {
                    "type": "workspace",
                    "nodes": [
                        {"type": "con", "pid": 10, "app_id": "foot", "nodes": []},
                        {"type": "con", "pid": 11, "app_id": "wifi-popup", "nodes": []},
                    ],
                    "floating_nodes": [
                        {
                            "type": "floating_con",
                            "pid": 12,
                            "app_id": "chromium",
                            "nodes": [],
                        }
                    ],
                }
            ],
        }
        self.assertEqual(session_overlay.leaf_window_count(tree), 2)

    def test_parent_containers_are_not_counted(self):
        tree = {
            "type": "con",
            "pid": 1,
            "app_id": "parent",
            "nodes": [{"type": "con", "pid": 2, "app_id": "child", "nodes": []}],
        }
        self.assertEqual(session_overlay.leaf_window_count(tree), 1)


class EncryptionTests(unittest.TestCase):
    def test_cipher_round_trip_and_authentication(self):
        with tempfile.TemporaryDirectory() as directory:
            old = session_overlay.KeyProvider

            class FixedKey:
                def __init__(self, _root: Path):
                    pass

                def get(self):
                    return b"x" * 32, "test"

            session_overlay.KeyProvider = FixedKey
            try:
                cipher = session_overlay.OverlayCipher(Path(directory))
                encrypted = cipher.encrypt("eDP-1", b"png bytes")
                self.assertNotIn(b"png bytes", encrypted)
                self.assertEqual(cipher.decrypt("eDP-1", encrypted), b"png bytes")
                with self.assertRaises(Exception):
                    cipher.decrypt("HDMI-A-1", encrypted)
            finally:
                session_overlay.KeyProvider = old


if __name__ == "__main__":
    unittest.main()
