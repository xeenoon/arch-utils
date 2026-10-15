#!/usr/bin/env python3
"""Destructive tmux-resurrect proof, isolated from the user's tmux server."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import uuid


REPO = Path(__file__).resolve().parents[1]
CLI = REPO / "terminal_session.py"


class TerminalSessionProof(unittest.TestCase):
    maxDiff = None

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="wifi-popup-terminal-proof-")
        self.root = Path(self.temporary.name)
        self.sockets = self.root / "sockets"
        self.state = self.root / "state"
        self.cwd_a = self.root / "project alpha"
        self.cwd_b = self.root / "project-beta"
        for directory in (self.sockets, self.cwd_a, self.cwd_b):
            directory.mkdir(parents=True)
        self.socket_name = "proof-" + uuid.uuid4().hex[:12]
        self.env = os.environ.copy()
        self.env["TMUX_TMPDIR"] = str(self.sockets)
        self.common = [
            sys.executable,
            str(CLI),
            "--state-dir",
            str(self.state),
            "--socket-name",
            self.socket_name,
            "--tmux-config",
            "/dev/null",
        ]

    def tearDown(self) -> None:
        self.tmux("kill-server", check=False)
        self.temporary.cleanup()

    def tmux(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            ["tmux", "-L", self.socket_name, *args],
            env=self.env,
            text=True,
            capture_output=True,
            check=False,
        )
        if check and result.returncode:
            self.fail(f"tmux {' '.join(args)} failed: {result.stderr}")
        return result

    def cli(self, action: str, *args: str) -> tuple[dict, subprocess.CompletedProcess[str]]:
        result = subprocess.run(
            [*self.common, action, *args],
            env=self.env,
            cwd=REPO,
            text=True,
            capture_output=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(
            result.returncode,
            0,
            f"terminal CLI failed\nstdout={result.stdout}\nstderr={result.stderr}",
        )
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 1, f"stdout contract was not one JSON line: {lines!r}")
        return json.loads(lines[0]), result

    def create_workspace(self) -> None:
        self.tmux(
            "-f",
            "/dev/null",
            "new-session",
            "-d",
            "-s",
            "alpha",
            "-n",
            "code",
            "-c",
            str(self.cwd_a),
            "-x",
            "110",
            "-y",
            "36",
        )
        self.tmux("split-window", "-h", "-p", "35", "-t", "alpha:0", "-c", str(self.cwd_b))
        self.tmux("select-pane", "-t", "alpha:0.0", "-T", "scrollback-proof")
        self.tmux("select-pane", "-t", "alpha:0.1", "-T", "process-proof")
        # Bash brace expansion runs inside the pane.  Do not use `exec`: the
        # shell must remain the pane process so resurrect can inspect its tail
        # child and preserve the exact `-f /dev/null` arguments.
        self.tmux(
            "send-keys",
            "-t",
            "alpha:0.0",
            "printf 'SCROLLBACK-BEGIN-7f643d\\n'; "
            "for i in {1..180}; do printf 'HISTORY-LINE-%03d\\n' \"$i\"; done; "
            "tail -f /dev/null",
            "Enter",
        )
        self.tmux(
            "send-keys",
            "-t",
            "alpha:0.1",
            "printf 'RIGHT-PANE-MARKER-a82c19\\n'; tail -f /dev/null",
            "Enter",
        )

        self.tmux("new-window", "-d", "-t", "alpha:1", "-n", "logs", "-c", str(self.cwd_b))
        self.tmux("split-window", "-v", "-p", "40", "-t", "alpha:1", "-c", str(self.cwd_a))
        self.tmux(
            "send-keys", "-t", "alpha:1.0", "printf 'LOG-TOP\\n'; tail -f /dev/null", "Enter"
        )
        self.tmux(
            "send-keys", "-t", "alpha:1.1", "printf 'LOG-BOTTOM\\n'; tail -f /dev/null", "Enter"
        )
        self.tmux("select-window", "-t", "alpha:0")
        self.tmux("select-pane", "-t", "alpha:0.1")
        time.sleep(0.35)

    def wait_for_tail_processes(self, expected: int) -> None:
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            result = self.tmux("list-panes", "-a", "-F", "#{pane_current_command}")
            if result.stdout.splitlines().count("tail") == expected:
                return
            time.sleep(0.05)
        self.fail(f"tail processes did not restore: {result.stdout!r}")

    def geometry(self, session: str) -> list[str]:
        result = self.tmux(
            "list-panes",
            "-s",
            "-t",
            session,
            "-F",
            "#{window_index}.#{pane_index}:#{pane_left},#{pane_top},#{pane_width},#{pane_height}",
        )
        return sorted(result.stdout.splitlines())

    def test_full_save_kill_restore_proof(self) -> None:
        self.create_workspace()
        before_geometry = self.geometry("alpha")
        before_active_window = self.tmux("display", "-p", "-t", "alpha", "#{window_index}").stdout.strip()
        before_active_pane = self.tmux("display", "-p", "-t", "alpha:0", "#{pane_index}").stdout.strip()

        # Prove temporary integration settings do not overwrite user options.
        original_options = {
            "@resurrect-dir": str(self.root / "user-owned-resurrect-dir"),
            "@resurrect-capture-pane-contents": "off",
            "@resurrect-pane-contents-area": "visible",
        }
        for option, value in original_options.items():
            self.tmux("set-option", "-gq", option, value)

        saved, _save_process = self.cli("save")
        self.assertTrue(saved["ok"])
        self.assertTrue(saved["saved"])
        self.assertEqual(saved["sessions"], 1)
        self.assertEqual(saved["windows"], 2)
        self.assertEqual(saved["panes"], 4)
        self.assertEqual(saved["managed_app_ids"], ["foot", "terminal"])
        rapid_saved, _ = self.cli("save")
        self.assertEqual(rapid_saved["generation"], saved["generation"] + 1)
        self.assertTrue(Path(rapid_saved["snapshot"]).is_file(), "rapid save left a dangling snapshot")
        self.assertEqual(rapid_saved["managed_sway_pids"], [])
        for generation in (saved["generation"], rapid_saved["generation"]):
            generation_dir = self.state / "generations" / str(generation)
            self.assertTrue((generation_dir / "session.json").is_file())
            self.assertTrue((generation_dir / "tmux_resurrect.txt").is_file())
            self.assertTrue((generation_dir / "pane_contents.tar.gz").is_file())
        for option, expected in original_options.items():
            actual = self.tmux("show-options", "-gqv", option).stdout.rstrip("\n")
            self.assertEqual(actual, expected, f"tmux option changed: {option}")

        metadata_file = self.state / "session.json"
        snapshot_file = Path(saved["snapshot"])
        archive_file = self.state / "resurrect" / "pane_contents.tar.gz"
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(metadata_file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(snapshot_file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(archive_file.stat().st_mode), 0o600)
        snapshot_text = snapshot_file.read_text(encoding="utf-8")
        self.assertEqual(snapshot_text.count("tail -f /dev/null"), 4)
        with tarfile.open(archive_file, "r:gz") as archive:
            captured = "\n".join(
                archive.extractfile(member).read().decode("utf-8", "replace")
                for member in archive.getmembers()
                if member.isfile()
            )
        self.assertIn("SCROLLBACK-BEGIN-7f643d", captured)
        self.assertIn("HISTORY-LINE-180", captured)
        self.assertIn("RIGHT-PANE-MARKER-a82c19", captured)

        # A later automatic hook may save after Sway has already recorded its
        # generation.  Prove that restore can address the earlier immutable
        # generation rather than silently picking this newer workspace.
        self.tmux("new-session", "-d", "-s", "later_generation_only")
        future_saved, _ = self.cli("save")
        self.assertEqual(future_saved["generation"], rapid_saved["generation"] + 1)
        self.assertIn(
            "later_generation_only",
            Path(future_saved["snapshot"]).read_text(encoding="utf-8"),
        )

        # Destroy the complete server, then start an unrelated workspace to
        # prove restore composes with rather than deleting existing sessions.
        self.tmux("kill-server")
        # kill-server acknowledges before the socket-owning process has always
        # finished exiting; wait so the replacement server cannot race it.
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if self.tmux("list-sessions", check=False).returncode != 0:
                time.sleep(0.1)
                break
            time.sleep(0.02)
        self.tmux(
            "-f",
            "/dev/null",
            "new-session",
            "-d",
            "-s",
            "unrelated",
        )
        self.tmux(
            "send-keys",
            "-t",
            "unrelated:0.0",
            "printf 'UNRELATED-SURVIVES\\n'; sleep 30",
            "Enter",
        )
        time.sleep(0.1)
        restored, _restore_process = self.cli(
            "restore",
            "--launch-clients",
            "never",
            "--expected-generation",
            str(rapid_saved["generation"]),
        )
        self.assertTrue(restored["ok"])
        self.assertTrue(restored["restored"])
        self.assertTrue(restored["plugin_ran"])
        self.assertTrue(restored["verification"]["passed"])
        self.assertEqual(restored["generation"], rapid_saved["generation"])
        self.assertEqual(restored["expected_generation"], rapid_saved["generation"])
        self.assertEqual(restored["launched_clients"], 0)
        self.wait_for_tail_processes(4)

        sessions = set(self.tmux("list-sessions", "-F", "#{session_name}").stdout.splitlines())
        self.assertEqual(sessions, {"alpha", "unrelated"})
        unrelated_view = self.tmux("capture-pane", "-p", "-t", "unrelated:0.0").stdout
        self.assertIn("UNRELATED-SURVIVES", unrelated_view)
        self.assertEqual(self.geometry("alpha"), before_geometry)
        self.assertEqual(
            self.tmux("display", "-p", "-t", "alpha", "#{window_index}").stdout.strip(),
            before_active_window,
        )
        self.assertEqual(
            self.tmux("display", "-p", "-t", "alpha:0", "#{pane_index}").stdout.strip(),
            before_active_pane,
        )

        restored_scrollback = self.tmux("capture-pane", "-p", "-S", "-", "-t", "alpha:0.0").stdout
        self.assertIn("SCROLLBACK-BEGIN-7f643d", restored_scrollback)
        self.assertIn("HISTORY-LINE-180", restored_scrollback)
        self.assertIn("tail -f /dev/null", restored_scrollback)
        for pane in ("alpha:0.0", "alpha:0.1", "alpha:1.0", "alpha:1.1"):
            pane_pid = self.tmux("display", "-p", "-t", pane, "#{pane_pid}").stdout.strip()
            children = subprocess.run(
                ["pgrep", "-a", "-P", pane_pid],
                text=True,
                capture_output=True,
                check=False,
            ).stdout
            self.assertIn("tail -f /dev/null", children, f"program args lost for {pane}: {children}")

        pane_count = len(self.tmux("list-panes", "-a").stdout.splitlines())
        second_restore, _ = self.cli(
            "restore",
            "--launch-clients",
            "never",
            "--expected-generation",
            str(rapid_saved["generation"]),
        )
        self.assertFalse(second_restore["plugin_ran"], "idempotent restore reran the plugin")
        self.assertEqual(len(self.tmux("list-panes", "-a").stdout.splitlines()), pane_count)

    def test_no_server_and_no_snapshot_are_successful_noops(self) -> None:
        saved, _ = self.cli("save")
        self.assertFalse(saved["saved"])
        self.assertEqual(saved["reason"], "no_tmux_server")
        restored, _ = self.cli("restore", "--launch-clients", "never")
        self.assertFalse(restored["restored"])
        self.assertEqual(restored["reason"], "no_snapshot")
        self.assertNotEqual(self.tmux("list-sessions", check=False).returncode, 0)

    def test_launch_wrapper_builds_named_foot_tmux_command(self) -> None:
        result = subprocess.run(
            [
                sys.executable,
                str(CLI),
                "--socket-name",
                self.socket_name,
                "launch",
                "--dry-run",
                "--session",
                "proof_terminal",
                "--cwd",
                str(self.cwd_a),
                "--",
                "printf",
                "hello world",
            ],
            cwd=REPO,
            env=self.env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        command = payload["command"]
        self.assertEqual(command[0], "foot")
        self.assertIn("terminal", command)
        self.assertIn("tmux:proof_terminal", command)
        self.assertIn("new-session", command)
        self.assertIn("-A", command)
        self.assertIn("proof_terminal", command)
        self.assertIn(str(self.cwd_a.resolve()), command)
        self.assertEqual(command[-1], "printf 'hello world'")


if __name__ == "__main__":
    unittest.main(verbosity=2)
