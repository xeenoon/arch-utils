from __future__ import annotations

import base64
import hashlib
import json
import subprocess
import unittest
from pathlib import Path

from chromium_session import EXTENSION_ID
from chromium_session.install import manifest

ROOT = Path(__file__).resolve().parents[1]


class ExtensionStaticTests(unittest.TestCase):
    def test_manifest_has_stable_expected_id_and_incognito_split(self) -> None:
        value = json.loads((ROOT / "extension/manifest.json").read_text())
        public_key = base64.b64decode(value["key"])
        digest = hashlib.sha256(public_key).digest()[:16]
        actual = "".join(chr(97 + (byte >> 4)) + chr(97 + (byte & 15)) for byte in digest)
        self.assertEqual(actual, EXTENSION_ID)
        self.assertEqual(value["incognito"], "split")
        self.assertIn("pageCapture", value["permissions"])
        self.assertIn("cookies", value["permissions"])
        self.assertIn("nativeMessaging", value["permissions"])
        self.assertEqual(value["host_permissions"], ["<all_urls>"])

    def test_native_manifest_only_allows_our_stable_extension(self) -> None:
        value = manifest()
        self.assertEqual(value["allowed_origins"], [f"chrome-extension://{EXTENSION_ID}/"])
        self.assertTrue(Path(str(value["path"])).is_absolute())

    def test_service_worker_parses(self) -> None:
        result = subprocess.run(
            ["node", "--check", str(ROOT / "extension/service_worker.js")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_ephemeral_chat_and_hung_page_guards_are_present(self) -> None:
        source = (ROOT / "extension/service_worker.js").read_text()
        self.assertIn("chatgpt-temporary", source)
        self.assertIn("data-message-author-role", source)
        self.assertIn("archive_preferred", source)
        self.assertIn("MHTML_CAPTURE_TIMEOUT_MS", source)
        self.assertIn("only_urls", source)


if __name__ == "__main__":
    unittest.main()
