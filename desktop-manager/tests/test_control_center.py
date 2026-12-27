"""Regression tests without opening windows or changing the running desktop."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from control_center import apps, displays, settings
from control_center.settings import Settings

ROOT = Path(__file__).resolve().parents[1]


class UserFilesTests(TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        for module, key in [(settings, "SETTINGS"), (settings, "PINS"), (displays, "OUTPUTS")]:
            self.enterContext(patch.object(module, key, folder / key))

    @patch("control_center.settings.sway")
    def test_apply_and_restore(self, sway):
        prefs = Settings(top=True, inner=8, bottom=False, scroll=75, natural=False)
        prefs.save()
        self.assertEqual(prefs, Settings.load())
        commands = sway.call_args.args[0]
        self.assertIn("bar mainbar mode dock", commands)
        self.assertIn("bar bottombar mode hide", commands)
        self.assertIn("gaps inner all set 8", commands)
        self.assertIn("scroll_factor 0.75", commands)
        self.assertIn("natural_scroll disabled", commands)

    @patch("control_center.settings.sway")
    def test_failed_apply_restores_previous_settings(self, sway):
        Settings(inner=4).save()
        sway.side_effect = [RuntimeError("command rejected"), None]
        with self.assertRaisesRegex(RuntimeError, "rejected"):
            Settings(inner=8).save()
        self.assertEqual(Settings.load().inner, 4)
        self.assertIn("gaps inner all set 4", sway.call_args.args[0])

    def test_reject_invalid_input(self):
        for kwargs in (
            {"inner": -1},
            {"scroll": 0},
            {"tap": 1},
            {"outer": True},
            {"top": "dock; exit"},
            {"inner": 1.5},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                Settings(**kwargs)

    def test_empty_pins_survive_reload(self):
        available = ["foot.desktop"]
        self.assertEqual(settings.load_pins(available), available)
        settings.save_pins([])
        self.assertEqual(settings.load_pins(available), [])

    @patch("control_center.apps.catalog")
    def test_gallery_reuses_tiles_and_reflects_quick_app_removal(self, catalog):
        from control_center.library import Library
        from control_center.ui import Gtk

        if not Gtk.init_check()[0]:
            self.skipTest("GTK display required")
        app = Mock()
        app.get_display_name.return_value = "Sample"
        app.get_description.return_value = ""
        app.get_icon.return_value = None
        key = "sample.desktop"
        catalog.return_value = {key: app}
        library = Library(Mock())
        page = library.gallery()
        self.addCleanup(page.destroy)
        pin = library.pin_buttons[key]
        pin.clicked()
        self.assertTrue(pin.get_style_context().has_class("pinned"))
        library.search.set_text("no match")
        library.remove(key)
        self.assertIs(library.gallery(), page)
        self.assertEqual(library.search.get_text(), "")
        self.assertEqual(library.matches, [key])
        self.assertFalse(pin.get_style_context().has_class("pinned"))

    @patch("control_center.apps.launch")
    @patch("control_center.apps.catalog")
    def test_missing_pin_does_not_shift_shortcuts(self, catalog, launch):
        app = Mock()
        catalog.return_value = {"foot.desktop": app}
        settings.save_pins(["missing.desktop", "foot.desktop"])
        self.assertFalse(apps.launch_slot(1))
        self.assertFalse(apps.launch_slot(3))
        self.assertTrue(apps.launch_slot(2))
        launch.assert_called_once_with(app)

    @patch("control_center.displays.subprocess.Popen")
    @patch("control_center.displays.connected")
    def test_first_launch_seeds_editor_rollback_only_once(self, connected, popen):
        connected.return_value = [
            {
                "name": "HDMI-A-1",
                "active": True,
                "transform": "90",
                "scale": 1.5,
                "current_mode": {"width": 1920, "height": 1200, "refresh": 59940},
                "rect": {"x": -800, "y": 10},
            },
            {"name": "DP-1", "active": False},
        ]
        displays.edit()
        layout = displays.OUTPUTS.read_text()
        self.assertIn("mode 1920x1200@59.94Hz", layout)
        self.assertIn("pos -800 10", layout)
        self.assertIn("transform 90", layout)
        self.assertIn("scale 1.5", layout)
        self.assertIn("disable", layout)
        displays.OUTPUTS.write_text("existing layout")
        displays.edit()
        self.assertEqual(displays.OUTPUTS.read_text(), "existing layout")
        self.assertIn(str(displays.OUTPUTS), popen.call_args.args[0])

    @patch("control_center.settings.subprocess.run")
    def test_partial_failure_is_reported(self, run):
        run.return_value.stdout = '[{"success":true},{"success":false,"error":"bad mode"}]'
        with self.assertRaisesRegex(RuntimeError, "bad mode"):
            Settings().apply()


class WindowActivationTests(TestCase):
    @patch("control_center.window.sway")
    @patch("control_center.window.Window")
    def test_reopening_brings_existing_window_to_current_workspace(self, window, sway):
        from control_center.window import Center

        app, command = Mock(), Mock()
        command.get_arguments.return_value = ["control-center", "gallery"]
        app.get_active_window.return_value = None
        Center.do_command_line(app, command)
        sway.assert_not_called()

        app.get_active_window.return_value = window.return_value
        command.get_arguments.return_value = ["control-center", "settings"]
        Center.do_command_line(app, command)
        window.assert_called_once_with(app)
        sway.assert_called_once()
        selector, action = sway.call_args.args[0].split("] ", 1)
        self.assertIn("archutils", selector)
        self.assertIn("move container to workspace current", action)
        self.assertTrue(action.endswith("focus"))
        window.return_value.show_page.assert_called_with("settings")


class IntegrationTests(TestCase):
    def test_routes_match_installed_controls(self):
        config = (ROOT / "config/sway/config").read_text()
        bar = json.loads((ROOT / "config/waybar/config").read_text())[0]
        for key in ("gallery", "quick", "settings"):
            self.assertIn(f"custom/{key}", bar["modules-left"])
            self.assertEqual(bar[f"custom/{key}"]["on-click"], f"__REPO_DIR__/control-center {key}")
        self.assertIn("control-center displays", bar["custom/settings"]["on-click-right"])
        for slot in range(1, settings.SLOTS + 1):
            self.assertIn(f"$mod+F{slot} exec $center --slot {slot}", config)
        for name in ("outputs", "workspaces", "local.conf"):
            self.assertIn(f"include ~/.config/sway/{name}", config)
