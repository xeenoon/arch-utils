"""Exercise the source-only installer fragment under a temporary home, without systemd."""

import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

ROOT = Path(__file__).resolve().parents[1]
LEGACY = ROOT / "config/systemd/legacy-app-slice.conf.in"


class BackgroundLimitsTests(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.units = self.home / ".config/systemd/user"
        self.legacy = self.units / "app.slice.d/10-cpu-reserve.conf"
        self.target = self.units / "background.slice.d/10-cpu-reserve.conf"
        self.backup = self.home / "backup"
        self.original = (
            LEGACY.read_text()
            .replace("__POOL_CPUS__", "0-5")
            .replace("__APP_MEM_HIGH__", "900M")
            .replace("__APP_MEM_MAX__", "1000M")
        )

    def install(self):
        return subprocess.run(
            [
                "bash",
                "-eu",
                "-c",
                """
            source "$REPO_DIR/scripts/background-limits.sh"
            backup_target() { cp -a -- "$1" "$HOME/backup"; }
            install_background_limits "$HOME/.config/systemd/user" 0-5 900 1000
            """,
            ],
            env={
                "PATH": os.defpath,
                "HOME": str(self.home),
                "TMPDIR": str(self.home),
                "REPO_DIR": str(ROOT),
            },
            capture_output=True,
            text=True,
            timeout=3,
            check=True,
        )

    def test_install_and_repeat_leave_apps_unrestricted(self):
        self.install()
        self.install()
        self.assertFalse(self.legacy.exists())
        self.assertIn("MemoryHigh=900M", self.target.read_text())
        self.assertIn("MemoryMax=1000M", self.target.read_text())
        self.assertFalse(self.backup.exists())

    def test_exact_legacy_file_is_backed_up_before_retirement(self):
        self.legacy.parent.mkdir(parents=True)
        self.legacy.write_text(self.original)
        self.install()
        self.assertEqual(self.backup.read_text(), self.original)
        self.assertFalse(self.legacy.exists())

    def test_custom_limits_survive(self):
        self.target.parent.mkdir(parents=True)
        self.target.write_text("personal")
        self.legacy.parent.mkdir(parents=True)
        for content in [self.original + "# custom\n", self.original.replace("0-5", "0-4")]:
            self.legacy.write_text(content)
            self.assertIn("review", self.install().stderr)
            self.assertEqual(self.legacy.read_text(), content)
            self.assertEqual(self.target.read_text(), "personal")
            self.assertFalse(self.backup.exists())

    def test_symlinks_are_never_replaced(self):
        source = self.home / "shared"
        source.write_text(self.original)
        for path in [self.legacy, self.target]:
            path.parent.mkdir(parents=True)
            path.symlink_to(source)
        self.install()
        self.assertTrue(self.target.is_symlink())
        self.assertTrue(self.legacy.is_symlink())
        self.assertEqual(source.read_text(), self.original)
        self.assertFalse(self.backup.exists())
