"""Exercise both Chromium entry points without launching a browser or writing user state."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from gi.repository import GioUnix

import launcher_popup as launcher
from control_center import apps


class ChromiumLaunchTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, XDG_STATE_HOME=str(root)))
        self.flag = root / "desktop-manager/session-restore.enabled"
        self.flag.parent.mkdir()
        self.file = root / "chromium.desktop"
        self.file.write_text(
            "[Desktop Entry]\nType=Application\nName=Chromium\n"
            'Exec=chromium --profile-directory="My Profile" --new-window %U\n'
            "StartupNotify=true\n"
        )
        self.app = Mock()
        self.app.get_id.return_value = "chromium.desktop"
        self.app.get_filename.return_value = str(self.file)
        self.app.get_executable.return_value = "chromium"
        self.app.launch.return_value = True
        self.item = launcher.DesktopApp("chromium.desktop", "Chromium", "", "stale --bad", ())

    def test_long_lived_launcher_and_gallery_respond_to_both_opt_in_changes(self):
        commands = []
        wrapped = Mock()
        wrapped.launch.return_value = True

        def capture(entry):
            commands.append(entry.get_string("Desktop Entry", "Exec"))
            self.assertTrue(entry.get_boolean("Desktop Entry", "StartupNotify"))
            return wrapped

        with (
            patch.object(GioUnix.DesktopAppInfo, "new", return_value=self.app),
            patch.object(GioUnix.DesktopAppInfo, "new_from_keyfile", side_effect=capture),
            patch.object(launcher.subprocess, "run") as run,
            patch.object(launcher.subprocess, "Popen") as popen,
        ):
            for enabled in (False, True, False):
                if enabled:
                    self.flag.touch()
                else:
                    self.flag.unlink(missing_ok=True)
                apps.launch(self.app)
                self.assertEqual(launcher.launch_desktop_app(self.item), (True, ""))
            self.assertEqual(self.app.launch.call_count, 4)
            self.assertEqual(wrapped.launch.call_count, 2)
            self.assertEqual(commands[0], commands[1])
            self.assertIn("chromium-with-session", commands[0])
            self.assertTrue(
                commands[0].endswith(' --profile-directory="My Profile" --new-window %U')
            )
            run.assert_not_called()
            popen.assert_not_called()

    def test_browser_shortcut_and_custom_wrapper_keep_original_launch(self):
        self.flag.touch()
        self.app.get_id.return_value = "calendar.desktop"
        apps.launch(self.app)
        self.app.get_filename.assert_not_called()
        self.app.get_id.return_value = "chromium.desktop"
        self.app.get_executable.return_value = "env"
        self.file.write_text(
            "[Desktop Entry]\nType=Application\nName=Chromium\nExec=env TEST=1 chromium %U\n"
        )
        apps.launch(self.app)
        self.assertEqual(self.app.launch.call_count, 2)

    @patch.object(launcher.subprocess, "Popen")
    def test_web_search_checks_current_opt_in(self, popen):
        for enabled in (False, True, False):
            if enabled:
                self.flag.touch()
            else:
                self.flag.unlink(missing_ok=True)
            self.assertEqual(launcher.open_google_search("some words"), (True, ""))
            executable, option, url = popen.call_args.args[0]
            self.assertEqual(
                Path(executable).name, "chromium-with-session" if enabled else "chromium"
            )
            self.assertEqual(option, "--new-window")
            self.assertTrue(url.endswith("some+words"))
