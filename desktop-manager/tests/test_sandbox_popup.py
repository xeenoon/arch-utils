from types import SimpleNamespace
from unittest import mock

import sandbox_popup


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
