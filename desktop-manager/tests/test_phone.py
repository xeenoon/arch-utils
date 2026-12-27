"""Phone actions must use the selected paired device and a real local mount."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from control_center import phone


class PhoneTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(phone, "DEVICE_FILE", self.root / "phone-id"))
        self.call = self.enterContext(patch.object(phone, "call"))

    def test_selected_phone_never_falls_back_to_another_device(self):
        phone.DEVICE_FILE.write_text("my_phone\n")
        self.call.return_value = ["someone_else"]
        with self.assertRaisesRegex(RuntimeError, "offline"):
            phone.select_phone()
        self.assertEqual(self.call.call_args.args[-1].unpack(), (True, True))

    def test_ambiguous_selection_needs_explicit_preference(self):
        self.call.return_value = ["a", "b"]
        with self.assertRaises(RuntimeError):
            phone.select_phone()

    def test_clipboard_action_uses_only_the_selected_device(self):
        phone.DEVICE_FILE.write_text("b\n")
        self.call.side_effect = [["a", "b"], None]
        self.assertEqual(phone.run("phone-clipboard"), 0)
        self.assertEqual(
            self.call.call_args.args,
            ("/modules/kdeconnect/devices/b/clipboard", "device.clipboard", "sendClipboard"),
        )

    def test_permissions_error_is_actionable(self):
        self.call.side_effect = [False, False, "Permissions missing: filesystem access"]
        with self.assertRaisesRegex(RuntimeError, "allow Filesystem access"):
            phone.gallery("device")

    @patch("control_center.phone.time.sleep")
    def test_first_click_waits_for_sshfs_after_kde_reports_success(self, sleep):
        camera = self.root / "DCIM/Camera"
        camera.mkdir(parents=True)
        self.call.side_effect = [False, True, str(self.root), {str(self.root): "Storage"}]
        with patch.object(Path, "is_mount", side_effect=[False, True]):
            self.assertEqual(phone.gallery("device"), camera)
        sleep.assert_called_once()

    @patch("control_center.phone.time.monotonic", side_effect=[0, 4])
    def test_disconnected_mount_does_not_open_an_empty_folder(self, _clock):
        self.call.side_effect = [True, str(self.root)]
        with self.assertRaisesRegex(RuntimeError, "disconnected"):
            phone.gallery("device")

    def test_camera_with_volume_or_folder_grant(self):
        volume = self.root / "storage/emulated/0"
        camera = volume / "DCIM/Camera"
        camera.mkdir(parents=True)
        for folder in (volume, volume / "DCIM"):
            self.assertEqual(phone.camera_folder(self.root, {str(folder): "Photos"}), camera)

    def test_paths_outside_phone_are_ignored(self):
        mount = self.root / "mount"
        mount.mkdir()
        (self.root / "Camera").mkdir()
        (mount / "Camera").symlink_to(self.root / "Camera")
        self.assertEqual(phone.camera_folder(mount, [self.root, mount]), mount)

    def test_waybar_clicks(self):
        config = Path(__file__).resolve().parents[1] / "config/waybar/config"
        bar = next(bar for bar in json.loads(config.read_text()) if bar["id"] == "mainbar")
        self.assertIn("custom/phone", bar["modules-right"])
        actions = bar["custom/phone"]
        self.assertEqual(actions["on-click"], "__REPO_DIR__/control-center phone")
        self.assertEqual(actions["on-click-middle"], "__REPO_DIR__/control-center phone-clipboard")
        self.assertEqual(actions["on-click-right"], "kdeconnect-app")
