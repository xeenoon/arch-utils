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
        self.enterContext(patch.object(phone, "ROOT", self.root))
        self.call = self.enterContext(patch.object(phone, "call"))

    @patch("clipboard.clipboard_popup.request_command", return_value=(0, "panel"))
    @patch("clipboard.clipboard_popup.ensure_daemon", return_value=0)
    def test_top_bar_opens_device_panel_without_mounting_storage(self, ensure, request):
        for kind in ("phone", "tablet"):
            self.assertEqual(phone.run(kind), 0)
            request.assert_called_with(f"device {kind}")
        self.assertEqual(ensure.call_count, 2)
        self.call.assert_not_called()

    @patch("control_center.phone.subprocess.run")
    @patch("clipboard.clipboard_popup.request_command", return_value=(0, "ok"))
    @patch("clipboard.clipboard_popup.ensure_daemon", return_value=0)
    def test_old_daemon_does_not_silently_swallow_the_panel_command(self, ensure, request, notify):
        self.assertEqual(phone.run("phone"), 1)
        self.assertIn("Restart the clipboard daemon", notify.call_args.args[0][-1])
        self.call.assert_not_called()

    @patch("control_center.phone.os.execlp")
    @patch("control_center.phone.gallery")
    def test_browse_files_keeps_the_selected_tablet_and_opens_a_new_window(self, gallery, launch):
        (self.root / "tablet-id").write_text("b")
        self.call.return_value = ["a", "b"]
        gallery.return_value = self.root / "Camera folder"
        self.assertEqual(phone.run("tablet-files"), 0)
        gallery.assert_called_once_with("b", "tablet")
        launch.assert_called_once_with(
            "dolphin", "dolphin", "--new-window", str(gallery.return_value)
        )

    def test_selected_phone_never_falls_back_to_another_device(self):
        (self.root / "phone-id").write_text("my_phone\n")
        self.call.return_value = ["someone_else"]
        with self.assertRaisesRegex(RuntimeError, "offline"):
            phone.select_device("phone")
        self.assertEqual(self.call.call_args.args[-1].unpack(), (True, True))

    def test_ambiguous_selection_needs_explicit_preference(self):
        self.call.return_value = ["a", "b"]
        with self.assertRaises(RuntimeError):
            phone.select_device("phone")

    def test_clipboard_action_uses_only_the_selected_device(self):
        (self.root / "phone-id").write_text("b\n")
        self.call.side_effect = [["a", "b"], None]
        self.assertEqual(phone.run("phone-clipboard"), 0)
        self.assertEqual(
            self.call.call_args.args,
            ("/modules/kdeconnect/devices/b/clipboard", "device.clipboard", "sendClipboard"),
        )

    def test_missing_pins_cannot_cross_devices(self):
        self.call.return_value = ["only"]
        self.assertEqual(phone.select_device("phone"), "only")
        with self.assertRaisesRegex(RuntimeError, "tablet-id"):
            phone.select_device("tablet")
        (self.root / "tablet-id").write_text("only")
        with self.assertRaisesRegex(RuntimeError, "phone-id"):
            phone.select_device("phone")

    def test_tablet_clipboard_uses_the_tablet_even_when_both_are_online(self):
        (self.root / "phone-id").write_text("a")
        (self.root / "tablet-id").write_text("b")
        self.call.side_effect = [["a", "b"], None]
        self.assertEqual(phone.run("tablet-clipboard"), 0)
        self.call.assert_called_with(
            "/modules/kdeconnect/devices/b/clipboard", "device.clipboard", "sendClipboard"
        )

    def test_disconnected_tablet_does_not_open_the_phone(self):
        (self.root / "tablet-id").write_text("b")
        self.call.return_value = ["a"]
        with self.assertRaisesRegex(RuntimeError, "tablet is offline"):
            phone.select_device("tablet")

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
        self.call.side_effect = [True, str(self.root), True]
        with self.assertRaisesRegex(RuntimeError, "disconnected"):
            phone.gallery("device")

    @patch("control_center.phone.time.monotonic", side_effect=[0, 4, 5])
    def test_retries_when_sshfs_drops_during_startup(self, _clock):
        self.call.side_effect = [True, str(self.root), False, False, True, str(self.root), {}]
        with patch.object(Path, "is_mount", side_effect=[False, True]):
            self.assertEqual(phone.gallery("device", "tablet"), self.root)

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
        for kind in ("phone", "tablet"):
            self.assertIn(f"custom/{kind}", bar["modules-right"])
            actions = bar[f"custom/{kind}"]
            self.assertEqual(actions["on-click"], f"__REPO_DIR__/control-center {kind}")
            self.assertEqual(
                actions["on-click-middle"], f"__REPO_DIR__/control-center {kind}-clipboard"
            )
            self.assertEqual(actions["on-click-right"], "kdeconnect-app")
        self.assertIn("tablet-id", bar["custom/tablet"]["exec"])
