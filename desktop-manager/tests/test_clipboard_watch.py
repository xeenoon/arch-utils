"""Run the real clipboard watcher on a fresh, headless Wayland socket only."""

import os
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from clipboard.clipboard_popup import ClipboardBackend, HistoryStore, migrate_daemon

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(
    os.getuid()
    and all(
        shutil.which(command) for command in ("sway", "wl-copy", "wl-paste", "make")
    ),
    "needs unprivileged Sway and wl-clipboard",
)
class WatchTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = {
            "HOME": str(home),
            "XDG_RUNTIME_DIR": str(home),
            "PATH": os.environ["PATH"],
            "WLR_BACKENDS": "headless",
            "WLR_RENDERER": "pixman",
            "WLR_HEADLESS_OUTPUTS": "1",
        }
        self.log = self.enterContext(patch("clipboard.clipboard_popup.log"))
        source = home / "read-only checkout"
        source.mkdir()
        for name in ("Makefile", "offer_watch.c"):
            shutil.copyfile(ROOT / "clipboard" / name, source / name)
            (source / name).chmod(0o444)
        source.chmod(0o555)
        self.addCleanup(source.chmod, 0o755)
        self.env["XDG_DATA_HOME"] = str(home / "user data")
        subprocess.run(
            ["make", "-s", "-C", str(source)],
            env=self.env,
            check=True,
            timeout=20,
        )
        config = home / "config"
        config.write_text("seat seat0 fallback true\n")
        sway = subprocess.Popen(
            ["sway", "-c", str(config)], env=self.env, stderr=subprocess.DEVNULL
        )
        self.addCleanup(self.stop, sway)
        ipc = home / f"sway-ipc.{os.getuid()}.{sway.pid}.sock"
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            sockets = [p for p in home.glob("wayland-*") if p.is_socket()]
            if ipc.is_socket() and sockets:
                break
            time.sleep(0.02)
        self.assertTrue(ipc.is_socket())
        self.assertEqual(len(sockets), 1)
        self.env.update(
            WAYLAND_DISPLAY=sockets[0].name, SWAYSOCK=str(ipc), I3SOCK=str(ipc)
        )
        self.watcher = home / "user data/desktop-manager/clipboard/offer-watch"
        self.store = HistoryStore(home / "history")

    @staticmethod
    def stop(proc):
        proc.terminate()
        proc.wait(timeout=3)

    def copy(self, data, mime="text/plain", *options):
        subprocess.run(
            ["wl-copy", "--type", mime, *options],
            env=self.env,
            input=data,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=2,
        )

    def test_initial_ordinary_private_unsupported_and_image_offers(self):
        changed = threading.Event()
        self.copy(b"before startup")
        backend = ClipboardBackend(self.watcher)
        # Only this subprocess gets the isolated display. No change to GTK's own display.
        real_popen = subprocess.Popen
        with patch(
            "clipboard.clipboard_popup.subprocess.Popen",
            side_effect=lambda *a, **kw: real_popen(*a, **kw, env=self.env),
        ):
            watcher = backend.start_watch(self.store, changed.set)
        self.addCleanup(self.stop, watcher)
        self.assertTrue(changed.wait(2))
        changed.clear()
        self.copy(b"001234", "text/plain", "--sensitive")
        self.copy(b"private application data", "application/x-synthetic-record")
        self.copy(b"primary", "text/plain", "--primary")
        self.assertFalse(changed.wait(0.15))
        self.assertEqual([item.text for item in self.store.all()], ["before startup"])
        png = b"\x89PNG\r\n\x1a\nsynthetic image payload"
        self.copy(png, "image/png")
        self.assertTrue(changed.wait(2))
        image, original = self.store.all()
        self.assertEqual(self.store.resolve_image_path(image).read_bytes(), png)
        self.assertEqual(original.text, "before startup")
        self.assertNotIn("001234", self.store.index_path.read_text())
        watcher.terminate()
        deadline = time.monotonic() + 2
        while not self.log.called and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertIsNotNone(watcher.returncode)
        self.assertIn("reload Sway", self.log.call_args.args[0])

    def test_unrelated_same_user_socket_receives_no_probe(self):
        path = str(Path(self.env["HOME"]) / "unrelated.sock")
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(path)
            server.listen(1)
            server.settimeout(2)
            with patch.dict(os.environ, self.env, CLIPBOARD_POPUP_SOCK=path):
                self.assertFalse(migrate_daemon())
            peer, _ = server.accept()
            with peer:
                peer.settimeout(1)
                self.assertEqual(peer.recv(256), b"")

    def test_only_upgrade_legacy_owner_and_its_own_watcher(self):
        home = Path(self.env["HOME"])
        script = home / "clipboard_popup.py"
        script.write_text("""
import os, socket, subprocess, sys
if sys.argv[1:] != ["daemon"]:
    raise SystemExit(0)
with socket.socket(socket.AF_UNIX) as server:
    server.bind(os.environ["CLIPBOARD_POPUP_SOCK"])
    server.listen()
    watch = subprocess.Popen(["wl-paste", "--watch", sys.executable, __file__, "capture-hook"])
    print(watch.pid, flush=True)
    while True:
        connection, _ = server.accept()
        with connection:
            if connection.recv(256) == b"capture-version":
                connection.sendall(b"ok")
""")
        self.env["CLIPBOARD_POPUP_SOCK"] = str(home / "panel.sock")
        owner = subprocess.Popen(
            [sys.executable, str(script), "daemon"],
            env=self.env,
            stdout=subprocess.PIPE,
        )
        self.addCleanup(self.stop, owner)
        self.addCleanup(owner.stdout.close)
        outsider = subprocess.Popen(["wl-paste", "--watch", "true"], env=self.env)
        self.addCleanup(self.stop, outsider)
        self.assertTrue(select.select([owner.stdout], [], [], 2)[0])
        fd = os.pidfd_open(int(owner.stdout.readline()))
        self.addCleanup(os.close, fd)
        with (
            patch.dict(os.environ, self.env),
            patch("clipboard.clipboard_popup.__file__", str(script)),
        ):
            with patch.dict(os.environ, WAYLAND_DISPLAY="another-wayland"):
                self.assertFalse(migrate_daemon())
            self.assertIsNone(owner.poll())
            self.assertTrue(migrate_daemon())
        self.assertTrue(select.select([fd], [], [], 2)[0])
        self.assertIsNotNone(owner.poll())
        self.assertIsNone(outsider.poll())

    def test_watcher_exits_when_parent_is_killed(self):
        runner = (
            "import os, subprocess, sys, time; "
            "proc = subprocess.Popen([sys.argv[1], str(os.getpid())], stdout=subprocess.DEVNULL); "
            "print(proc.pid, flush=True); time.sleep(10)"
        )
        with subprocess.Popen(
            [sys.executable, "-c", runner, str(self.watcher)],
            env=self.env,
            stdout=subprocess.PIPE,
        ) as parent:
            try:
                self.assertTrue(select.select([parent.stdout], [], [], 2)[0])
                fd = os.pidfd_open(int(parent.stdout.readline()))
                self.addCleanup(os.close, fd)
                self.assertFalse(select.select([fd], [], [], 0.15)[0])
            finally:
                parent.kill()
            self.assertTrue(select.select([fd], [], [], 2)[0])
