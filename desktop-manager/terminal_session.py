#!/usr/bin/env python3
"""Persist terminal workspaces with tmux-resurrect.

The module deliberately treats tmux as the durable terminal process and Foot as
an interchangeable view onto it.  ``save`` snapshots every session on the
selected tmux server.  ``restore`` reconstructs a missing server and, in a
graphical session, opens replacement Foot clients for views which were attached
when the snapshot was made.

The normal CLI is intentionally small so sway_session.py can use it directly::

    terminal_session.py save
    terminal_session.py restore       # no subcommand is also restore

All state containing commands or scrollback is private (0700 directories and
0600 files).  Existing tmux sessions are never killed, and the global options
temporarily needed by tmux-resurrect are put back after every operation.
"""

from __future__ import annotations

import argparse
import collections
import dataclasses
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any, Iterable, Mapping, Sequence

import cpu_reserve


APP_IDS = ("foot", "terminal")
APP_NAME = "wifi-popup"
PLUGIN_REVISION = "cff343cf9e81983d3da0c8562b01616f12e8d548"
REPO_DIR = Path(__file__).resolve().parent
VENDORED_PLUGIN = REPO_DIR / "vendor" / "tmux-resurrect"
SESSION_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class TerminalSessionError(RuntimeError):
    """An actionable terminal snapshot failure."""


@dataclasses.dataclass(frozen=True)
class TmuxTarget:
    """How to address a tmux server without relying on the caller's client."""

    socket_name: str | None = None
    socket_path: str | None = None
    config_file: str | None = None

    def command(self, *args: str, starting_server: bool = False) -> list[str]:
        command = ["tmux"]
        if self.socket_path:
            command.extend(("-S", self.socket_path))
        elif self.socket_name:
            command.extend(("-L", self.socket_name))
        if starting_server and self.config_file:
            command.extend(("-f", self.config_file))
        command.extend(args)
        return command


@dataclasses.dataclass(frozen=True)
class OptionValue:
    exists: bool
    value: str = ""


class StateLock:
    def __init__(self, state_dir: Path):
        self.state_dir = state_dir
        self.handle: Any = None

    def __enter__(self) -> "StateLock":
        _private_dir(self.state_dir)
        self.handle = (self.state_dir / ".lock").open("a+", encoding="utf-8")
        os.chmod(self.handle.name, 0o600)
        fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, *_exc: object) -> None:
        if self.handle is not None:
            fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
            self.handle.close()


def default_state_dir() -> Path:
    root = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    return root / APP_NAME / "terminal"


def resolve_plugin(explicit: str | os.PathLike[str] | None = None) -> Path:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    if os.environ.get("WIFI_POPUP_TMUX_RESURRECT"):
        candidates.append(Path(os.environ["WIFI_POPUP_TMUX_RESURRECT"]).expanduser())
    candidates.extend(
        (
            VENDORED_PLUGIN,
            Path.home() / ".tmux" / "plugins" / "tmux-resurrect",
            Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
            / "tmux"
            / "plugins"
            / "tmux-resurrect",
        )
    )
    for candidate in candidates:
        if (candidate / "scripts" / "save.sh").is_file() and (
            candidate / "scripts" / "restore.sh"
        ).is_file():
            return candidate.resolve()
    looked = ", ".join(str(path) for path in candidates)
    raise TerminalSessionError(
        "tmux-resurrect is unavailable; expected the vendored plugin or one of: "
        + looked
    )


def _private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _fsync_file(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> None:
    _private_dir(path.parent)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
        os.chmod(path, 0o600)
        _fsync_directory(path.parent)
    except BaseException:
        try:
            os.unlink(temporary_name)
        except OSError:
            pass
        raise


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        with path.open(encoding="utf-8") as handle:
            value = json.load(handle)
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as exc:
        raise TerminalSessionError(f"cannot read terminal metadata {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise TerminalSessionError(f"terminal metadata is not an object: {path}")
    return value


def _run(
    command: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    check: bool = False,
    timeout: float = 30,
) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            command,
            text=True,
            capture_output=True,
            env=dict(env) if env is not None else None,
            check=False,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise TerminalSessionError(f"required executable is missing: {command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise TerminalSessionError(f"command timed out: {shlex.join(command)}") from exc
    if check and result.returncode != 0:
        message = result.stderr.strip() or result.stdout.strip() or "unknown error"
        raise TerminalSessionError(f"{shlex.join(command)} failed: {message}")
    return result


def _tmux(target: TmuxTarget, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return _run(target.command(*args), check=check)


def _server_running(target: TmuxTarget) -> bool:
    result = _tmux(target, "list-sessions", check=False)
    return result.returncode == 0


def _server_context(target: TmuxTarget) -> tuple[dict[str, str], int]:
    socket_result = _tmux(target, "display-message", "-p", "#{socket_path}")
    pid_result = _tmux(target, "display-message", "-p", "#{pid}")
    session_result = _tmux(target, "list-sessions", "-F", "#{session_id}")
    socket_path = socket_result.stdout.strip()
    pid_text = pid_result.stdout.strip()
    session_id = session_result.stdout.splitlines()[0] if session_result.stdout else "$0"
    if not socket_path or not pid_text.isdigit():
        raise TerminalSessionError("tmux did not report a usable server socket and pid")
    env = os.environ.copy()
    env["TMUX"] = f"{socket_path},{pid_text},{session_id}"
    # Upstream expands $HOSTNAME by invoking hostname(1).  The vendored copy
    # avoids that dependency, and exporting this also helps older user copies.
    env.setdefault("HOSTNAME", socket.gethostname())
    return env, int(pid_text)


def _split_lines(output: str, expected: int) -> Iterable[list[str]]:
    for line in output.splitlines():
        fields = line.split("\t")
        if len(fields) < expected:
            fields.extend([""] * (expected - len(fields)))
        yield fields


def _int(value: str) -> int:
    try:
        return int(value)
    except ValueError:
        return 0


def _process_ancestry(pid: int) -> list[tuple[int, str]]:
    processes: list[tuple[int, str]] = []
    seen: set[int] = set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        proc = Path("/proc") / str(pid)
        try:
            raw = (proc / "cmdline").read_bytes()
            command = " ".join(
                part.decode("utf-8", "replace") for part in raw.split(b"\0") if part
            )
            processes.append((pid, command))
            stat = (proc / "stat").read_text(encoding="utf-8")
            # The comm field may contain spaces and parentheses.  Everything
            # after its final ')' begins with state then ppid.
            pid = int(stat.rsplit(")", 1)[1].strip().split()[1])
        except (OSError, ValueError, IndexError):
            break
    return processes


def _graphical_terminal_pid(pid: int) -> int | None:
    """Return the Foot/footclient ancestor PID exposed by Sway's tree."""

    for ancestor_pid, command in _process_ancestry(pid):
        executable = Path(command.split(" ", 1)[0]).name if command else ""
        if executable in {"foot", "footclient"}:
            return ancestor_pid
    return None


def inspect_server(target: TmuxTarget) -> dict[str, Any]:
    """Return verification-friendly state without changing tmux."""

    if not _server_running(target):
        return {"running": False, "sessions": [], "windows": [], "panes": [], "clients": []}

    _env, server_pid = _server_context(target)
    sessions_result = _tmux(
        target,
        "list-sessions",
        "-F",
        "#{session_name}\t#{session_windows}\t#{session_attached}\t#{session_id}",
    )
    windows_result = _tmux(
        target,
        "list-windows",
        "-a",
        "-F",
        "#{session_name}\t#{window_index}\t#{window_name}\t#{window_active}\t#{window_layout}",
    )
    panes_result = _tmux(
        target,
        "list-panes",
        "-a",
        "-F",
        "#{session_name}\t#{window_index}\t#{pane_index}\t#{pane_current_path}\t"
        "#{pane_current_command}\t#{pane_active}\t#{pane_left}\t#{pane_top}\t"
        "#{pane_width}\t#{pane_height}\t#{history_size}\t#{pane_title}",
    )
    clients_result = _tmux(
        target,
        "list-clients",
        "-F",
        "#{client_session}\t#{client_name}\t#{client_width}\t#{client_height}\t"
        "#{client_termname}\t#{client_control_mode}\t#{client_pid}",
        check=False,
    )

    sessions = [
        {
            "name": row[0],
            "windows": _int(row[1]),
            "attached": _int(row[2]),
            "id": row[3],
        }
        for row in _split_lines(sessions_result.stdout, 4)
    ]
    windows = [
        {
            "session": row[0],
            "index": _int(row[1]),
            "name": row[2],
            "active": row[3] == "1",
            "layout": row[4],
        }
        for row in _split_lines(windows_result.stdout, 5)
    ]
    panes = [
        {
            "session": row[0],
            "window": _int(row[1]),
            "index": _int(row[2]),
            "cwd": row[3],
            "command": row[4],
            "active": row[5] == "1",
            "left": _int(row[6]),
            "top": _int(row[7]),
            "width": _int(row[8]),
            "height": _int(row[9]),
            "history_size": _int(row[10]),
            "title": row[11],
        }
        for row in _split_lines(panes_result.stdout, 12)
    ]
    clients = []
    if clients_result.returncode == 0:
        for row in _split_lines(clients_result.stdout, 7):
            pid = _int(row[6])
            sway_pid = _graphical_terminal_pid(pid)
            clients.append(
                {
                    "session": row[0],
                    "name": row[1],
                    "width": _int(row[2]),
                    "height": _int(row[3]),
                    "term": row[4],
                    "control_mode": row[5] == "1",
                    "pid": pid,
                    "graphical": sway_pid is not None,
                    "sway_pid": sway_pid,
                }
            )
    return {
        "running": True,
        "server_pid": server_pid,
        "sessions": sessions,
        "windows": windows,
        "panes": panes,
        "clients": clients,
    }


def _option_value(target: TmuxTarget, option: str) -> OptionValue:
    result = _tmux(target, "show-options", "-gq", option, check=False)
    if result.returncode != 0 or not result.stdout.strip():
        return OptionValue(False)
    line = result.stdout.rstrip("\n")
    _name, separator, value = line.partition(" ")
    return OptionValue(True, value if separator else "")


def _set_option(target: TmuxTarget, option: str, value: str) -> None:
    _tmux(target, "set-option", "-gq", option, value)


def _restore_option(target: TmuxTarget, option: str, previous: OptionValue) -> None:
    if previous.exists:
        _set_option(target, option, previous.value)
    else:
        _tmux(target, "set-option", "-gu", option, check=False)


class ResurrectOptions:
    """Temporarily point tmux-resurrect at our private snapshot directory."""

    def __init__(self, target: TmuxTarget, resurrect_dir: Path, processes: str | None):
        self.target = target
        self.values = {
            "@resurrect-dir": str(resurrect_dir),
            "@resurrect-capture-pane-contents": "on",
            "@resurrect-pane-contents-area": "full",
        }
        if processes is not None:
            self.values["@resurrect-processes"] = processes
        self.previous: dict[str, OptionValue] = {}

    def __enter__(self) -> "ResurrectOptions":
        for option, value in self.values.items():
            self.previous[option] = _option_value(self.target, option)
            _set_option(self.target, option, value)
        return self

    def __exit__(self, *_exc: object) -> None:
        for option, previous in reversed(tuple(self.previous.items())):
            _restore_option(self.target, option, previous)


def _plugin_command(
    plugin: Path,
    script: str,
    target: TmuxTarget,
    resurrect_dir: Path,
    *,
    processes: str | None = None,
) -> subprocess.CompletedProcess[str]:
    env, _pid = _server_context(target)
    _private_dir(resurrect_dir)
    with ResurrectOptions(target, resurrect_dir, processes):
        args = [str(plugin / "scripts" / script)]
        if script == "save.sh":
            args.append("quiet")
        result = _run(args, env=env, check=False, timeout=60)
    if result.returncode != 0:
        message = result.stderr.strip() or result.stdout.strip() or "unknown error"
        raise TerminalSessionError(f"tmux-resurrect {script} failed: {message}")
    return result


def _snapshot_path(resurrect_dir: Path) -> Path | None:
    last = resurrect_dir / "last"
    try:
        path = last.resolve(strict=True)
    except FileNotFoundError:
        return None
    return path if path.is_file() else None


def _next_generation(state_dir: Path) -> int:
    latest = _read_json(state_dir / "session.json") or {}
    highest = _int(str(latest.get("generation", 0)))
    generations = state_dir / "generations"
    if generations.is_dir():
        for child in generations.iterdir():
            if child.is_dir() and child.name.isdigit():
                highest = max(highest, int(child.name))
    return highest + 1


def _write_generation(
    state_dir: Path,
    generation: int,
    metadata: Mapping[str, Any],
    snapshot: Path,
    pane_archive: Path | None,
) -> tuple[dict[str, Any], Path]:
    """Commit an immutable copy before advancing the mutable latest pointer."""

    generations = state_dir / "generations"
    _private_dir(generations)
    final_dir = generations / str(generation)
    if final_dir.exists():
        raise TerminalSessionError(f"terminal generation already exists: {generation}")
    temporary_dir = Path(
        tempfile.mkdtemp(prefix=f".{generation}.", dir=generations)
    )
    try:
        os.chmod(temporary_dir, 0o700)
        generation_snapshot = temporary_dir / "tmux_resurrect.txt"
        shutil.copyfile(snapshot, generation_snapshot)
        os.chmod(generation_snapshot, 0o600)
        _fsync_file(generation_snapshot)
        final_snapshot = final_dir / generation_snapshot.name

        generation_archive: Path | None = None
        final_archive: Path | None = None
        if pane_archive is not None and pane_archive.is_file():
            generation_archive = temporary_dir / "pane_contents.tar.gz"
            shutil.copyfile(pane_archive, generation_archive)
            os.chmod(generation_archive, 0o600)
            _fsync_file(generation_archive)
            final_archive = final_dir / generation_archive.name

        committed = dict(metadata)
        committed.update(
            schema=2,
            generation=generation,
            snapshot=str(final_snapshot),
            snapshot_sha256=_sha256(generation_snapshot),
            pane_contents_archive=str(final_archive) if final_archive else None,
            pane_contents_sha256=(
                _sha256(generation_archive) if generation_archive is not None else None
            ),
        )
        _atomic_json(temporary_dir / "session.json", committed)
        os.replace(temporary_dir, final_dir)
        _fsync_directory(generations)
        # `session.json` is an atomic latest-generation pointer.  The generation
        # directory remains independently addressable if later hooks save again.
        _atomic_json(state_dir / "session.json", committed)
        return committed, final_snapshot
    except BaseException:
        if temporary_dir.exists():
            shutil.rmtree(temporary_dir)
        raise


def _select_snapshot(
    state_dir: Path, expected_generation: int | None
) -> tuple[dict[str, Any], Path, Path | None] | None:
    if expected_generation is not None:
        if expected_generation < 1:
            raise TerminalSessionError("expected terminal generation must be positive")
        metadata_path = (
            state_dir / "generations" / str(expected_generation) / "session.json"
        )
        metadata = _read_json(metadata_path)
        if metadata is None:
            raise TerminalSessionError(
                f"requested terminal generation does not exist: {expected_generation}"
            )
        if _int(str(metadata.get("generation", 0))) != expected_generation:
            raise TerminalSessionError(
                f"terminal generation metadata mismatch: {expected_generation}"
            )
    else:
        metadata = _read_json(state_dir / "session.json")
        if metadata is None:
            return None

    raw_snapshot = metadata.get("snapshot")
    snapshot = Path(str(raw_snapshot)) if raw_snapshot else None
    if snapshot is None or not snapshot.is_file():
        # Backward compatibility with schema-1 state written before immutable
        # generations were introduced.
        snapshot = _snapshot_path(state_dir / "resurrect")
    if snapshot is None or not snapshot.is_file():
        if expected_generation is not None:
            raise TerminalSessionError(
                f"terminal generation {expected_generation} has no snapshot payload"
            )
        return None

    raw_archive = metadata.get("pane_contents_archive")
    archive = Path(str(raw_archive)) if raw_archive else state_dir / "resurrect" / "pane_contents.tar.gz"
    if not archive.is_file():
        archive = None
    return metadata, snapshot, archive


def _materialize_restore_dir(
    state_dir: Path, snapshot: Path, archive: Path | None
) -> Path:
    runtime_root = state_dir / "restore-runtime"
    _private_dir(runtime_root)
    runtime = Path(tempfile.mkdtemp(prefix="restore-", dir=runtime_root))
    os.chmod(runtime, 0o700)
    runtime_snapshot = runtime / "tmux_resurrect.txt"
    shutil.copyfile(snapshot, runtime_snapshot)
    os.chmod(runtime_snapshot, 0o600)
    os.symlink(runtime_snapshot.name, runtime / "last")
    if archive is not None:
        runtime_archive = runtime / "pane_contents.tar.gz"
        shutil.copyfile(archive, runtime_archive)
        os.chmod(runtime_archive, 0o600)
    return runtime


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _secure_snapshot_tree(state_dir: Path) -> None:
    for root, directories, files in os.walk(state_dir):
        os.chmod(root, 0o700)
        for directory in directories:
            os.chmod(Path(root) / directory, 0o700)
        for filename in files:
            path = Path(root) / filename
            if not path.is_symlink():
                os.chmod(path, 0o600)


def _base_result(action: str) -> dict[str, Any]:
    return {
        "ok": True,
        "action": action,
        "managed_app_ids": list(APP_IDS),
        "managed_window_count": 0,
        "managed_sway_pids": [],
    }


def save_sessions(
    *,
    state_dir: str | os.PathLike[str] | None = None,
    target: TmuxTarget | None = None,
    plugin_dir: str | os.PathLike[str] | None = None,
    processes: str | None = None,
) -> dict[str, Any]:
    """Save the addressed tmux server and return a JSON-serializable proof."""

    target = target or TmuxTarget()
    state = Path(state_dir) if state_dir is not None else default_state_dir()
    result = _base_result("save")
    with StateLock(state):
        if not _server_running(target):
            result.update(saved=False, reason="no_tmux_server", sessions=0, panes=0)
            return result

        plugin = resolve_plugin(plugin_dir)
        before = inspect_server(target)
        resurrect_dir = state / "resurrect"
        _plugin_command(
            plugin, "save.sh", target, resurrect_dir, processes=processes
        )
        snapshot = _snapshot_path(resurrect_dir)
        if snapshot is None or snapshot.stat().st_size == 0:
            raise TerminalSessionError("tmux-resurrect reported success but produced no snapshot")

        graphical_clients = [
            client
            for client in before["clients"]
            if client.get("graphical") and not client.get("control_mode")
        ]
        managed_sway_pids = sorted(
            {
                int(client["sway_pid"])
                for client in graphical_clients
                if client.get("sway_pid")
            }
        )
        generation = _next_generation(state)
        metadata = {
            "saved_at": time.time(),
            "plugin_path": str(plugin),
            "plugin_revision": (
                PLUGIN_REVISION if plugin == VENDORED_PLUGIN.resolve() else "external"
            ),
            "source_server_pid": before["server_pid"],
            "snapshot": str(snapshot),
            "snapshot_sha256": _sha256(snapshot),
            "sessions": before["sessions"],
            "windows": before["windows"],
            "panes": before["panes"],
            "clients": before["clients"],
            "managed_clients": graphical_clients,
            "managed_sway_pids": managed_sway_pids,
        }
        pane_archive = resurrect_dir / "pane_contents.tar.gz"
        metadata, immutable_snapshot = _write_generation(
            state,
            generation,
            metadata,
            snapshot,
            pane_archive if pane_archive.is_file() else None,
        )
        _secure_snapshot_tree(state)

        result.update(
            saved=True,
            generation=generation,
            server_pid=before["server_pid"],
            sessions=len(before["sessions"]),
            windows=len(before["windows"]),
            panes=len(before["panes"]),
            clients=len(before["clients"]),
            managed_window_count=len(graphical_clients),
            managed_sway_pids=managed_sway_pids,
            snapshot=str(immutable_snapshot),
            snapshot_sha256=metadata["snapshot_sha256"],
        )
        return result


def _start_bootstrap(target: TmuxTarget) -> None:
    # tmux-resurrect has explicit support for replacing/killing bootstrap
    # session "0", including when the saved workspace itself was named "0".
    command = target.command(
        "new-session",
        "-d",
        "-s",
        "0",
        "-x",
        "120",
        "-y",
        "40",
        starting_server=True,
    )
    _run(command, check=True)


def _session_names(server: Mapping[str, Any]) -> set[str]:
    return {str(session["name"]) for session in server.get("sessions", [])}


def _apply_active_selections(target: TmuxTarget, expected: Mapping[str, Any]) -> None:
    """Finish selections which upstream cannot set without an attached client."""

    for window in expected.get("windows", []):
        if window.get("active"):
            _tmux(
                target,
                "select-window",
                "-t",
                f"{window['session']}:{int(window['index'])}",
                check=False,
            )
    for pane in expected.get("panes", []):
        if pane.get("active"):
            _tmux(
                target,
                "select-pane",
                "-t",
                f"{pane['session']}:{int(pane['window'])}.{int(pane['index'])}",
                check=False,
            )


def _verify_restore(expected: Mapping[str, Any], actual: Mapping[str, Any]) -> dict[str, Any]:
    expected_sessions = {str(item["name"]) for item in expected.get("sessions", [])}
    actual_sessions = _session_names(actual)
    missing_sessions = sorted(expected_sessions - actual_sessions)

    actual_panes: dict[tuple[str, int, int], Mapping[str, Any]] = {
        (str(pane["session"]), int(pane["window"]), int(pane["index"])): pane
        for pane in actual.get("panes", [])
    }
    missing_panes: list[str] = []
    cwd_mismatches: list[dict[str, str]] = []
    geometry_mismatches: list[dict[str, Any]] = []
    active_pane_mismatches: list[str] = []
    for pane in expected.get("panes", []):
        key = (str(pane["session"]), int(pane["window"]), int(pane["index"]))
        restored = actual_panes.get(key)
        label = f"{key[0]}:{key[1]}.{key[2]}"
        if restored is None:
            missing_panes.append(label)
            continue
        if pane.get("cwd") and restored.get("cwd") != pane.get("cwd"):
            cwd_mismatches.append(
                {"pane": label, "expected": str(pane["cwd"]), "actual": str(restored["cwd"])}
            )
        expected_geometry = tuple(
            int(pane.get(field, 0)) for field in ("left", "top", "width", "height")
        )
        actual_geometry = tuple(
            int(restored.get(field, 0)) for field in ("left", "top", "width", "height")
        )
        if expected_geometry != actual_geometry:
            geometry_mismatches.append(
                {"pane": label, "expected": expected_geometry, "actual": actual_geometry}
            )
        if bool(pane.get("active")) != bool(restored.get("active")):
            active_pane_mismatches.append(label)

    actual_windows: dict[tuple[str, int], Mapping[str, Any]] = {
        (str(window["session"]), int(window["index"])): window
        for window in actual.get("windows", [])
    }
    active_window_mismatches: list[str] = []
    for window in expected.get("windows", []):
        key = (str(window["session"]), int(window["index"]))
        restored_window = actual_windows.get(key)
        if restored_window is not None and bool(window.get("active")) != bool(
            restored_window.get("active")
        ):
            active_window_mismatches.append(f"{key[0]}:{key[1]}")
    return {
        "passed": not (
            missing_sessions
            or missing_panes
            or cwd_mismatches
            or geometry_mismatches
            or active_pane_mismatches
            or active_window_mismatches
        ),
        "missing_sessions": missing_sessions,
        "missing_panes": missing_panes,
        "cwd_mismatches": cwd_mismatches,
        "geometry_mismatches": geometry_mismatches,
        "active_pane_mismatches": active_pane_mismatches,
        "active_window_mismatches": active_window_mismatches,
    }


def _foot_command(
    session_name: str,
    width: int = 0,
    height: int = 0,
    target: TmuxTarget | None = None,
) -> list[str]:
    target = target or TmuxTarget()
    executable = os.environ.get("WIFI_POPUP_TERMINAL", "foot")
    command = [
        executable,
        "--app-id",
        "terminal",
        "--title",
        f"tmux:{session_name}",
    ]
    if width > 0 and height > 0:
        command.extend(("--window-size-chars", f"{width}x{height}"))
    command.extend(_tmux_in_fresh_terminal(target, "attach-session", "-t", session_name))
    return command


def _tmux_in_fresh_terminal(target: TmuxTarget, *args: str) -> list[str]:
    """Address the intended server but prevent tmux's false nested-client check."""

    effective = target
    inherited_tmux = os.environ.get("TMUX", "")
    if not target.socket_name and not target.socket_path and inherited_tmux:
        inherited_socket = inherited_tmux.split(",", 1)[0]
        if inherited_socket:
            effective = TmuxTarget(socket_path=inherited_socket, config_file=target.config_file)
    return ["env", "-u", "TMUX", *effective.command(*args)]


def _launch_missing_clients(
    target: TmuxTarget, metadata: Mapping[str, Any], mode: str
) -> list[dict[str, Any]]:
    if mode == "never":
        return []
    if mode == "auto" and not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        return []
    saved_clients = [
        client
        for client in metadata.get("managed_clients", [])
        if not client.get("control_mode")
    ]
    if not saved_clients:
        return []
    current = inspect_server(target)
    attached = collections.Counter(
        str(client["session"])
        for client in current.get("clients", [])
        if not client.get("control_mode")
    )
    desired = collections.Counter(str(client["session"]) for client in saved_clients)
    launched: list[dict[str, Any]] = []
    for session_name, count in desired.items():
        exemplar = next(client for client in saved_clients if client["session"] == session_name)
        for _index in range(max(0, count - attached[session_name])):
            command = _foot_command(
                session_name,
                int(exemplar.get("width", 0)),
                int(exemplar.get("height", 0)),
                target,
            )
            try:
                subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except OSError as exc:
                raise TerminalSessionError(f"cannot launch replacement Foot client: {exc}") from exc
            launched.append({"session": session_name, "command": command})
    return launched


def restore_sessions(
    *,
    state_dir: str | os.PathLike[str] | None = None,
    target: TmuxTarget | None = None,
    plugin_dir: str | os.PathLike[str] | None = None,
    processes: str | None = None,
    launch_clients: str = "auto",
    force: bool = False,
    expected_generation: int | None = None,
) -> dict[str, Any]:
    """Restore a saved tmux workspace without replacing unrelated sessions."""

    target = target or TmuxTarget()
    state = Path(state_dir) if state_dir is not None else default_state_dir()
    result = _base_result("restore")
    with StateLock(state):
        selected = _select_snapshot(state, expected_generation)
        if selected is None:
            result.update(restored=False, reason="no_snapshot", sessions=0, panes=0)
            return result
        metadata, snapshot, pane_archive = selected
        expected_hash = metadata.get("snapshot_sha256")
        if expected_hash and _sha256(snapshot) != expected_hash:
            raise TerminalSessionError("terminal snapshot checksum does not match metadata")
        archive_hash = metadata.get("pane_contents_sha256")
        if archive_hash and (
            pane_archive is None or _sha256(pane_archive) != archive_hash
        ):
            raise TerminalSessionError("terminal pane-contents checksum does not match metadata")

        plugin = resolve_plugin(plugin_dir)
        if not _server_running(target):
            _start_bootstrap(target)
        before = inspect_server(target)
        expected_sessions = {str(item["name"]) for item in metadata.get("sessions", [])}
        missing_before = expected_sessions - _session_names(before)
        plugin_ran = bool(missing_before or force)
        if plugin_ran:
            runtime_dir = _materialize_restore_dir(state, snapshot, pane_archive)
            try:
                _plugin_command(
                    plugin, "restore.sh", target, runtime_dir, processes=processes
                )
            finally:
                shutil.rmtree(runtime_dir, ignore_errors=True)
            _apply_active_selections(target, metadata)

        after = inspect_server(target)
        verification = _verify_restore(metadata, after)
        if not verification["passed"]:
            raise TerminalSessionError(
                "tmux restore verification failed: " + json.dumps(verification, sort_keys=True)
            )
        launched = _launch_missing_clients(target, metadata, launch_clients)
        managed_count = len(metadata.get("managed_clients", []))
        result.update(
            restored=True,
            generation=metadata.get("generation"),
            server_pid=after["server_pid"],
            plugin_ran=plugin_ran,
            sessions=len(metadata.get("sessions", [])),
            windows=len(metadata.get("windows", [])),
            panes=len(metadata.get("panes", [])),
            managed_window_count=managed_count,
            expected_generation=expected_generation,
            launched_clients=len(launched),
            launched=launched,
            verification=verification,
            snapshot=str(snapshot),
        )
        return result


def launch_terminal(
    session_name: str | None,
    cwd: str | None,
    command: Sequence[str],
    *,
    target: TmuxTarget | None = None,
    execute: bool = True,
) -> list[str]:
    """Build (and normally exec) a Foot window attached to a named session."""

    target = target or TmuxTarget()
    if session_name is None:
        session_name = f"terminal-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    if not SESSION_NAME_RE.fullmatch(session_name):
        raise TerminalSessionError(
            "session name may contain only ASCII letters, digits, '-' and '_'"
        )
    working_directory = str(Path(cwd or os.getcwd()).expanduser().resolve())
    if not Path(working_directory).is_dir():
        raise TerminalSessionError(f"working directory does not exist: {working_directory}")

    executable = os.environ.get("WIFI_POPUP_TERMINAL", "foot")
    tmux_command = _tmux_in_fresh_terminal(
        target,
        "new-session",
        "-A",
        "-s",
        session_name,
        "-c",
        working_directory,
    )
    if command:
        tmux_command.append(shlex.join(command))
    foot_command = [
        executable,
        "--app-id",
        "terminal",
        "--title",
        f"tmux:{session_name}",
        *tmux_command,
    ]
    if execute:
        # Place the window in the main CPU pool, or hand it the reserved
        # core when the pool is saturated so a wedged machine still opens
        # a shell. Only on the real launch: a dry run describes the
        # terminal being built, not the cgroup it would land in.
        placed = cpu_reserve.terminal_launch_command(foot_command)
        os.execvp(placed[0], placed)
    return foot_command


def status(
    *, state_dir: str | os.PathLike[str] | None = None, target: TmuxTarget | None = None
) -> dict[str, Any]:
    target = target or TmuxTarget()
    state = Path(state_dir) if state_dir is not None else default_state_dir()
    metadata = _read_json(state / "session.json")
    selected = _select_snapshot(state, None) if metadata is not None else None
    server = inspect_server(target)
    result = _base_result("status")
    result.update(
        snapshot_available=selected is not None,
        generation=metadata.get("generation") if metadata else None,
        server=server,
        managed_window_count=len(metadata.get("managed_clients", [])) if metadata else 0,
        managed_sway_pids=metadata.get("managed_sway_pids", []) if metadata else [],
    )
    return result


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", help="private snapshot directory")
    socket_group = parser.add_mutually_exclusive_group()
    socket_group.add_argument("--socket-name", help="tmux -L socket name")
    socket_group.add_argument("--socket-path", help="tmux -S socket path")
    parser.add_argument("--tmux-config", help="config used only if restore starts a server")
    parser.add_argument("--plugin-dir", help="tmux-resurrect checkout")
    parser.add_argument(
        "--processes",
        help="temporary @resurrect-processes value; defaults to the user's setting",
    )
    subparsers = parser.add_subparsers(dest="action")
    subparsers.add_parser("save", help="save every session on the selected server")
    restore = subparsers.add_parser("restore", help="restore saved sessions")
    restore.add_argument("--force", action="store_true", help="run plugin even if sessions exist")
    restore.add_argument(
        "--expected-generation",
        type=int,
        help="restore this immutable generation instead of the latest checkpoint",
    )
    restore.add_argument(
        "--launch-clients",
        choices=("auto", "always", "never"),
        default="auto",
        help="reopen saved graphical Foot clients (default: auto)",
    )
    subparsers.add_parser("status", help="inspect snapshot and live tmux state")
    launch = subparsers.add_parser("launch", help="open Foot on a named tmux session")
    launch.add_argument("--session")
    launch.add_argument("--cwd")
    launch.add_argument("--dry-run", action="store_true")
    launch.add_argument("command", nargs=argparse.REMAINDER)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    os.umask(0o077)
    parser = _parser()
    args = parser.parse_args(argv)
    action = args.action or "restore"
    target = TmuxTarget(args.socket_name, args.socket_path, args.tmux_config)
    common = {
        "state_dir": args.state_dir,
        "target": target,
    }
    try:
        if action == "save":
            result = save_sessions(
                **common, plugin_dir=args.plugin_dir, processes=args.processes
            )
        elif action == "restore":
            result = restore_sessions(
                **common,
                plugin_dir=args.plugin_dir,
                processes=args.processes,
                launch_clients=getattr(args, "launch_clients", "auto"),
                force=getattr(args, "force", False),
                expected_generation=getattr(args, "expected_generation", None),
            )
        elif action == "status":
            result = status(**common)
        elif action == "launch":
            command = list(args.command)
            if command and command[0] == "--":
                command.pop(0)
            built = launch_terminal(
                args.session,
                args.cwd,
                command,
                target=target,
                execute=not args.dry_run,
            )
            result = {**_base_result("launch"), "command": built}
        else:  # pragma: no cover - argparse owns this branch
            parser.error(f"unknown action: {action}")
            return 2
    except TerminalSessionError as exc:
        print(f"terminal-session: {exc}", file=sys.stderr)
        result = {**_base_result(action), "ok": False, "error": str(exc)}
        print(json.dumps(result, separators=(",", ":")))
        return 1
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
