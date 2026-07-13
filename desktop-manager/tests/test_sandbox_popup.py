from types import SimpleNamespace
from unittest import mock

import popupd
import sandbox_popup


def test_fullscreen_sandbox_is_found_in_nested_tree():
    tree = {
        "nodes": [{
            "nodes": [],
            "floating_nodes": [{
                "app_id": "wlroots",
                "fullscreen_mode": 1,
            }],
        }],
        "floating_nodes": [],
    }
    result = SimpleNamespace(returncode=0, stdout=__import__("json").dumps(tree))

    with mock.patch.object(popupd.subprocess, "run", return_value=result):
        assert popupd.sandbox_fullscreen_present()


def test_nonfullscreen_wlroots_window_does_not_force_overlay():
    tree = {
        "app_id": None,
        "fullscreen_mode": 0,
        "nodes": [{"app_id": "wlroots", "fullscreen_mode": 0}],
    }
    result = SimpleNamespace(returncode=0, stdout=__import__("json").dumps(tree))

    with mock.patch.object(popupd.subprocess, "run", return_value=result):
        assert not popupd.sandbox_fullscreen_present()


def test_fullscreen_popup_starts_below_waybar():
    win = object()
    with mock.patch.object(
            popupd, "sandbox_fullscreen_rect", return_value={"y": 100}):
        with mock.patch.object(popupd.GtkLayerShell, "set_layer") as set_layer:
            assert popupd.set_popup_layer(win) == 130

    set_layer.assert_called_once_with(
        win,
        popupd.GtkLayerShell.Layer.OVERLAY,
    )


def test_instance_state_uses_lifecycle_status_not_connectable_ports():
    result = SimpleNamespace(returncode=0, stdout="paused\n", stderr="")
    with mock.patch.object(sandbox_popup, "sandbox_cli", return_value=result) as cli:
        assert sandbox_popup.instance_state("paused") == "paused"
    cli.assert_called_once_with("state", "paused")


def test_pause_uses_sandbox_lifecycle_command():
    instance = sandbox_popup.Instance(
        "active", 6080, 5900, 2223, "running", False, True,
    )
    result = SimpleNamespace(returncode=0, stdout="", stderr="")
    callback = mock.Mock()
    popup = SimpleNamespace(_on_action_result=callback)

    with mock.patch.object(sandbox_popup, "sandbox_cli", return_value=result) as cli:
        with mock.patch.object(sandbox_popup.GLib, "idle_add") as idle_add:
            sandbox_popup.SandboxPopup._pause_worker(popup, instance)

    cli.assert_called_once_with("pause", "active")
    idle_add.assert_called_once_with(
        callback,
        "active",
        result,
        "pause",
    )


def test_resume_uses_sandbox_lifecycle_command():
    instance = sandbox_popup.Instance(
        "paused", 6080, 5900, 2223, "paused", False, False,
    )
    result = SimpleNamespace(returncode=0, stdout="", stderr="")
    callback = mock.Mock()
    popup = SimpleNamespace(_on_action_result=callback)

    with mock.patch.object(sandbox_popup, "sandbox_cli", return_value=result) as cli:
        with mock.patch.object(sandbox_popup.GLib, "idle_add") as idle_add:
            sandbox_popup.SandboxPopup._resume_worker(popup, instance)

    cli.assert_called_once_with("resume", "paused")
    idle_add.assert_called_once_with(callback, "paused", result, "resume")
