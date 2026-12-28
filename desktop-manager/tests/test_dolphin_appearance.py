"""Exercise the optional Dolphin setup with an isolated home and real KDE tools."""

import os
import shutil
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

INSTALLER = Path(__file__).resolve().parents[1] / "scripts/dolphin_appearance.py"


@unittest.skipUnless(shutil.which("kreadconfig6") and shutil.which("kwriteconfig6"), "needs KDE 6")
class DolphinAppearanceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.env = dict(
            os.environ,
            HOME=str(self.root),
            XDG_CONFIG_HOME=str(self.root / "config"),
            XDG_DATA_HOME=str(self.root / "data"),
            XDG_STATE_HOME=str(self.root / "state"),
        )
        self.rc = self.root / "config/dolphinrc"
        self.rc.parent.mkdir()
        self.view = self.root / "data/dolphin/view_properties/global/.directory"
        self.scheme = self.root / "data/color-schemes/DesktopInk.colors"
        self.backup = self.root / "state/desktop-manager/backups/dolphin-appearance"

    def invoke(self, action, *, success=True):
        result = subprocess.run(
            [INSTALLER, action],
            env=self.env,
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return result.stdout

    def test_preview_repeat_and_exact_undo(self):
        original = b"[General]\nVersion=202\n\n[MainWindow]\nMenuBar=Disabled\n"
        self.rc.write_bytes(original)
        self.assertIn("ColorScheme=DesktopInk", self.invoke("--preview"))
        self.assertEqual(self.rc.read_bytes(), original)
        self.assertFalse(self.backup.exists())
        self.assertFalse(self.view.exists())
        self.assertFalse(self.scheme.exists())

        self.invoke("--apply")
        self.assertIn("ColorScheme=DesktopInk", self.rc.read_text())
        self.assertIn("PreviewSize=22", self.rc.read_text())
        self.assertIn("ViewMode=1", self.view.read_text())
        self.assertIn("[Colors:View]", self.scheme.read_text())
        self.assertFalse((self.root / "config/kdeglobals").exists())
        self.assertFalse((self.root / "config/mimeapps.list").exists())
        self.invoke("--apply")
        self.assertEqual((self.backup / "dolphinrc").read_bytes(), original)
        self.invoke("--undo")
        self.assertEqual(self.rc.read_bytes(), original)
        self.assertFalse(self.view.exists())
        self.assertFalse(self.scheme.exists())

    def test_preserves_existing_preferences_and_later_edits(self):
        self.rc.write_text("[DetailsMode]\nIconSize=32\n\n[UiSettings]\nColorScheme=MyTheme\n")
        self.view.parent.mkdir(parents=True)
        self.view.write_text("[Dolphin]\nViewMode=2\n")
        self.invoke("--apply")
        self.assertIn("IconSize=32", self.rc.read_text())
        self.assertIn("ColorScheme=MyTheme", self.rc.read_text())
        self.assertFalse(self.scheme.exists())
        self.rc.write_text(
            self.rc.read_text().replace("PreviewSize=22", "PreviewSize=64")
            + "\n[MyGroup]\nLabel=Personal\n"
        )
        self.invoke("--undo")
        restored = self.rc.read_text()
        self.assertIn("IconSize=32", restored)
        self.assertIn("PreviewSize=64", restored)
        self.assertIn("Label=Personal", restored)
        self.assertNotIn("ShowStatusBar=", restored)
        self.assertEqual(self.view.read_text(), "[Dolphin]\nViewMode=2\n")

    def test_fresh_install_does_not_remove_subsequently_changed_view(self):
        self.invoke("--apply")
        self.view.write_text("[Dolphin]\nSortRole=date\n")
        self.invoke("--undo")
        self.assertFalse(self.rc.exists())
        self.assertTrue(self.view.exists())
        self.assertFalse(self.scheme.exists())

    def test_no_global_view_for_per_folder_preferences(self):
        self.rc.write_text("[General]\nGlobalViewProps=false\n")
        self.invoke("--apply")
        self.assertFalse(self.view.exists())

    def test_does_not_shadow_user_view_metadata(self):
        self.view.parent.mkdir(parents=True)
        attr = "user.kde.fm.viewproperties#1"
        try:
            os.setxattr(self.view.parent, attr, b"[Dolphin]\nVersion=4\nTimestamp=1\n")
        except OSError as error:
            self.skipTest(f"Extended attributes unavailable: {error}")
        self.assertIn(str(self.view), self.invoke("--preview"))
        custom = b"[Dolphin]\nVersion=4\nSortRole=date\n"
        os.setxattr(self.view.parent, attr, custom)
        self.invoke("--apply")
        self.assertFalse(self.view.exists())
        self.assertEqual(os.getxattr(self.view.parent, attr), custom)

    def test_existing_unrelated_palette_stops_before_mutation(self):
        self.scheme.parent.mkdir(parents=True)
        self.scheme.write_text("Custom palette")
        self.invoke("--apply", success=False)
        self.assertEqual(self.scheme.read_text(), "Custom palette")
        self.assertFalse(self.rc.exists())
        self.assertFalse(self.backup.exists())

    def test_concurrent_change_cancels_without_overwriting_the_other_writer(self):
        self.rc.write_text("[General]\nVersion=202\n")
        shim = self.root / "kwriteconfig6"
        real = shutil.which("kwriteconfig6")
        shim.write_text(
            '#!/bin/sh\nprintf "[General]\\nVersion=203\\n" > "$XDG_CONFIG_HOME/dolphinrc"\n'
            f'exec "{real}" "$@"\n'
        )
        shim.chmod(0o700)
        self.env["PATH"] = f"{self.root}:{self.env['PATH']}"
        self.invoke("--apply", success=False)
        self.assertEqual(self.rc.read_text(), "[General]\nVersion=203\n")
        self.assertFalse(self.backup.exists())
        self.assertFalse(self.scheme.exists())
        self.assertFalse(self.view.exists())
