from __future__ import annotations

import io
import json
import struct
import unittest

from chromium_session.native_host import read_native_message, write_native_message


class NativeMessagingTests(unittest.TestCase):
    def test_chrome_framing_round_trip(self) -> None:
        stream = io.BytesIO()
        message = {"type": "test", "unicode": "tea \u2615", "nested": {"ok": True}}
        write_native_message(stream, message)
        stream.seek(0)
        self.assertEqual(read_native_message(stream), message)

    def test_rejects_truncated_payload(self) -> None:
        stream = io.BytesIO(struct.pack("<I", 20) + json.dumps({"x": 1}).encode())
        with self.assertRaises(EOFError):
            read_native_message(stream)


if __name__ == "__main__":
    unittest.main()

