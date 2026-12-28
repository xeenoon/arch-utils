"""Regression tests without opening windows or changing the running desktop."""

import json
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from control_center import apps, displays, settings
from control_center.settings import Interface, Settings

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

    @patch("gi.repository.Gio.Subprocess.new")
    @patch.dict("os.environ", SWAYSOCK="/isolated/sway-ipc.1000.456.sock")
    def test_interface_defaults_are_off_and_saved_choices_are_scoped(self, spawn):
        path = settings.SETTINGS.with_name("interface.json")
        with patch.object(settings, "INTERFACE", path):
            settings.SETTINGS.write_text('{"inner": 7}')
            settings.save_pins(["missing.desktop"])
            self.assertEqual(Interface.load(), Interface())
            self.assertFalse(any(asdict(Interface.load()).values()))
            self.assertFalse(path.exists())
            self.assertTrue(all(asdict(Interface.show_all()).values()))
            chosen = Interface(gallery=True, hints=True)
            chosen.save()
            self.assertEqual(Interface.load(), chosen)
            spawn.assert_called_once()
            self.assertIn("456", spawn.call_args.args[0])
            Interface().save()
            self.assertFalse(any(json.loads(path.read_text()).values()))
            self.assertEqual(Interface.load(), Interface())
            self.assertEqual(Settings.load().inner, 7)
            self.assertEqual(settings.load_pins([]), ["missing.desktop"])

    def test_interface_validates_every_flag_and_survives_bad_files(self):
        path = settings.SETTINGS.with_name("interface.json")
        with patch.object(settings, "INTERFACE", path):
            for key in Interface.__dataclass_fields__:
                for value in (0, "false", None):
                    with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                        Interface(**{key: value})
            for bad in ('{"gallery":1}', '["invalid"]', "{", '{"unknown": false}'):
                path.write_text(bad)
                self.assertEqual(Interface.load(), Interface())
            path.write_text('{"quick":true, "phone":false}')
            self.assertEqual(Interface.load(), Interface(quick=True))
            self.assertFalse(Interface.load().gallery)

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
    def test_integrated_editor_snapshots_before_preview_without_writing(self, connected, popen):
        from control_center import display_layout as layout

        outputs = [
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
        connected.return_value = outputs
        state = layout.state(displays.connected())
        restore = layout.directives({}, state["HDMI-A-1"])
        self.assertEqual(restore["mode"], "mode 1920x1200@59.94Hz")
        self.assertEqual(restore["pos"], "pos -800 10")
        self.assertEqual(restore["transform"], "transform 90")
        self.assertEqual(restore["scale"], "scale 1.5")
        self.assertEqual(layout.directives({}, state["DP-1"]), {"active": "disable"})
        self.assertFalse(displays.OUTPUTS.exists())
        displays.OUTPUTS.write_text("existing layout")
        self.assertEqual(layout.state(displays.connected()), state)
        self.assertEqual(displays.OUTPUTS.read_text(), "existing layout")
        popen.assert_not_called()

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
    def test_switch_knob_is_light_and_inside_the_track_in_both_states(self):
        import cairo

        from control_center.ui import Gdk, Gtk

        if not Gtk.init_check()[0]:
            self.skipTest("GTK display required")
        css = Gtk.CssProvider()
        css.load_from_path(str(ROOT / "control_center/style.css"))
        screen = Gdk.Screen.get_default()
        Gtk.StyleContext.add_provider_for_screen(
            screen, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        self.addCleanup(Gtk.StyleContext.remove_provider_for_screen, screen, css)
        for active in (False, True):
            with self.subTest(active=active):
                window = Gtk.OffscreenWindow()
                self.addCleanup(window.destroy)
                switch = Gtk.Switch(active=active)
                switch.set_direction(Gtk.TextDirection.LTR)
                window.add(switch)
                window.show_all()
                window.draw(cairo.Context(window.get_surface()))
                image = window.get_pixbuf()
                pixels = image.get_pixels()
                width, height = image.get_width(), image.get_height()

                def brightness(x, y, image=image, pixels=pixels):
                    offset = y * image.get_rowstride() + x * image.get_n_channels()
                    return sum(pixels[offset : offset + 3]) / 3

                # The track should remain visible above, below and beyond the knob.
                x = 3 * width // 4 if active else width // 4
                edge = width - 2 if active else 1
                knob = brightness(x, height // 2)
                for px, py in ((x, 1), (x, height - 2), (edge, height // 2)):
                    self.assertGreater(knob, brightness(px, py) + 50)

    def test_overview_and_optional_bar_buttons(self):
        config = (ROOT / "config/sway/config").read_text()
        bar = json.loads((ROOT / "config/waybar/config").read_text())[0]
        self.assertIn("bindsym $mod+Shift+q kill", config)
        self.assertEqual(config.count("swaybar_command waybar"), 1)
        route = bar["custom/focused-window"]["on-click"]
        self.assertEqual(route, bar["custom/add-workspace"]["on-click-right"])
        self.assertIn(f"$mod+Tab exec {route}", config)
        for key in settings.BAR_ITEMS:
            item = bar[f"custom/{key}"]
            self.assertIn(f"control-center --bar-item {key}", item["exec"])
            self.assertEqual(item["signal"], 10)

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
