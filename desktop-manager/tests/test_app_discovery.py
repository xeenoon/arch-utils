"""Only read desktop metadata or mock launch calls. No personal apps are started."""

from unittest import TestCase
from unittest.mock import Mock, patch

from gi.repository import GioUnix, GLib

import launcher_popup as launcher
from control_center import apps, library


def info(name, command, extra=""):
    file = GLib.KeyFile()
    file.load_from_data(
        text := f"[Desktop Entry]\nType=Application\nName={name}\nExec={command}\n{extra}\n",
        len(text.encode()),
        GLib.KeyFileFlags.NONE,
    )
    return GioUnix.DesktopAppInfo.new_from_keyfile(file)


class DiscoveryTests(TestCase):
    def test_gallery_and_quick_share_an_invalidated_catalog(self):
        monitor = Mock()
        initial = {"old.desktop": Mock()}
        updated = {"new.desktop": Mock()}
        with (
            patch.object(library.Gio.AppInfoMonitor, "get", return_value=monitor),
            patch.object(apps, "catalog", side_effect=[initial, updated]) as catalog,
            patch.object(library, "load_pins", side_effect=[["old.desktop"], ["new.desktop"]]),
        ):
            collection = library.Library(Mock())
            old_page = collection.gallery_page = Mock()
            collection.pin_buttons["old.desktop"] = Mock()
            collection.refresh_catalog()
            self.assertEqual(catalog.call_count, 1)
            collection.invalidate_apps()
            collection.refresh_catalog()
            self.assertEqual(collection.apps, updated)
            self.assertEqual(collection.pins, ["new.desktop"])
            self.assertIsNone(collection.gallery_page)
            self.assertFalse(collection.pin_buttons)
            old_page.destroy.assert_called_once()
            collection.refresh_catalog()
            self.assertEqual(catalog.call_count, 2)
            collection.disconnect_monitor()
            monitor.disconnect.assert_called_once_with(monitor.connect.return_value)

    def test_flatpak_and_calendar_are_distinct(self):
        client = "com.example.desktop.notion.desktop"
        entries = {
            client: info(
                "Notion", "/usr/bin/true run @@u %u @@", "X-Flatpak=com.example.desktop.notion"
            ),
            "calendar.desktop": info(
                "Notion Calendar", "/usr/bin/true --app=https://calendar.example/"
            ),
        }
        with patch.object(apps, "catalog", return_value=entries):
            catalog = launcher.load_desktop_apps()
        trie = launcher.build_trie(catalog)
        for query, key in [
            ("Notion", client),
            ("Notion Desktop", client),
            ("Notion Calendar", "calendar.desktop"),
        ]:
            prefix = launcher.normalize_alias(query)
            best = min(
                trie.search_prefix(prefix),
                key=lambda candidate: launcher.app_rank(catalog[candidate], prefix),
            )
            self.assertEqual(best, key)
        self.assertIn("Notion Desktop", apps.aliases(entries[client], client))

    @patch("launcher_popup.subprocess.Popen")
    @patch("launcher_popup.subprocess.run")
    def test_wrappers_and_chromium_named_apps_keep_desktop_ids(self, run, popen):
        run.return_value.returncode = 0
        for key, command in [
            ("org.chromium.Chromium.desktop", "flatpak run org.chromium.Chromium"),
            ("web.desktop", "/opt/chromium --app=https://example.org/"),
            ("terminal.desktop", "foot"),
            ("org.example.Client.desktop", "/opt/client.AppImage %U"),
            (
                "com.example.desktop.notion.desktop",
                "flatpak run --file-forwarding com.example.desktop.notion @@u %u @@",
            ),
        ]:
            app = launcher.DesktopApp(key, "Example", "", command, ())
            self.assertTrue(launcher.launch_desktop_app(app)[0])
            self.assertEqual(run.call_args.args[0], ["gtk-launch", key])
        popen.assert_not_called()

    @patch("launcher_popup.subprocess.Popen")
    @patch("launcher_popup.subprocess.run")
    def test_failed_launch_does_not_replay_raw_exec(self, run, popen):
        run.return_value.returncode = 1
        app = launcher.DesktopApp("sample.desktop", "Sample", "", "flatpak run @@u %u @@", ())
        self.assertFalse(launcher.launch_desktop_app(app)[0])
        popen.assert_not_called()

    def test_gallery_launch_failure_is_not_silently_successful(self):
        app = Mock()
        app.launch.return_value = False
        with self.assertRaisesRegex(RuntimeError, "Could not open"):
            apps.launch(app)
