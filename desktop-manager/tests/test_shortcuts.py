"""Exercise remaps without touching a live Sway socket or personal configuration."""

import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from control_center import settings, shortcuts

CLOSE = "Mod4+Shift+q"
INCLUDE = "include ~/.config/desktop-manager/shortcuts.conf"
REPO = shortcuts.TEMPLATE.parents[2]
CONFIG = {
    "config": "\n".join(
        line
        for line in shortcuts.TEMPLATE.read_text().replace("__REPO_DIR__", str(REPO)).splitlines()
        if not line.startswith((f"set $term {REPO}/", f"set $browser {REPO}/"))
    )
}
NORMAL = {"name": "default"}


class ShortcutTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(shortcuts, "SHORTCUTS", root / "shortcuts.conf"))
        self.enterContext(patch.object(shortcuts, "SWAY", root))
        self.enterContext(patch.object(shortcuts, "SYSTEM_INCLUDES", root / "config.d"))
        self.enterContext(patch.object(shortcuts.getpass, "getuser", return_value="tester"))
        self.sway = self.enterContext(patch.object(shortcuts, "sway"))
        self.sway.side_effect = [CONFIG, NORMAL, None]

    def test_default_catalog_tracks_sway_and_keeps_personal_overrides_last(self):
        self.assertEqual(shortcuts.load(), {})
        self.assertEqual(shortcuts.commands({}, {}), [])
        self.assertEqual(shortcuts.display(CLOSE), "Super + Shift + Q")
        template = shortcuts.TEMPLATE.read_text()
        self.assertLess(template.index("bindsym Print"), template.index(INCLUDE))
        self.assertLess(template.index(INCLUDE), template.index("include /etc/sway/config.d"))
        self.assertLess(
            template.index(INCLUDE), template.index("include ~/.config/sway/local.conf")
        )
        for key, (flag, command) in shortcuts.bindings().items():
            with self.subTest(action=key):
                self.assertNotIn("__REPO_DIR__", command)
                self.assertIn(flag, (None, "--no-repeat", "--locked"))
                self.assertNotIn(";", command)
                self.assertEqual(
                    shortcuts.commands({key: "Mod1+button8"}, {})[-1].split(" ", 1)[1],
                    f"{flag + ' ' if flag else ''}{key} {command}",
                )

    def test_keyboard_mouse_save_and_default_restore(self):
        changes = {CLOSE: "button8", "Mod4+q": "Mod1+Shift+j"}
        shortcuts.save({}, changes)
        self.assertEqual(shortcuts.load(), changes)
        self.assertEqual(
            self.sway.call_args.args[0],
            "unbindsym Mod4+Shift+q; unbindsym Mod4+q; bindsym --whole-window button8 kill; "
            "bindsym --no-repeat Mod1+Shift+j exec $center quick",
        )
        self.assertEqual(
            shortcuts.commands(changes, {})[:2],
            ["unbindsym --whole-window button8", "unbindsym Mod1+Shift+j"],
        )
        self.sway.side_effect = [CONFIG, NORMAL, None]
        shortcuts.save(changes, {})
        self.assertEqual(shortcuts.load(), {})
        self.assertNotIn("bindsym", shortcuts.SHORTCUTS.read_text())

    def test_media_flags_and_mouse_target(self):
        changes = {"XF86AudioMute": "Mod1+button2"}
        self.assertEqual(
            shortcuts.commands({}, changes),
            [
                "unbindsym --locked XF86AudioMute",
                "bindsym --locked --whole-window Mod1+button2 exec $desktop_manager/popupctl adjust volume mute",
            ],
        )
        self.assertEqual(
            shortcuts.commands(changes, {})[0], "unbindsym --locked --whole-window Mod1+button2"
        )

    def test_invalid_and_reserved_chords_never_reach_sway(self):
        for chord in (
            None,
            12,
            [],
            "q",
            "Shift+q",
            "button2",
            "Mod4+button1",
            "Control+Mod4+a",
            "Mod4+Control+3",
            "Mod4+Shift+Shift+x",
            "Mod4+q",
            "Mod4+F3",
            "Mod4+x; exit",
            "Mod4+x\nexec anything",
            "Mod4+Left",
            "Mod4+unknown",
        ):
            with self.subTest(key=chord), self.assertRaises(ValueError):
                shortcuts.save({}, {CLOSE: chord})
        with self.assertRaises(ValueError):
            shortcuts.save({}, {"kill; exit": "Mod1+x"})
        self.sway.assert_not_called()
        self.assertFalse(shortcuts.SHORTCUTS.exists())

    def test_personal_bindings_aliases_includes_cycles_and_device_flags(self):
        root = shortcuts.SWAY
        local = root / "local.conf"
        text = (
            "set $meta Super\n"
            "bindsym --no-repeat Shift+$meta+x nop personal\n"
            "bindsym --whole-window --input-device=0:0:Example BTN_EXTRA nop side\n"
            "set $launch $mod+F8\n"
            "bindsym $launch nop launch\n"
            "set $keys more*.conf\n"
            "include $keys\n"
        )
        local.write_text(text)
        (root / "more.conf").write_text(
            "include local.conf\nbindsym Ctrl+space nop other\nunbindsym Print\n"
        )
        self.assertEqual(
            shortcuts.personal_bindings(),
            {"Mod4+Shift+x", "button9", "Control+space", "Print", "Mod4+F8"},
        )
        for key in ("Mod4+Shift+x", "button9", "Control+space", "Mod4+F8"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "personal"):
                shortcuts.save({}, {CLOSE: key})
        with self.assertRaisesRegex(ValueError, "personal"):
            shortcuts.save({}, {"Print": "Mod1+h"})
        self.assertEqual(local.read_text(), text)
        self.sway.assert_not_called()

    def test_foreign_file_symlink_and_stale_state_are_preserved(self):
        target = shortcuts.SHORTCUTS
        for content in (
            "custom commands\n",
            shortcuts.HEADER + "{",
            shortcuts.render({}) + "exec other\n",
            shortcuts.HEADER + json.dumps({CLOSE: "button3"}),
            shortcuts.render({CLOSE: "button8"}),
        ):
            target.write_text(content)
            with self.assertRaises(ValueError):
                shortcuts.save({}, {CLOSE: "Mod1+m"})
            self.assertEqual(target.read_text(), content)
        target.unlink()
        target.symlink_to(shortcuts.SWAY / "missing")
        with self.assertRaises(ValueError):
            shortcuts.save({}, {CLOSE: "Mod1+m"})
        self.assertTrue(target.is_symlink())
        self.sway.assert_not_called()

    def test_defaults_preserve_personal_remaps_and_their_dependencies(self):
        saved = {"Mod4+i": "Mod4+F8", "Mod4+f": "Mod4+i", CLOSE: "Mod4+f", "Print": "Mod1+h"}
        reset = shortcuts.defaults(saved, {"Mod4+F8"})
        self.assertEqual(reset, {"Mod4+i": "Mod4+F8"})
        shortcuts.validate(reset)
        reset = shortcuts.defaults(saved, {CLOSE})
        self.assertEqual(set(reset), {"Mod4+i", "Mod4+f", CLOSE})
        shortcuts.validate(reset)

    def test_unknown_shortcut_variable_is_rejected(self):
        (shortcuts.SWAY / "local.conf").write_text("bindsym $unknown+F8 nop personal")
        with self.assertRaisesRegex(ValueError, "personal"):
            shortcuts.save({}, {CLOSE: "Mod4+F8"})
        self.sway.assert_not_called()

    def test_no_change_in_wrong_mode_old_config_or_disconnected_session(self):
        for replies in (
            [{"config": ""}],
            [{"config": None}],
            [CONFIG, []],
            [CONFIG, {"name": "resize"}],
            [subprocess.TimeoutExpired("swaymsg", 2)],
        ):
            with (
                self.subTest(replies=replies),
                self.assertRaises((RuntimeError, subprocess.TimeoutExpired)),
            ):
                self.sway.side_effect = replies
                shortcuts.save({}, {CLOSE: "Mod1+h"})
            self.assertFalse(shortcuts.SHORTCUTS.exists())

    def test_loaded_include_is_not_proof_of_an_unmodified_desktop_map(self):
        active = CONFIG["config"]
        for text in (
            active.replace("set $mod Mod4", "set $mod Mod1"),
            active + "\nbindsym Mod4+z nop personal",
            active.replace(f"set $desktop_manager {REPO}", ""),
            active.replace("bindsym $mod+Shift+q kill", "bindsym $mod+Shift+q nop custom"),
        ):
            self.sway.side_effect = [{"config": text}]
            with self.assertRaisesRegex(RuntimeError, "configuration"):
                shortcuts.save({}, {CLOSE: "Mod4+z"})
            self.assertFalse(shortcuts.SHORTCUTS.exists())
        (shortcuts.SWAY / "local.conf").write_text("bindsym Mod4+F9 nop personal")
        self.sway.side_effect = [CONFIG, NORMAL, None]
        shortcuts.save({}, {CLOSE: "Mod4+z"})
        self.assertEqual(shortcuts.load(), {CLOSE: "Mod4+z"})

    def migration_fixture(self):
        self.enterContext(patch.dict("os.environ", HOME=str(shortcuts.SWAY)))
        root = Path(shortcuts.INSTALL).expanduser()
        root.parent.mkdir(parents=True)
        root.symlink_to(shortcuts.TEMPLATE.parents[2])
        path = shortcuts.SWAY / "config"
        template = shortcuts.TEMPLATE.read_text().replace("__REPO_DIR__", str(root))
        installed = "\n".join(
            line
            for line in template.splitlines()
            if not line.startswith((f"set $term {root}/", f"set $browser {root}/"))
        )
        path.write_text(installed)
        active = installed.replace(INCLUDE, "").replace(f"set $desktop_manager {root}", "")
        return {"config": active}, {"loaded_config_file_name": str(path)}

    def test_verified_deploy_can_remap_before_reload_and_rollback(self):
        active, version = self.migration_fixture()
        self.sway.side_effect = [active, version, NORMAL, None]
        changes = {"Mod4+Tab": "Mod4+z"}
        shortcuts.save({}, changes)
        self.assertIn(
            "exec ~/.local/share/desktop-manager/current/popupctl", self.sway.call_args.args[0]
        )
        self.assertIn("exec $desktop_manager/popupctl", shortcuts.SHORTCUTS.read_text())
        self.sway.side_effect = [active, version, NORMAL, RuntimeError("partial"), None]
        with self.assertRaisesRegex(RuntimeError, "partial"):
            shortcuts.save(changes, {})
        self.assertIn(
            "Mod4+z exec ~/.local/share/desktop-manager/current/popupctl",
            self.sway.call_args.args[0],
        )
        self.assertEqual(shortcuts.load(), changes)

    def test_unrelated_config_or_untrusted_migration_is_rejected(self):
        active, version = self.migration_fixture()
        path = shortcuts.SWAY / "config"
        installed = path.read_text()
        for runtime, loaded, text in (
            (active, {"loaded_config_file_name": "/another/config"}, installed),
            ({"config": active["config"] + "\nbindsym Mod4+z nop user"}, version, installed),
            (active, version, installed.replace(INCLUDE, "")),
            (active, version, installed.replace("q kill", "q nop user")),
            (
                active,
                version,
                installed.replace("set $desktop_manager ", "set $desktop_manager x; "),
            ),
        ):
            path.write_text(text)
            self.sway.side_effect = [runtime, loaded]
            with self.assertRaisesRegex(RuntimeError, "configuration"):
                shortcuts.save({}, {CLOSE: "Mod4+z"})
            self.assertFalse(shortcuts.SHORTCUTS.exists())

    def test_partial_ipc_failure_or_disk_failure_rolls_back(self):
        for error in (RuntimeError("rejected"), OSError("disk full")):
            self.sway.side_effect = [
                CONFIG,
                NORMAL,
                error if isinstance(error, RuntimeError) else None,
                None,
            ]
            with (
                patch.object(shortcuts, "write_atomic", side_effect=error),
                self.assertRaises(type(error)),
            ):
                shortcuts.save({}, {CLOSE: "button8"})
            self.assertEqual(
                self.sway.call_args.args,
                ("unbindsym --whole-window button8; bindsym Mod4+Shift+q kill",),
            )
            self.assertFalse(shortcuts.SHORTCUTS.exists())

    @patch("control_center.settings.subprocess.run")
    def test_sway_object_reply(self, run):
        run.return_value = Mock(stdout=json.dumps(NORMAL), returncode=0)
        self.assertEqual(settings.sway("-t", "get_binding_state"), NORMAL)
        self.assertEqual(run.call_args.kwargs["timeout"], 2)
        run.return_value.stdout = "[]"
        self.assertEqual(settings.sway("-t", "get_outputs"), [])
        with self.assertRaisesRegex(RuntimeError, "acknowledge"):
            settings.sway("bindsym Mod4+x kill")

    def test_gtk_search_conflict_mouse_stage_reset_and_cancel(self):
        from control_center.shortcut_editor import ShortcutEditor
        from control_center.ui import Gtk

        if not Gtk.init_check()[0]:
            self.skipTest("GTK display required")
        (shortcuts.SWAY / "local.conf").write_text("bindsym Mod4+Shift+BTN_EXTRA nop personal")
        with patch("control_center.shortcut_editor.threading.Thread") as worker:
            editor = ShortcutEditor(Mock())
            self.assertFalse(editor.rows[CLOSE][0].get_sensitive())
            worker.call_args.kwargs["target"]()
            while Gtk.events_pending():
                Gtk.main_iteration_do(False)
        self.addCleanup(editor.widget.destroy)
        editor.search.set_text("close")
        editor.search.emit("activate")
        self.assertEqual(editor.editing, CLOSE)
        editor.key.set_active_id("g")
        self.assertFalse(editor.accept.get_sensitive())
        self.assertIn("App gallery", editor.result.get_text())
        editor.inputs["button9"].set_active(True)
        self.assertFalse(editor.accept.get_sensitive())
        self.assertIn("personal", editor.result.get_text())
        editor.inputs["button8"].set_active(True)
        self.assertTrue(editor.accept.get_sensitive())
        editor.accept.clicked()
        self.assertEqual(editor.draft, {CLOSE: "Mod4+Shift+button8"})
        editor.changed.set_active(True)
        self.assertTrue(editor.rows[CLOSE][0].get_visible())
        editor.edit(CLOSE)
        editor.select(CLOSE)
        editor.cancel()
        self.assertIn(CLOSE, editor.draft)
        editor.undo.clicked()
        self.assertTrue(editor.empty.get_visible())
        self.assertEqual(editor.draft, {})
        self.sway.assert_not_called()
