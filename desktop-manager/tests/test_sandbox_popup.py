from types import SimpleNamespace
from unittest import mock

import sandbox_popup


def test_instance_state_uses_lifecycle_status_not_connectable_ports():
    result = SimpleNamespace(returncode=0, stdout="paused\n", stderr="")
    with mock.patch.object(sandbox_popup, "sandbox_cli", return_value=result) as cli:
        assert sandbox_popup.instance_state("paused") == "paused"
    cli.assert_called_once_with("state", "paused")


def test_sandbox_states_uses_one_batch_lifecycle_command():
    result = SimpleNamespace(
        returncode=0,
        stdout="active\trunning\npaused\tpaused\ncrashed\texited\n",
        stderr="",
    )
    with mock.patch.object(sandbox_popup, "sandbox_cli", return_value=result) as cli:
        assert sandbox_popup.sandbox_states() == {
            "active": "running",
            "paused": "paused",
            "crashed": "stopped",
        }
    cli.assert_called_once_with("states")


def test_sandbox_states_keeps_recovery_rows_when_podman_query_fails():
    result = SimpleNamespace(returncode=125, stdout="", stderr="Podman is unavailable")
    with mock.patch.object(sandbox_popup, "sandbox_cli", return_value=result):
        assert sandbox_popup.sandbox_states() == {}


def test_failed_kill_is_retained_for_popup_error_display():
    popup = SimpleNamespace(
        _busy_instances={"stuck": "Killing..."},
        _action_errors={},
        refresh_instances=mock.Mock(),
    )
    result = SimpleNamespace(returncode=125, stdout="", stderr="Podman is unavailable")

    sandbox_popup.SandboxPopup._on_action_result(popup, "stuck", result, "kill")

    assert popup._action_errors == {"stuck": "Podman is unavailable"}
    popup.refresh_instances.assert_called_once_with()


def test_load_instances_reads_current_json_metadata(tmp_path):
    instance_dir = tmp_path / "instances" / "crashed" / "meta"
    instance_dir.mkdir(parents=True)
    (instance_dir / "instance.json").write_text(
        '{"WEB_PORT": 6080, "VNC_PORT": 5900, "SSH_PORT": 2223}\n',
        encoding="utf-8",
    )

    with mock.patch.object(sandbox_popup, "SANDBOX_DIR", str(tmp_path)):
        with mock.patch.object(sandbox_popup, "sandbox_states", return_value={"crashed": "stopped"}):
            with mock.patch.object(sandbox_popup, "port_open", return_value=False):
                instances = sandbox_popup.load_instances()

    assert instances == [
        sandbox_popup.Instance(
            "crashed", 6080, 5900, 2223, "stopped", False, False,
        ),
    ]


def test_load_instances_falls_back_to_legacy_env_metadata(tmp_path):
    instance_dir = tmp_path / "instances" / "legacy" / "meta"
    instance_dir.mkdir(parents=True)
    (instance_dir / "instance.env").write_text(
        "WEB_PORT=6081\nVNC_PORT=5901\nSSH_PORT=2224\n",
        encoding="utf-8",
    )

    with mock.patch.object(sandbox_popup, "SANDBOX_DIR", str(tmp_path)):
        with mock.patch.object(sandbox_popup, "sandbox_states", return_value={"legacy": "paused"}):
            with mock.patch.object(sandbox_popup, "port_open", return_value=True):
                instances = sandbox_popup.load_instances()

    assert instances == [
        sandbox_popup.Instance(
            "legacy", 6081, 5901, 2224, "paused", False, True,
        ),
    ]


def test_load_instances_keeps_partial_instance_directory_restartable(tmp_path):
    (tmp_path / "instances" / "partial").mkdir(parents=True)

    with mock.patch.object(sandbox_popup, "SANDBOX_DIR", str(tmp_path)):
        with mock.patch.object(sandbox_popup, "sandbox_states", return_value={"partial": "stopped"}):
            with mock.patch.object(sandbox_popup, "port_open", return_value=False):
                instances = sandbox_popup.load_instances()

    assert instances == [
        sandbox_popup.Instance(
            "partial", None, None, None, "stopped", False, False,
        ),
    ]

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


def test_attach_uses_sandbox_lifecycle_command():
    instance = sandbox_popup.Instance(
        "active", 6080, 5900, 2223, "running", False, True,
    )
    result = SimpleNamespace(returncode=0, stdout="", stderr="")
    callback = mock.Mock()
    popup = SimpleNamespace(_last_instances=[instance], _on_action_result=callback)

    with mock.patch.object(sandbox_popup, "sandbox_cli", return_value=result) as cli:
        with mock.patch.object(sandbox_popup.GLib, "idle_add") as idle_add:
            sandbox_popup.SandboxPopup._attach_worker(popup, instance)

    cli.assert_called_once_with("attach", "active")
    idle_add.assert_called_once_with(callback, "active", result, "attach")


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


def test_restart_uses_noninteractive_sandbox_recovery_command():
    instance = sandbox_popup.Instance(
        "crashed", 6080, 5900, 2223, "stopped", False, False,
    )
    result = SimpleNamespace(returncode=0, stdout="", stderr="")
    callback = mock.Mock()
    popup = SimpleNamespace(_on_action_result=callback)

    with mock.patch.object(sandbox_popup, "sandbox_cli", return_value=result) as cli:
        with mock.patch.object(sandbox_popup.GLib, "idle_add") as idle_add:
            sandbox_popup.SandboxPopup._restart_worker(popup, instance)

    cli.assert_called_once_with("--no-ssh", "crashed")
    idle_add.assert_called_once_with(callback, "crashed", result, "restart")


def test_restart_clears_stale_boot_cache_and_retries():
    instance = sandbox_popup.Instance(
        "crashed", 6080, 5900, 2223, "stopped", False, False,
    )
    failed = SimpleNamespace(
        returncode=125,
        stdout="",
        stderr=f"Error: {sandbox_popup.PODMAN_BOOT_ERROR}",
    )
    recovered = SimpleNamespace(returncode=0, stdout="instance=crashed\n", stderr="")
    callback = mock.Mock()
    popup = SimpleNamespace(_on_action_result=callback)

    with mock.patch.object(
        sandbox_popup, "sandbox_cli", side_effect=[failed, recovered],
    ) as cli:
        with mock.patch.object(
            sandbox_popup, "prepare_restart_after_reboot", return_value=True,
        ) as prepare:
            with mock.patch.object(sandbox_popup.GLib, "idle_add") as idle_add:
                sandbox_popup.SandboxPopup._restart_worker(popup, instance)

    assert cli.call_args_list == [
        mock.call("--no-ssh", "crashed"),
        mock.call("--no-ssh", "crashed"),
    ]
    prepare.assert_called_once_with()
    idle_add.assert_called_once_with(callback, "crashed", recovered, "restart")


def test_restart_cache_cleanup_only_removes_boot_scoped_paths(tmp_path):
    sandbox_dir = tmp_path / "sandbox"
    podman_dir = sandbox_dir / ".local" / "podman"
    runroot = podman_dir / "runroot"
    runtime_tmp = podman_dir / "xdg-runtime" / "libpod" / "tmp"
    persistent_root = podman_dir / "root"
    instance_home = sandbox_dir / "instances" / "crashed" / "home"
    boot_id = tmp_path / "boot_id"

    runroot.mkdir(parents=True)
    runtime_tmp.mkdir(parents=True)
    persistent_root.mkdir(parents=True)
    instance_home.mkdir(parents=True)
    (runtime_tmp / "alive").write_text("previous-boot\n", encoding="ascii")
    (persistent_root / "keep").write_text("image data", encoding="ascii")
    (instance_home / "keep").write_text("user data", encoding="ascii")
    boot_id.write_text("current-boot\n", encoding="ascii")

    with mock.patch.object(sandbox_popup, "SANDBOX_DIR", str(sandbox_dir)):
        with mock.patch.object(sandbox_popup, "BOOT_ID_PATH", str(boot_id)):
            assert sandbox_popup.prepare_restart_after_reboot()

    assert not runroot.exists()
    assert not runtime_tmp.exists()
    assert (persistent_root / "keep").read_text(encoding="ascii") == "image data"
    assert (instance_home / "keep").read_text(encoding="ascii") == "user data"
