from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

import sway_session


def saved_tree(app_id: str = "foot", *, two_windows: bool = False) -> dict:
    leaves = [
        {
            "id": 31,
            "type": "con",
            "pid": 301,
            "app_id": app_id,
            "name": "primary",
            "shell": "xdg_shell",
            "percent": 0.6,
            "rect": {"x": 10, "y": 20, "width": 700, "height": 800},
            "deco_rect": {"x": 0, "y": 0, "width": 700, "height": 24},
            "window_rect": {"x": 0, "y": 24, "width": 700, "height": 776},
            "geometry": {"x": 0, "y": 0, "width": 700, "height": 800},
            "fullscreen_mode": 1,
            "sticky": False,
            "scratchpad_state": "none",
            "focused": True,
            "marks": ["proof-mark"],
            "border": "pixel",
            "current_border_width": 3,
            "nodes": [],
            "floating_nodes": [],
        }
    ]
    if two_windows:
        leaves.append(
            {
                **leaves[0],
                "id": 32,
                "pid": 302,
                "name": "secondary",
                "focused": False,
                "fullscreen_mode": 0,
                "marks": [],
                "percent": 0.4,
            }
        )
    return {
        "id": 1,
        "type": "root",
        "focus": [10],
        "nodes": [
            {
                "id": 10,
                "type": "output",
                "name": "eDP-1",
                "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                "focus": [20],
                "nodes": [
                    {
                        "id": 20,
                        "type": "workspace",
                        "num": 2,
                        "name": "2:web",
                        "layout": "splith",
                        "orientation": "horizontal",
                        "focused": False,
                        "visible": True,
                        "focus": [40, 31],
                        "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                        "nodes": [
                            {
                                "id": 40,
                                "type": "con",
                                "layout": "splitv",
                                "orientation": "vertical",
                                "percent": 1.0,
                                "focus": [leaf["id"] for leaf in leaves],
                                "nodes": leaves,
                                "floating_nodes": [],
                            }
                        ],
                        "floating_nodes": [
                            {
                                "id": 51,
                                "type": "floating_con",
                                "pid": 501,
                                "app_id": "org.example.Float",
                                "name": "floating proof",
                                "floating": "user_on",
                                "rect": {"x": 400, "y": 300, "width": 500, "height": 300},
                                "fullscreen_mode": 0,
                                "sticky": True,
                                "scratchpad_state": "fresh",
                                "focused": False,
                                "marks": ["float"],
                                "nodes": [],
                                "floating_nodes": [],
                            }
                        ],
                    }
                ],
                "floating_nodes": [],
            }
        ],
        "floating_nodes": [],
    }


def process_for(pid: int) -> dict:
    executable = "chromium" if pid in (301, 302) else "proof-app"
    return {
        "pid": pid,
        "cmdline": [executable, f"--proof-pid={pid}"],
        "cwd": "/",
        "exe": f"/usr/bin/{executable}",
        "start_ticks": pid * 10,
    }


class FakeEvents:
    def __init__(self, nodes=()):
        self.nodes = list(nodes)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def wait_for(self, entry, claimed, timeout):
        for index, node in enumerate(self.nodes):
            if node.get("id") not in claimed and sway_session.identity_matches(entry, node):
                return self.nodes.pop(index)
        return None


class FakeSway:
    def __init__(self, tree, *, append_layout=True, event_nodes=()):
        self.tree = tree
        self.append_layout = append_layout
        self.events = FakeEvents(event_nodes)
        self.commands: list[str] = []
        self.outputs = [
            {
                "name": "eDP-1",
                "active": True,
                "focused": True,
                "scale": 1.5,
                "transform": "normal",
                "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080},
            }
        ]

    def get_json(self, kind):
        if kind == "get_tree":
            return self.tree
        if kind == "get_outputs":
            return self.outputs
        if kind == "get_workspaces":
            return [{"num": 2, "name": "2:web", "output": "eDP-1"}]
        raise AssertionError(kind)

    def command(self, command):
        self.commands.append(command)
        if command.startswith("append_layout") and not self.append_layout:
            raise sway_session.SessionError(
                "Sway command failed (Unknown/invalid command 'append_layout')"
            )
        return [{"success": True}]

    def event_stream(self):
        return self.events


class PrivateStateCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="sway-session-test-")
        self.state = Path(self.temporary.name) / "state"
        self.patches = [
            mock.patch.object(sway_session, "STATE_DIR", self.state),
            mock.patch.object(sway_session, "SESSION_FILE", self.state / "sway-session.json"),
            mock.patch.object(
                sway_session,
                "LAST_SESSION_FILE",
                self.state / "sway-session.last-success.json",
            ),
            mock.patch.object(
                sway_session, "STATUS_FILE", self.state / "sway-session-status.json"
            ),
            mock.patch.object(
                sway_session,
                "RESTORE_JOURNAL_FILE",
                self.state / "sway-session-restore-journal.json",
            ),
            mock.patch.object(
                sway_session, "REPORT_FILE", self.state / "sway-session-report.json"
            ),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()
        self.temporary.cleanup()


class CaptureTests(PrivateStateCase):
    def test_full_tree_metadata_and_private_atomic_snapshot(self):
        tree = saved_tree()
        client = FakeSway(tree)
        with mock.patch.object(sway_session, "discover_adapters", return_value=[]):
            code, report = sway_session.save_session(
                "unit-proof", client=client, proc_reader=process_for
            )
        self.assertEqual(code, 0, report)
        payload = json.loads(sway_session.SESSION_FILE.read_text())
        self.assertEqual(payload["schema"], sway_session.SCHEMA_NAME)
        self.assertEqual(payload["version"], 2)
        self.assertEqual(payload["sway"]["tree"], tree)
        self.assertEqual(payload["sway"]["outputs"][0]["scale"], 1.5)
        self.assertEqual(payload["sway"]["focused"]["node_id"], 31)
        primary = next(item for item in payload["windows"] if item["node_id"] == 31)
        floating = next(item for item in payload["windows"] if item["node_id"] == 51)
        self.assertEqual(primary["fullscreen_mode"], 1)
        self.assertEqual(primary["marks"], ["proof-mark"])
        self.assertEqual(primary["process"]["cmdline"][0], "chromium")
        self.assertEqual(primary["tree_path"][-1]["layout"], "splitv")
        self.assertTrue(floating["floating"])
        self.assertTrue(floating["sticky"])
        self.assertEqual(floating["rect"]["width"], 500)
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(sway_session.SESSION_FILE.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(sway_session.REPORT_FILE.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(sway_session.STATUS_FILE.stat().st_mode), 0o600)

    def test_failed_adapter_save_does_not_replace_previous_snapshot(self):
        self.state.mkdir(mode=0o700)
        previous = {"proof": "previous snapshot must survive"}
        sway_session.atomic_json(sway_session.SESSION_FILE, previous)
        adapter = {
            "name": "proof",
            "path": str(Path(__file__)),
            "phase": "normal",
            "required": True,
        }

        def failed_runner(*_args, **_kwargs):
            return subprocess.CompletedProcess([], 7, stdout="{}", stderr="proof failure")

        with mock.patch.object(sway_session, "discover_adapters", return_value=[adapter]):
            code, report = sway_session.save_session(
                client=FakeSway(saved_tree()),
                proc_reader=process_for,
                adapter_runner=failed_runner,
            )
        self.assertEqual(code, 1)
        self.assertTrue(report["snapshot_preserved"])
        self.assertEqual(json.loads(sway_session.SESSION_FILE.read_text()), previous)


class RestoreTests(PrivateStateCase):
    def _write_snapshot(self, app_id="foot", *, two_windows=False, adapters=()):
        tree = saved_tree(app_id, two_windows=two_windows)
        windows, workspaces = sway_session.collect_session_tree(tree, process_for)
        snapshot_id = "12345678-proof"
        snapshot = {
            "schema": sway_session.SCHEMA_NAME,
            "version": sway_session.SCHEMA_VERSION,
            "snapshot_id": snapshot_id,
            "saved_at": sway_session.utc_now(),
            "reason": "test",
            "sway": {
                "tree": tree,
                "outputs": FakeSway({}).outputs,
                "workspaces": [],
                "focused": sway_session.focused_context(tree),
            },
            "workspaces": workspaces,
            "layouts": sway_session.workspace_layouts(tree, snapshot_id),
            "windows": [item for item in windows if item["app_id"] != "org.example.Float"],
            "adapters": list(adapters),
            "summary": {},
        }
        sway_session.atomic_json(sway_session.SESSION_FILE, snapshot)
        return snapshot

    def test_sway_without_append_layout_uses_verified_ipc_fallback(self):
        snapshot = self._write_snapshot()
        live = saved_tree()
        live["nodes"][0]["nodes"][0]["nodes"][0]["nodes"][0]["id"] = 931
        live["nodes"][0]["nodes"][0]["nodes"][0]["nodes"][0]["pid"] = 999
        live["nodes"][0]["nodes"][0]["floating_nodes"] = []
        client = FakeSway(live, append_layout=False)
        code, report = sway_session.restore_session(client=client, window_timeout=0.001)
        self.assertEqual(code, 0, report)
        self.assertEqual(report["layout_backend"], "sway-ipc-fallback")
        self.assertTrue(any("does not support append_layout" in item for item in report["warnings"]))
        self.assertTrue(any(command.startswith("append_layout") for command in client.commands))
        self.assertTrue(
            any("move container to workspace number 2" in command for command in client.commands)
        )
        self.assertFalse(sway_session.SESSION_FILE.exists())
        self.assertTrue(sway_session.LAST_SESSION_FILE.exists())
        archived = json.loads(sway_session.LAST_SESSION_FILE.read_text())
        self.assertEqual(archived["snapshot_id"], snapshot["snapshot_id"])

    def test_failed_restore_retains_active_snapshot_and_report(self):
        snapshot = self._write_snapshot()
        empty_tree = {"id": 1, "type": "root", "nodes": [], "floating_nodes": []}
        client = FakeSway(empty_tree, append_layout=False)
        code, report = sway_session.restore_session(client=client, window_timeout=0.001)
        self.assertEqual(code, 1)
        self.assertTrue(report["snapshot_preserved"])
        self.assertTrue(sway_session.SESSION_FILE.exists())
        self.assertEqual(
            json.loads(sway_session.SESSION_FILE.read_text())["snapshot_id"],
            snapshot["snapshot_id"],
        )
        disk_report = json.loads(sway_session.REPORT_FILE.read_text())
        self.assertFalse(disk_report["success"])
        self.assertIn("could not be fully reconstructed", disk_report["errors"][0])

    def test_singleton_command_is_launched_once_for_two_saved_windows(self):
        self._write_snapshot("chromium", two_windows=True)
        empty_tree = {"id": 1, "type": "root", "nodes": [], "floating_nodes": []}
        mapped = {
            "id": 801,
            "type": "con",
            "pid": 8001,
            "app_id": "chromium",
            "nodes": [],
            "floating_nodes": [],
        }
        client = FakeSway(empty_tree, append_layout=False, event_nodes=[mapped])
        code, report = sway_session.restore_session(client=client, window_timeout=0.001)
        self.assertEqual(code, 0, report)
        launches = [command for command in client.commands if command.startswith("exec ")]
        self.assertEqual(len(launches), 1, launches)
        self.assertEqual(
            [item["status"] for item in report["windows"]],
            ["launched-and-matched", "deduplicated-singleton"],
        )

    def test_saved_false_adapters_are_noops(self):
        noop = {
            "name": "terminal",
            "path": "/definitely/missing/terminal_session.py",
            "phase": "normal",
            "result": {
                "saved": False,
                "managed_window_count": 0,
                "managed_app_ids": ["foot", "terminal"],
            },
        }
        self._write_snapshot(adapters=[noop])
        live = saved_tree()
        live["nodes"][0]["nodes"][0]["nodes"][0]["nodes"][0]["id"] = 932
        live["nodes"][0]["nodes"][0]["floating_nodes"] = []
        code, report = sway_session.restore_session(
            client=FakeSway(live, append_layout=False), window_timeout=0.001
        )
        self.assertEqual(code, 0, report)
        self.assertEqual(report["adapters"], [])

    def test_browser_ownership_is_limited_to_captured_window_count(self):
        windows = [
            {"node_id": 1, "pid": 700, "identity": "chrome-" + "a" * 32 + "-Default"},
            {"node_id": 2, "pid": 700, "identity": "chromium-browser"},
            {"node_id": 3, "pid": 700, "identity": "chromium-browser"},
        ]
        adapter = {
            "name": "browser",
            "result": {
                "saved": True,
                "windows": 2,
                "managed_browser_pids": [700],
                "managed_app_ids": ["chromium-browser"],
            },
        }
        sway_session.assign_adapter_ownership(windows, [adapter])
        self.assertIsNone(windows[0].get("managed_by"))
        self.assertEqual(windows[1].get("managed_by"), "browser")
        self.assertEqual(windows[2].get("managed_by"), "browser")

        for entry in windows:
            entry.pop("managed_by", None)
        adapter["result"]["managed_browser_window_counts"] = [
            {"pid": 700, "windows": 3}
        ]
        sway_session.assign_adapter_ownership(windows, [adapter])
        self.assertTrue(all(entry.get("managed_by") == "browser" for entry in windows))

    def test_unmanaged_chromium_app_uses_session_launcher(self):
        app_id = "b" * 32
        command = sway_session.launch_command(
            {
                "identity": f"chrome-{app_id}-Default",
                "process": {"cmdline": ["/usr/lib/chromium/chromium"], "cwd": "/"},
            }
        )
        self.assertIsNotNone(command)
        self.assertIn("chromium-with-session", command)
        self.assertIn(f"--app-id={app_id}", command)
        self.assertIn("--profile-directory=Default", command)

    def test_failed_restore_retry_does_not_run_completed_adapter_twice(self):
        adapter = {
            "name": "browser",
            "path": str(sway_session.APP_DIR / "chromium_session/bin/chromium-session"),
            "phase": "normal",
            "result": {"saved": True, "snapshot_id": "browser-proof"},
            "binding": {"snapshot_id": "browser-proof"},
        }
        snapshot = self._write_snapshot(adapters=[adapter])
        snapshot["windows"][0]["managed_by"] = "browser"
        sway_session.atomic_json(sway_session.SESSION_FILE, snapshot)
        empty_tree = {"id": 1, "type": "root", "nodes": [], "floating_nodes": []}
        client = FakeSway(empty_tree, append_layout=False)
        calls = []

        def adapter_runner(command, **_kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, '{"restored":true}', "")

        first_code, _ = sway_session.restore_session(
            client=client, adapter_runner=adapter_runner, window_timeout=0.001
        )
        second_code, second_report = sway_session.restore_session(
            client=client, adapter_runner=adapter_runner, window_timeout=0.001
        )
        self.assertEqual(first_code, 1)
        self.assertEqual(second_code, 1)
        self.assertEqual(len(calls), 1, calls)
        self.assertEqual(second_report["retry_journal"]["resumed_adapters"], ["browser"])
        self.assertTrue(sway_session.RESTORE_JOURNAL_FILE.exists())

    def test_floating_coordinates_are_global_and_tiled_percent_is_deferred(self):
        client = FakeSway(saved_tree())
        floating = next(
            item
            for item in sway_session.collect_session_tree(saved_tree(), process_for)[0]
            if item["app_id"] == "org.example.Float"
        )
        node = {"id": 700, "floating": "user_on"}
        errors = sway_session.apply_window_metadata(client, floating, node)
        self.assertEqual(errors, [])
        self.assertIn(
            "[con_id=700] move absolute position 400 px 300 px", client.commands
        )

        tiled = next(
            item
            for item in sway_session.collect_session_tree(saved_tree(), process_for)[0]
            if item["app_id"] == "foot"
        )
        client.commands.clear()
        sway_session.apply_window_metadata(
            client, tiled, {"id": 701}, apply_percent=False
        )
        self.assertFalse(any(" ppt" in command for command in client.commands))
        sway_session.apply_window_percentage(client, tiled, {"id": 701})
        self.assertTrue(any(" ppt" in command for command in client.commands))


if __name__ == "__main__":
    unittest.main()
