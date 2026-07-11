#!/usr/bin/env python3
"""Transactional Sway session snapshots and reconstruction.

This is deliberately a reconstruction system, not a claim that restarting an
application restores its in-memory state.  Application-specific adapters
(Chromium, tmux/Foot, and the startup screenshot overlay) save that state.  The
core records Sway's complete tree and output metadata, recreates workspace
layout placeholders, launches anything the adapters did not manage, and only
consumes a snapshot after every required step has succeeded.

Snapshot and report files may contain commands, titles, and URLs.  They are
therefore always stored below a 0700 directory as atomic 0600 files.
"""

from __future__ import annotations

import argparse
import datetime as _datetime
import fcntl
import json
import os
from pathlib import Path
import queue
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from typing import Any, Callable, Iterable, Mapping, Sequence


SCHEMA_NAME = "wifi-popup.sway-session"
SCHEMA_VERSION = 2
REPORT_SCHEMA = "wifi-popup.sway-session-report"

APP_DIR = Path(__file__).resolve().parent
STATE_DIR = Path(
    os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state"))
) / "wifi-popup"
SESSION_FILE = STATE_DIR / "sway-session.json"
LAST_SESSION_FILE = STATE_DIR / "sway-session.last-success.json"
STATUS_FILE = STATE_DIR / "sway-session-status.json"
REPORT_FILE = STATE_DIR / "sway-session-report.json"
RESTORE_JOURNAL_FILE = STATE_DIR / "sway-session-restore-journal.json"

# An explicitly configured adapter is required.  Repo defaults are optional:
# they become part of a snapshot only once their executable exists.
DEFAULT_ADAPTERS = (
    ("browser", APP_DIR / "chromium_session" / "bin" / "chromium-session", "normal"),
    ("terminal", APP_DIR / "terminal_session.py", "normal"),
    # Capture this last on save; it is still restored first via phase=early.
    ("overlay", APP_DIR / "session_overlay.py", "early"),
)
ADAPTER_ENV = {
    "overlay": "WIFI_POPUP_OVERLAY_SESSION_CLI",
    "browser": "WIFI_POPUP_BROWSER_SESSION_CLI",
    "terminal": "WIFI_POPUP_TERMINAL_SESSION_CLI",
}

# Windows owned by the desktop shell are intentionally recorded in the raw
# tree, but not relaunched as user applications.
SKIP_APP_IDS = (
    "waybar",
    "swaybg",
    "swaynag",
    "wifi-popup",
    "clipboard_popup",
    "dunst",
)

# Opening one of these commands per saved window commonly creates duplicates;
# these applications have their own multi-window/session machinery.  Adapters
# take precedence, while this remains a safe fallback when an adapter is absent.
SINGLETON_APP_IDS = {
    "chromium",
    "chromium-browser",
    "google-chrome",
    "google-chrome-stable",
    "firefox",
    "code",
    "code-oss",
    "codium",
    "discord",
    "slack",
    "signal",
    "spotify",
}
DEFAULT_WINDOW_TIMEOUT = float(os.environ.get("WIFI_POPUP_RESTORE_TIMEOUT", "10"))
ADAPTER_TIMEOUT = float(os.environ.get("WIFI_POPUP_ADAPTER_TIMEOUT", "240"))
INTERNAL_MARK_PREFIX = "__wifi_popup_restore_"


class SessionError(RuntimeError):
    """An actionable snapshot or restore error."""


def utc_now() -> str:
    return _datetime.datetime.now(_datetime.timezone.utc).isoformat()


def _private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)


def atomic_json(path: Path, payload: Mapping[str, Any]) -> None:
    """Atomically write private JSON and fsync it before publication."""
    _private_dir(path.parent)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        os.chmod(path, 0o600)
        directory_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _restore_instance() -> dict[str, str]:
    try:
        boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        boot_id = "unknown"
    return {
        "boot_id": boot_id,
        "sway_socket": os.environ.get("SWAYSOCK", ""),
    }


def load_restore_journal(snapshot_id: str) -> dict[str, Any]:
    """Return an idempotency journal scoped to this compositor instance."""
    identity = _restore_instance()
    journal: dict[str, Any] | None = None
    try:
        candidate = read_json(RESTORE_JOURNAL_FILE)
    except FileNotFoundError:
        candidate = None
    except SessionError:
        candidate = None
    if (
        candidate
        and candidate.get("snapshot_id") == snapshot_id
        and candidate.get("instance") == identity
    ):
        journal = candidate
    if journal is None:
        journal = {
            "schema": 1,
            "snapshot_id": snapshot_id,
            "instance": identity,
            "completed_adapters": [],
            "created_at": utc_now(),
        }
        atomic_json(RESTORE_JOURNAL_FILE, journal)
    return journal


def record_completed_adapter(journal: dict[str, Any], name: str) -> None:
    completed = journal.setdefault("completed_adapters", [])
    if name not in completed:
        completed.append(name)
    journal["updated_at"] = utc_now()
    atomic_json(RESTORE_JOURNAL_FILE, journal)


def clear_restore_journal() -> None:
    try:
        RESTORE_JOURNAL_FILE.unlink()
    except FileNotFoundError:
        return
    _fsync_directory(RESTORE_JOURNAL_FILE.parent)


def read_json(path: Path) -> dict[str, Any]:
    try:
        with path.open(encoding="utf-8") as handle:
            value = json.load(handle)
    except FileNotFoundError:
        raise
    except (OSError, json.JSONDecodeError) as exc:
        raise SessionError(f"could not read {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise SessionError(f"{path} does not contain a JSON object")
    return value


class StateLock:
    def __init__(self, state_dir: Path | None = None):
        self.state_dir = state_dir or STATE_DIR
        self.handle: Any = None

    def __enter__(self) -> "StateLock":
        _private_dir(self.state_dir)
        self.handle = (self.state_dir / ".sway-session.lock").open(
            "a+", encoding="utf-8"
        )
        os.chmod(self.handle.name, 0o600)
        fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, *_exc: object) -> None:
        if self.handle is not None:
            fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
            self.handle.close()


def update_status(
    operation: str,
    phase: str,
    message: str,
    *,
    snapshot_id: str | None = None,
    current: int | None = None,
    total: int | None = None,
    success: bool | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema": 1,
        "operation": operation,
        "phase": phase,
        "message": message,
        "updated_at": utc_now(),
    }
    if snapshot_id:
        payload["snapshot_id"] = snapshot_id
    if current is not None:
        payload["current"] = current
    if total is not None:
        payload["total"] = total
    if success is not None:
        payload["success"] = success
    if error:
        payload["error"] = error
    atomic_json(STATUS_FILE, payload)
    return payload


class SwayClient:
    """Small injectable wrapper around swaymsg."""

    def __init__(
        self,
        runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
        popen: Callable[..., subprocess.Popen[str]] = subprocess.Popen,
    ):
        self.runner = runner
        self.popen = popen

    def get_json(self, message_type: str) -> Any:
        result = self.runner(
            ["swaymsg", "-t", message_type],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise SessionError(result.stderr.strip() or f"swaymsg {message_type} failed")
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise SessionError(f"swaymsg {message_type} returned invalid JSON") from exc

    def command(self, command: str) -> list[dict[str, Any]]:
        result = self.runner(
            ["swaymsg", "-t", "command", command],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise SessionError(result.stderr.strip() or f"Sway command failed: {command}")
        try:
            replies = json.loads(result.stdout or "[]")
        except json.JSONDecodeError as exc:
            raise SessionError(f"Sway command returned invalid JSON: {command}") from exc
        if isinstance(replies, dict):
            replies = [replies]
        failures = [reply for reply in replies if not reply.get("success", False)]
        if failures:
            reason = failures[0].get("error") or "command rejected"
            raise SessionError(f"Sway command failed ({reason}): {command}")
        return replies

    def event_stream(self) -> "WindowEventStream":
        return WindowEventStream(self.popen)


def _read_proc_file(pid: int, name: str, binary: bool = False) -> Any:
    mode = "rb" if binary else "r"
    kwargs = {} if binary else {"encoding": "utf-8", "errors": "replace"}
    with open(f"/proc/{pid}/{name}", mode, **kwargs) as handle:
        return handle.read()


def process_metadata(pid: int) -> dict[str, Any]:
    result: dict[str, Any] = {"pid": pid, "cmdline": None, "cwd": None, "exe": None}
    try:
        raw = _read_proc_file(pid, "cmdline", binary=True)
        result["cmdline"] = [
            part.decode("utf-8", "replace")
            for part in raw.split(b"\x00")
            if part
        ] or None
    except OSError:
        pass
    for key in ("cwd", "exe"):
        try:
            result[key] = os.readlink(f"/proc/{pid}/{key}")
        except OSError:
            pass
    try:
        # Start time disambiguates a reused PID without recording the full stat.
        fields = _read_proc_file(pid, "stat").split()
        result["start_ticks"] = int(fields[21]) if len(fields) > 21 else None
    except (OSError, ValueError):
        result["start_ticks"] = None
    return result


def app_identity(node: Mapping[str, Any]) -> str | None:
    app_id = node.get("app_id")
    if app_id:
        return str(app_id)
    properties = node.get("window_properties") or {}
    return properties.get("class") or properties.get("instance")


def should_skip(identity: str | None) -> bool:
    if not identity:
        return False
    lowered = identity.casefold()
    return any(value in lowered for value in SKIP_APP_IDS)


def _rect(value: Any) -> dict[str, int]:
    value = value if isinstance(value, Mapping) else {}
    return {
        key: int(value.get(key, 0) or 0)
        for key in ("x", "y", "width", "height")
    }


def _workspace_summary(node: Mapping[str, Any], output: str | None) -> dict[str, Any]:
    return {
        "id": node.get("id"),
        "num": node.get("num", -1),
        "name": node.get("name", ""),
        "output": output,
        "layout": node.get("layout"),
        "orientation": node.get("orientation"),
        "rect": _rect(node.get("rect")),
        "focused": bool(node.get("focused")),
        "visible": bool(node.get("visible")),
        "urgent": bool(node.get("urgent")),
        "representation": node.get("representation"),
        "focus": list(node.get("focus") or []),
    }


def collect_session_tree(
    tree: Mapping[str, Any],
    proc_reader: Callable[[int], dict[str, Any]] = process_metadata,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return normalized windows and workspace metadata from a raw Sway tree."""
    windows: list[dict[str, Any]] = []
    workspaces: list[dict[str, Any]] = []

    def walk(
        node: Mapping[str, Any],
        *,
        output: str | None,
        workspace: dict[str, Any] | None,
        floating: bool,
        path: list[dict[str, Any]],
    ) -> None:
        node_type = node.get("type")
        if node_type == "output" and node.get("name") not in (None, "__i3"):
            output = str(node.get("name"))
        if node_type == "workspace":
            workspace = _workspace_summary(node, output)
            workspaces.append(workspace)

        children = list(node.get("nodes") or [])
        floating_children = list(node.get("floating_nodes") or [])
        pid = node.get("pid")
        properties = dict(node.get("window_properties") or {})
        is_window = bool(
            node_type in ("con", "floating_con")
            and not children
            and not floating_children
            and (pid or node.get("app_id") or properties or node.get("window"))
        )
        if is_window:
            identity = app_identity(node)
            process = proc_reader(int(pid)) if pid else {
                "pid": None,
                "cmdline": None,
                "cwd": None,
                "exe": None,
                "start_ticks": None,
            }
            restore_policy = "skip" if should_skip(identity) else "launch"
            windows.append(
                {
                    "node_id": node.get("id"),
                    "pid": pid,
                    "app_id": node.get("app_id"),
                    "shell": node.get("shell"),
                    "identity": identity,
                    "name": node.get("name"),
                    "window": node.get("window"),
                    "window_properties": properties,
                    "workspace": dict(workspace or {}),
                    "output": output,
                    "tree_path": list(path),
                    "floating": bool(floating or node_type == "floating_con"),
                    "floating_state": node.get("floating"),
                    "fullscreen_mode": int(node.get("fullscreen_mode", 0) or 0),
                    "sticky": bool(node.get("sticky")),
                    "scratchpad_state": node.get("scratchpad_state", "none"),
                    "focused": bool(node.get("focused")),
                    "urgent": bool(node.get("urgent")),
                    "marks": list(node.get("marks") or []),
                    "layout": node.get("layout"),
                    "orientation": node.get("orientation"),
                    "percent": node.get("percent"),
                    "border": node.get("border"),
                    "current_border_width": node.get("current_border_width"),
                    "rect": _rect(node.get("rect")),
                    "deco_rect": _rect(node.get("deco_rect")),
                    "window_rect": _rect(node.get("window_rect")),
                    "geometry": _rect(node.get("geometry")),
                    "process": process,
                    "restore_policy": restore_policy,
                }
            )

        node_descriptor = {
            "id": node.get("id"),
            "type": node_type,
            "layout": node.get("layout"),
            "orientation": node.get("orientation"),
            "percent": node.get("percent"),
            "focus": list(node.get("focus") or []),
        }
        for index, child in enumerate(children):
            walk(
                child,
                output=output,
                workspace=workspace,
                floating=floating,
                path=path + [{**node_descriptor, "branch": "nodes", "index": index}],
            )
        for index, child in enumerate(floating_children):
            walk(
                child,
                output=output,
                workspace=workspace,
                floating=True,
                path=path
                + [{**node_descriptor, "branch": "floating_nodes", "index": index}],
            )

    walk(tree, output=None, workspace=None, floating=False, path=[])
    return windows, workspaces


def iter_nodes(tree: Mapping[str, Any]) -> Iterable[Mapping[str, Any]]:
    yield tree
    for child in list(tree.get("nodes") or []) + list(tree.get("floating_nodes") or []):
        yield from iter_nodes(child)


def leaf_windows(tree: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [
        node
        for node in iter_nodes(tree)
        if node.get("type") in ("con", "floating_con")
        and not node.get("nodes")
        and not node.get("floating_nodes")
        and (
            node.get("pid")
            or node.get("app_id")
            or node.get("window_properties")
            or node.get("window")
        )
    ]


def focused_context(tree: Mapping[str, Any]) -> dict[str, Any]:
    focused = next((node for node in iter_nodes(tree) if node.get("focused")), None)
    if not focused:
        return {}
    workspace = next(
        (
            node
            for node in iter_nodes(tree)
            if node.get("type") == "workspace"
            and focused.get("id") in _descendant_ids(node)
        ),
        None,
    )
    output = next(
        (
            node
            for node in iter_nodes(tree)
            if node.get("type") == "output"
            and node.get("name") != "__i3"
            and focused.get("id") in _descendant_ids(node)
        ),
        None,
    )
    return {
        "node_id": focused.get("id"),
        "app_id": focused.get("app_id"),
        "name": focused.get("name"),
        "workspace": _workspace_summary(
            workspace, str(output.get("name")) if output else None
        )
        if workspace
        else None,
        "output": str(output.get("name")) if output else None,
    }


def _descendant_ids(node: Mapping[str, Any]) -> set[Any]:
    return {child.get("id") for child in iter_nodes(node)}


def _regex_exact(value: Any) -> str:
    return "^" + re.escape(str(value)) + "$"


def swallow_matcher(node: Mapping[str, Any]) -> dict[str, str]:
    if node.get("app_id"):
        return {"app_id": _regex_exact(node["app_id"])}
    properties = node.get("window_properties") or {}
    matcher: dict[str, str] = {}
    for source, target in (
        ("class", "class"),
        ("instance", "instance"),
        ("window_role", "window_role"),
        ("window_type", "window_type"),
    ):
        if properties.get(source):
            matcher[target] = _regex_exact(properties[source])
    if not matcher and node.get("name"):
        matcher["title"] = _regex_exact(node["name"])
    return matcher


LAYOUT_KEYS = (
    "type",
    "layout",
    "orientation",
    "percent",
    "border",
    "current_border_width",
    "floating",
    "fullscreen_mode",
    "sticky",
)


def make_layout_node(node: Mapping[str, Any], snapshot_token: str) -> dict[str, Any] | None:
    children = [
        value
        for child in node.get("nodes") or []
        if (value := make_layout_node(child, snapshot_token)) is not None
    ]
    floating_children = [
        value
        for child in node.get("floating_nodes") or []
        if (value := make_layout_node(child, snapshot_token)) is not None
    ]
    is_window = bool(
        node.get("type") in ("con", "floating_con")
        and not children
        and not floating_children
        and (
            node.get("pid")
            or node.get("app_id")
            or node.get("window_properties")
            or node.get("window")
        )
    )
    if is_window and should_skip(app_identity(node)):
        return None
    result = {key: node.get(key) for key in LAYOUT_KEYS if node.get(key) is not None}
    if children:
        result["nodes"] = children
    if floating_children:
        result["floating_nodes"] = floating_children
    if is_window:
        matcher = swallow_matcher(node)
        if not matcher:
            return None
        result["swallows"] = [matcher]
        marks = [mark for mark in node.get("marks") or [] if not mark.startswith(INTERNAL_MARK_PREFIX)]
        marks.append(f"{INTERNAL_MARK_PREFIX}{snapshot_token}_{node.get('id')}")
        result["marks"] = marks
        result.pop("nodes", None)
        result.pop("floating_nodes", None)
    elif not children and not floating_children:
        return None
    return result


def workspace_layouts(tree: Mapping[str, Any], snapshot_id: str) -> list[dict[str, Any]]:
    token = re.sub(r"[^a-zA-Z0-9]", "", snapshot_id)[:16]
    layouts: list[dict[str, Any]] = []
    output_name: str | None = None

    def walk(node: Mapping[str, Any], output: str | None) -> None:
        if node.get("type") == "output" and node.get("name") != "__i3":
            output = node.get("name")
        if node.get("type") == "workspace":
            if internal_workspace(node):
                return
            layout = make_layout_node(node, token)
            if layout:
                layout.pop("type", None)
                layouts.append(
                    {
                        "workspace": _workspace_summary(node, output),
                        "layout": layout,
                    }
                )
            return
        for child in list(node.get("nodes") or []) + list(node.get("floating_nodes") or []):
            walk(child, output)

    walk(tree, output_name)
    return layouts


def sway_quote(value: Any) -> str:
    """Quote an arbitrary Sway command argument."""
    return json.dumps(str(value), ensure_ascii=False)


def internal_workspace(workspace: Mapping[str, Any]) -> bool:
    return str(workspace.get("name", "")).startswith("__")


def workspace_command(workspace: Mapping[str, Any]) -> str:
    number = workspace.get("num", -1)
    name = workspace.get("name", "")
    if isinstance(number, int) and number >= 0:
        return f"workspace number {number}"
    if name:
        return f"workspace {sway_quote(name)}"
    raise SessionError("saved window has no usable workspace")


def _adapter_executable(path: Path) -> list[str]:
    if path.suffix == ".py" or not os.access(path, os.X_OK):
        return [sys.executable, str(path)]
    return [str(path)]


def _adapter_command(adapter: Mapping[str, Any], action: str) -> list[str]:
    path = Path(str(adapter["path"]))
    command = _adapter_executable(path)
    binding = adapter.get("binding") or {}
    if action == "restore" and adapter.get("name") == "terminal" and binding.get("state_dir"):
        command.extend(("--state-dir", str(binding["state_dir"])))
    command.append(action)
    if action == "restore" and adapter.get("name") == "browser":
        saved_result = adapter.get("saved_result") or {}
        snapshot_id = binding.get("snapshot_id") or saved_result.get("snapshot_id")
        if snapshot_id:
            command.append(str(snapshot_id))
    if action == "restore" and adapter.get("name") == "terminal":
        generation = binding.get("generation")
        if generation is not None:
            command.extend(("--expected-generation", str(generation)))
    return command


def parse_adapter_json(stdout: str) -> dict[str, Any]:
    if not stdout.strip():
        return {}
    try:
        value = json.loads(stdout)
        return value if isinstance(value, dict) else {"result": value}
    except json.JSONDecodeError:
        for line in reversed(stdout.splitlines()):
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            return value if isinstance(value, dict) else {"result": value}
    return {"output": stdout.strip()[-4000:]}


def discover_adapters(overrides: Sequence[str] = ()) -> list[dict[str, Any]]:
    configured: dict[str, tuple[Path, str, bool]] = {}
    for name, default_path, phase in DEFAULT_ADAPTERS:
        env_name = ADAPTER_ENV[name]
        explicit = os.environ.get(env_name)
        path = Path(explicit).expanduser() if explicit else default_path
        required = bool(explicit)
        if path.exists() or required:
            configured[name] = (path, phase, required)
    for specification in overrides:
        if "=" not in specification:
            raise SessionError(f"invalid adapter {specification!r}; expected name=/path")
        name, raw_path = specification.split("=", 1)
        if not name or not raw_path:
            raise SessionError(f"invalid adapter {specification!r}; expected name=/path")
        phase = "early" if name == "overlay" else "normal"
        configured[name] = (Path(raw_path).expanduser(), phase, True)
    return [
        {"name": name, "path": str(path), "phase": phase, "required": required}
        for name, (path, phase, required) in configured.items()
    ]


def run_adapter(
    adapter: Mapping[str, Any],
    action: str,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, Any]:
    path = Path(str(adapter["path"]))
    if not path.is_file():
        raise SessionError(f"{adapter['name']} adapter is missing: {path}")
    command = _adapter_command(adapter, action)
    run_environment = None
    binding = adapter.get("binding") or {}
    if action == "restore" and binding.get("xdg_state_home"):
        run_environment = {**os.environ, "XDG_STATE_HOME": str(binding["xdg_state_home"])}
    try:
        result = runner(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=ADAPTER_TIMEOUT,
            env=run_environment,
        )
    except subprocess.TimeoutExpired as exc:
        raise SessionError(
            f"{adapter['name']} adapter timed out after {ADAPTER_TIMEOUT:g}s"
        ) from exc
    parsed = parse_adapter_json(result.stdout)
    record = {
        **dict(adapter),
        "action": action,
        "command": command,
        "returncode": result.returncode,
        "result": parsed,
        "stderr": result.stderr.strip()[-4000:],
        "finished_at": utc_now(),
    }
    if result.returncode != 0:
        detail = record["stderr"] or parsed.get("error") or "unknown error"
        raise SessionError(f"{adapter['name']} adapter {action} failed: {detail}")
    return record


def adapter_generation_dir(snapshot_id: str) -> Path:
    token = re.sub(r"[^a-zA-Z0-9_-]", "", snapshot_id)
    return STATE_DIR / "adapter-generations" / token


def _secure_tree(path: Path) -> None:
    for root, directories, files in os.walk(path, followlinks=False):
        os.chmod(root, 0o700)
        for directory in directories:
            candidate = Path(root) / directory
            if not candidate.is_symlink():
                os.chmod(candidate, 0o700)
        for filename in files:
            candidate = Path(root) / filename
            if not candidate.is_symlink():
                os.chmod(candidate, 0o600)


def _validate_internal_symlinks(source: Path) -> None:
    root = source.resolve()
    for candidate in source.rglob("*"):
        if not candidate.is_symlink():
            continue
        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(root)
        except (OSError, ValueError) as exc:
            raise SessionError(f"adapter state contains unsafe symlink: {candidate}") from exc


def _copy_private_generation(source: Path, destination: Path) -> None:
    if not source.is_dir():
        raise SessionError(f"adapter state directory is missing: {source}")
    _validate_internal_symlinks(source)
    _private_dir(destination.parent)
    temporary = Path(tempfile.mkdtemp(prefix=f".{destination.name}.", dir=destination.parent))
    try:
        shutil.copytree(source, temporary, dirs_exist_ok=True, symlinks=True)
        _secure_tree(temporary)
        for root, _directories, files in os.walk(temporary, followlinks=False):
            for filename in files:
                candidate = Path(root) / filename
                if candidate.is_symlink():
                    continue
                descriptor = os.open(candidate, os.O_RDONLY)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
            _fsync_directory(Path(root))
        if destination.exists():
            raise SessionError(f"adapter generation already exists: {destination}")
        os.replace(temporary, destination)
        _fsync_directory(destination.parent)
    except BaseException:
        shutil.rmtree(temporary, ignore_errors=True)
        raise


def _parent_pid(pid: int) -> int | None:
    try:
        for line in Path(f"/proc/{pid}/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("PPid:"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


def _is_process_descendant(child: int, ancestor: int) -> bool:
    seen: set[int] = set()
    current = child
    while current > 1 and current not in seen:
        if current == ancestor:
            return True
        seen.add(current)
        parent = _parent_pid(current)
        if parent is None:
            return False
        current = parent
    return False


def enrich_terminal_ownership(
    record: dict[str, Any], windows: Sequence[Mapping[str, Any]], source: Path
) -> None:
    try:
        metadata = read_json(source / "session.json")
    except (FileNotFoundError, SessionError):
        return
    clients = [
        int(client["pid"])
        for client in metadata.get("managed_clients") or []
        if client.get("pid")
    ]
    sway_pids = []
    for entry in windows:
        pid = entry.get("pid")
        if pid and any(_is_process_descendant(client_pid, int(pid)) for client_pid in clients):
            sway_pids.append(int(pid))
    record.setdefault("result", {})["managed_sway_pids"] = sorted(set(sway_pids))


def bind_adapter_generation(
    record: dict[str, Any], snapshot_id: str, windows: Sequence[Mapping[str, Any]]
) -> None:
    """Bind mutable adapter `latest` state to this core snapshot generation."""
    if not adapter_is_active(record):
        return
    name = str(record.get("name"))
    result = record.get("result") or {}
    generation = adapter_generation_dir(snapshot_id)
    if name == "browser":
        snapshot = result.get("snapshot_id")
        if not snapshot:
            raise SessionError("browser adapter saved state without a snapshot_id")
        record["binding"] = {"snapshot_id": str(snapshot)}
    elif name == "terminal":
        source = STATE_DIR / "terminal"
        if not result.get("managed_sway_pids"):
            enrich_terminal_ownership(record, windows, source)
        if result.get("generation") is None:
            raise SessionError("terminal adapter saved state without a generation")
        record["binding"] = {"generation": int(result["generation"])}
    elif name == "overlay":
        source = STATE_DIR / "overlay"
        xdg_root = generation / "overlay-xdg"
        destination = xdg_root / "wifi-popup" / "overlay"
        _copy_private_generation(source, destination)
        record["binding"] = {"xdg_state_home": str(xdg_root)}


def adapter_is_active(record: Mapping[str, Any]) -> bool:
    result = record.get("result") or {}
    name = record.get("name")
    if result.get("saved") is False and int(result.get("managed_window_count", 0) or 0) <= 0:
        return False
    if name == "terminal":
        return bool(result.get("saved")) or int(result.get("managed_window_count", 0) or 0) > 0
    return True


def assign_adapter_ownership(
    windows: list[dict[str, Any]], adapters: Sequence[Mapping[str, Any]]
) -> None:
    owners: list[tuple[str, set[int]]] = []
    for record in adapters:
        if not adapter_is_active(record):
            continue
        result = record.get("result") or {}
        name = str(record.get("name"))
        field = "managed_browser_pids" if name == "browser" else "managed_sway_pids"
        pids = {
            int(value)
            for value in result.get(field, [])
            if isinstance(value, int) or str(value).isdigit()
        }
        if not pids:
            continue
        if name == "browser":
            quotas: dict[int, int] = {}
            for value in result.get("managed_browser_window_counts") or []:
                if not isinstance(value, Mapping):
                    continue
                raw_pid, raw_windows = value.get("pid"), value.get("windows")
                if str(raw_pid or "").isdigit() and str(raw_windows or "0").isdigit():
                    quotas[int(raw_pid)] = max(0, int(raw_windows))
            # Older brokers did not return per-PID counts. A single connected
            # browser is unambiguous, and this compatibility path also keeps a
            # pending snapshot made just before an extension upgrade correct.
            if not quotas and len(pids) == 1 and str(result.get("windows", "")).isdigit():
                quotas[next(iter(pids))] = max(0, int(result["windows"]))
            preferred_ids = {
                str(value).casefold() for value in result.get("managed_app_ids") or []
            }
            for pid in pids:
                candidates = [
                    entry
                    for entry in windows
                    if entry.get("pid") and int(entry["pid"]) == pid
                    and not entry.get("managed_by")
                ]
                candidates.sort(
                    key=lambda entry: str(entry.get("identity") or "").casefold()
                    not in preferred_ids
                )
                quota = quotas.get(pid, len(candidates))
                for entry in candidates[:quota]:
                    entry["managed_by"] = name
            continue
        owners.append((name, pids))
    for entry in windows:
        pid = entry.get("pid")
        for name, managed_pids in owners:
            if pid and int(pid) in managed_pids:
                entry["managed_by"] = name
                break


def make_snapshot(
    *,
    snapshot_id: str,
    reason: str,
    client: SwayClient,
    adapters: Sequence[Mapping[str, Any]],
    proc_reader: Callable[[int], dict[str, Any]] = process_metadata,
    adapter_runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, Any]:
    update_status("save", "capture", "Capturing Sway tree", snapshot_id=snapshot_id)
    tree = client.get_json("get_tree")
    outputs = client.get_json("get_outputs")
    sway_workspaces = client.get_json("get_workspaces")
    windows, workspaces = collect_session_tree(tree, proc_reader)
    layouts = workspace_layouts(tree, snapshot_id)

    adapter_records: list[dict[str, Any]] = []
    for index, adapter in enumerate(adapters, start=1):
        update_status(
            "save",
            "adapter",
            f"Saving {adapter['name']} state",
            snapshot_id=snapshot_id,
            current=index,
            total=len(adapters),
        )
        record = run_adapter(adapter, "save", runner=adapter_runner)
        bind_adapter_generation(record, snapshot_id, windows)
        adapter_records.append(record)
    assign_adapter_ownership(windows, adapter_records)
    return {
        "schema": SCHEMA_NAME,
        "version": SCHEMA_VERSION,
        "snapshot_id": snapshot_id,
        "saved_at": utc_now(),
        "reason": reason,
        "sway": {
            "tree": tree,
            "outputs": outputs,
            "workspaces": sway_workspaces,
            "focused": focused_context(tree),
        },
        "workspaces": workspaces,
        "layouts": layouts,
        "windows": windows,
        "adapters": adapter_records,
        "summary": {
            "window_count": len(windows),
            "launchable_window_count": sum(
                entry.get("restore_policy") == "launch" for entry in windows
            ),
            "workspace_count": len(workspaces),
            "output_count": len(outputs),
        },
    }


def save_session(
    reason: str = "manual",
    *,
    client: SwayClient | None = None,
    adapter_specs: Sequence[str] = (),
    proc_reader: Callable[[int], dict[str, Any]] = process_metadata,
    adapter_runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[int, dict[str, Any]]:
    client = client or SwayClient()
    started = utc_now()
    candidate_id = str(uuid.uuid4())
    try:
        adapters = discover_adapters(adapter_specs)
        with StateLock():
            snapshot = make_snapshot(
                snapshot_id=candidate_id,
                reason=reason,
                client=client,
                adapters=adapters,
                proc_reader=proc_reader,
                adapter_runner=adapter_runner,
            )
            update_status(
                "save",
                "commit",
                "Committing private session snapshot",
                snapshot_id=snapshot["snapshot_id"],
            )
            atomic_json(SESSION_FILE, snapshot)
            report = {
                "schema": REPORT_SCHEMA,
                "version": 1,
                "operation": "save",
                "success": True,
                "started_at": started,
                "finished_at": utc_now(),
                "snapshot_id": snapshot["snapshot_id"],
                "snapshot_path": str(SESSION_FILE),
                "snapshot_preserved": True,
                "summary": snapshot["summary"],
                "adapters": snapshot["adapters"],
                "errors": [],
            }
            atomic_json(REPORT_FILE, report)
            update_status(
                "save",
                "complete",
                f"Saved {len(snapshot['windows'])} windows",
                snapshot_id=snapshot["snapshot_id"],
                success=True,
            )
        return 0, report
    except (OSError, SessionError, subprocess.SubprocessError) as exc:
        shutil.rmtree(adapter_generation_dir(candidate_id), ignore_errors=True)
        report = {
            "schema": REPORT_SCHEMA,
            "version": 1,
            "operation": "save",
            "success": False,
            "started_at": started,
            "finished_at": utc_now(),
            "snapshot_path": str(SESSION_FILE),
            "snapshot_preserved": SESSION_FILE.exists(),
            "errors": [str(exc)],
        }
        try:
            atomic_json(REPORT_FILE, report)
            update_status("save", "failed", "Session save failed", success=False, error=str(exc))
        except OSError:
            pass
        return 1, report


class WindowEventStream:
    """Queue Sway window events so launches are matched without fixed sleeps."""

    def __init__(self, popen: Callable[..., subprocess.Popen[str]] = subprocess.Popen):
        self.popen = popen
        self.process: subprocess.Popen[str] | None = None
        self.events: queue.Queue[dict[str, Any]] = queue.Queue()
        self.deferred: list[dict[str, Any]] = []
        self.thread: threading.Thread | None = None

    def __enter__(self) -> "WindowEventStream":
        try:
            self.process = self.popen(
                ["swaymsg", "-m", "-t", "subscribe", '["window"]'],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
        except OSError:
            self.process = None
            return self
        self.thread = threading.Thread(target=self._reader, daemon=True)
        self.thread.start()
        return self

    def _reader(self) -> None:
        assert self.process is not None
        if self.process.stdout is None:
            return
        for line in self.process.stdout:
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if (
                isinstance(value, dict)
                and value.get("change") == "new"
                and value.get("container")
            ):
                self.events.put(value)

    def wait_for(
        self,
        entry: Mapping[str, Any],
        claimed: set[Any],
        timeout: float,
    ) -> Mapping[str, Any] | None:
        for index, event in enumerate(list(self.deferred)):
            container = event.get("container") or {}
            if container.get("id") not in claimed and identity_matches(entry, container):
                self.deferred.pop(index)
                return container
        deadline = time.monotonic() + max(timeout, 0)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            try:
                event = self.events.get(timeout=remaining)
            except queue.Empty:
                return None
            container = event.get("container") or {}
            node_id = container.get("id")
            if node_id not in claimed and identity_matches(entry, container):
                return container
            self.deferred.append(event)

    def __exit__(self, *_exc: object) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.process.kill()


def identity_match_score(entry: Mapping[str, Any], node: Mapping[str, Any]) -> int:
    """Score a candidate using stable attributes; -1 means incompatible."""
    score = 0
    expected_app = entry.get("app_id")
    actual_app = node.get("app_id")
    if expected_app and actual_app:
        if str(expected_app).casefold() != str(actual_app).casefold():
            return -1
        score += 100
    elif expected_app or actual_app:
        return -1
    expected = entry.get("window_properties") or {}
    actual = node.get("window_properties") or {}
    compared = False
    for key in ("class", "instance", "window_role"):
        if expected.get(key):
            compared = True
            if str(expected[key]).casefold() != str(actual.get(key, "")).casefold():
                return -1
            score += 25
    if compared:
        score += 25
    if score == 0:
        expected_identity = entry.get("identity")
        if not (
            expected_identity
            and app_identity(node)
            and str(expected_identity).casefold() == str(app_identity(node)).casefold()
        ):
            return -1
        score += 50
    if entry.get("name") and node.get("name"):
        if str(entry["name"]) == str(node["name"]):
            score += 60
        elif str(entry["name"]).casefold() == str(node["name"]).casefold():
            score += 40
    if entry.get("pid") and node.get("pid") and int(entry["pid"]) == int(node["pid"]):
        # Particularly useful on retry within the same login session.
        score += 80
    expected_process = entry.get("process") or {}
    expected_exe = os.path.basename(str(expected_process.get("exe") or ""))
    if expected_exe and node.get("pid"):
        try:
            actual_exe = os.path.basename(os.readlink(f"/proc/{int(node['pid'])}/exe"))
        except OSError:
            actual_exe = ""
        if actual_exe == expected_exe:
            score += 15
    return score


def identity_matches(entry: Mapping[str, Any], node: Mapping[str, Any]) -> bool:
    return identity_match_score(entry, node) >= 0


def node_workspace_names(tree: Mapping[str, Any]) -> dict[Any, str]:
    result: dict[Any, str] = {}

    def walk(node: Mapping[str, Any], workspace: str | None) -> None:
        if node.get("type") == "workspace":
            workspace = str(node.get("name", ""))
        if node.get("id") is not None and workspace is not None:
            result[node.get("id")] = workspace
        for child in list(node.get("nodes") or []) + list(node.get("floating_nodes") or []):
            walk(child, workspace)

    walk(tree, None)
    return result


def find_unclaimed_window(
    entry: Mapping[str, Any], tree: Mapping[str, Any], claimed: set[Any]
) -> Mapping[str, Any] | None:
    workspaces = node_workspace_names(tree)
    expected_workspace = str((entry.get("workspace") or {}).get("name", ""))
    candidates: list[tuple[int, Mapping[str, Any]]] = []
    for node in leaf_windows(tree):
        if node.get("id") in claimed:
            continue
        score = identity_match_score(entry, node)
        if score < 0:
            continue
        if expected_workspace and workspaces.get(node.get("id")) == expected_workspace:
            score += 35
        candidates.append((score, node))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def launch_command(entry: Mapping[str, Any]) -> str | None:
    process = entry.get("process") or {}
    command = process.get("cmdline") or []
    if not command:
        return None
    identity = str(entry.get("identity") or "")
    chrome_app = re.fullmatch(r"chrome-([a-p]{32})-(.+)", identity, re.IGNORECASE)
    if chrome_app:
        launcher = APP_DIR / "chromium_session" / "bin" / "chromium-with-session"
        if launcher.is_file():
            preserved = [
                str(argument)
                for argument in command[1:]
                if str(argument).startswith(("--user-data-dir=", "--profile-directory="))
            ]
            if not any(value.startswith("--profile-directory=") for value in preserved):
                profile = chrome_app.group(2)
                if profile.startswith("Profile_"):
                    profile = profile.replace("_", " ")
                preserved.append(f"--profile-directory={profile}")
            invocation = [str(launcher), *preserved, f"--app-id={chrome_app.group(1)}"]
            return " ".join(shlex.quote(value) for value in invocation)
    invocation = " ".join(shlex.quote(str(argument)) for argument in command)
    cwd = process.get("cwd")
    if cwd and os.path.isdir(cwd):
        return f"cd {shlex.quote(cwd)} && exec {invocation}"
    # The caller prepends Sway's `exec` command. Returning another leading
    # `exec` would produce `exec exec app`; with a cwd it would be `exec cd`.
    return invocation


def launch_key(entry: Mapping[str, Any]) -> tuple[str, str]:
    identity = str(entry.get("identity") or "").casefold()
    command = (entry.get("process") or {}).get("cmdline") or []
    executable = os.path.basename(str(command[0])) if command else ""
    executable = executable.casefold()
    if executable in SINGLETON_APP_IDS:
        return "singleton-executable", executable
    if identity in SINGLETON_APP_IDS:
        return "singleton-identity", identity
    return identity, executable


def is_singleton(entry: Mapping[str, Any]) -> bool:
    category, _value = launch_key(entry)
    return category.startswith("singleton-")


def write_layout_file(snapshot_id: str, index: int, layout: Mapping[str, Any]) -> Path:
    layout_dir = STATE_DIR / "layouts"
    _private_dir(layout_dir)
    token = re.sub(r"[^a-zA-Z0-9]", "", snapshot_id)[:16]
    path = layout_dir / f"{token}-{index}.json"
    atomic_json(path, layout)
    return path


def restore_output_metadata(client: SwayClient, saved_outputs: Sequence[Mapping[str, Any]]) -> list[str]:
    warnings: list[str] = []
    try:
        current = client.get_json("get_outputs")
    except SessionError as exc:
        return [str(exc)]
    current_names = {entry.get("name") for entry in current if entry.get("active")}
    for output in saved_outputs:
        name = output.get("name")
        if not name or name == "__i3":
            continue
        if output.get("active") is False:
            continue
        if name not in current_names:
            warnings.append(f"saved output {name} is not currently active")
            continue
        rect = output.get("rect") or {}
        parts = [f"output {sway_quote(name)}"]
        mode = output.get("current_mode") or {}
        if mode.get("width") and mode.get("height"):
            mode_text = f"{int(mode['width'])}x{int(mode['height'])}"
            if mode.get("refresh"):
                mode_text += f"@{float(mode['refresh']) / 1000:g}Hz"
            parts.append(f"mode {mode_text}")
        if "x" in rect and "y" in rect:
            parts.append(f"pos {int(rect['x'])} {int(rect['y'])}")
        if output.get("scale"):
            parts.append(f"scale {float(output['scale']):g}")
        transform = output.get("transform")
        if transform:
            parts.append(f"transform {transform}")
        try:
            client.command(" ".join(parts))
        except SessionError as exc:
            warnings.append(str(exc))
    return warnings


def _append_layout_unsupported(exc: SessionError) -> bool:
    message = str(exc).casefold()
    return any(
        token in message
        for token in (
            "unknown/invalid command",
            "unknown command",
            "invalid command",
            "expected one of",
            "append_layout",
        )
    )


def install_layouts(
    client: SwayClient, snapshot: Mapping[str, Any], report: dict[str, Any]
) -> bool:
    """Try i3-style placeholders, returning False on Sway's IPC fallback.

    Upstream Sway 1.12 does not implement i3's ``append_layout`` command.
    Keeping the saved layout JSON is still useful for future compositors and
    for diagnostics, but an unsupported command must never abort the restore.
    The caller reconstructs workspace placement, split direction, layout mode,
    and percentages incrementally when this returns False.
    """
    layouts = snapshot.get("layouts") or []
    if not layouts:
        report["layout_backend"] = "none"
        return False
    # Complete the Sway-supported workspace/output pass before probing the
    # unsupported i3 command. Otherwise the first rejection strands every
    # later workspace on the wrong output.
    for saved in layouts:
        workspace = saved.get("workspace") or {}
        if internal_workspace(workspace):
            continue
        client.command(workspace_command(workspace))
        output = workspace.get("output")
        if output:
            try:
                client.command(f"move workspace to output {sway_quote(output)}")
            except SessionError as exc:
                report["warnings"].append(str(exc))
    for index, saved in enumerate(layouts):
        workspace = saved.get("workspace") or {}
        if internal_workspace(workspace):
            continue
        client.command(workspace_command(workspace))
        path = write_layout_file(str(snapshot["snapshot_id"]), index, saved["layout"])
        try:
            try:
                client.command(f"append_layout {sway_quote(path)}")
            except SessionError as exc:
                if _append_layout_unsupported(exc):
                    report["layout_backend"] = "sway-ipc-fallback"
                    report["warnings"].append(
                        "This Sway build does not support append_layout; "
                        "restoring workspace/output placement, split direction, "
                        "layout mode, floating geometry, and percentages via IPC. "
                        "Arbitrarily nested containers cannot be recreated exactly."
                    )
                    return False
                raise
        finally:
            try:
                path.unlink()
            except OSError:
                pass
    report["layout_backend"] = "append-layout"
    return True


def saved_parent_layout(entry: Mapping[str, Any]) -> str | None:
    for parent in reversed(entry.get("tree_path") or []):
        layout = parent.get("layout")
        if layout in ("splith", "splitv", "tabbed", "stacked", "stacking"):
            return "stacking" if layout == "stacked" else str(layout)
    workspace = entry.get("workspace") or {}
    layout = workspace.get("layout")
    return "stacking" if layout == "stacked" else layout


def prepare_fallback_slot(client: SwayClient, entry: Mapping[str, Any]) -> None:
    """Focus the target workspace before matching or launching its window."""
    workspace = entry.get("workspace") or {}
    client.command(workspace_command(workspace))


def finalize_fallback_layouts(
    client: SwayClient, workspaces: Sequence[Mapping[str, Any]], report: dict[str, Any]
) -> None:
    """Restore each workspace's visible root layout after all moves."""
    seen: set[tuple[Any, Any]] = set()
    for workspace in workspaces:
        key = (workspace.get("num"), workspace.get("name"))
        if key in seen:
            continue
        seen.add(key)
        layout = workspace.get("layout")
        if layout == "stacked":
            layout = "stacking"
        if layout not in ("splith", "splitv", "tabbed", "stacking"):
            continue
        try:
            client.command(workspace_command(workspace))
            if layout in ("splith", "splitv"):
                client.command(layout)
            else:
                client.command(f"layout {layout}")
        except SessionError as exc:
            report["warnings"].append(str(exc))


def apply_window_metadata(
    client: SwayClient,
    entry: Mapping[str, Any],
    node: Mapping[str, Any],
    *,
    move_to_workspace: bool = False,
    apply_percent: bool = True,
) -> list[str]:
    errors: list[str] = []
    node_id = node.get("id")
    if node_id is None:
        return ["matched window has no Sway container id"]
    criteria = f"[con_id={node_id}]"
    commands: list[str] = []
    if move_to_workspace and entry.get("workspace"):
        workspace = entry["workspace"]
        number = workspace.get("num", -1)
        if isinstance(number, int) and number >= 0:
            commands.append(f"move container to workspace number {number}")
        elif workspace.get("name"):
            commands.append(
                f"move container to workspace {sway_quote(workspace['name'])}"
            )
    if entry.get("floating"):
        commands.append("floating enable")
        rect = entry.get("rect") or {}
        width, height = rect.get("width", 0), rect.get("height", 0)
        if width and height:
            commands.append(f"resize set width {int(width)} px height {int(height)} px")
        if "x" in rect and "y" in rect:
            # Sway tree rectangles are global-output coordinates.
            commands.append(
                f"move absolute position {int(rect['x'])} px {int(rect['y'])} px"
            )
    elif node.get("floating") in ("auto_on", "user_on"):
        commands.append("floating disable")
    fullscreen = int(entry.get("fullscreen_mode", 0) or 0)
    if fullscreen == 2:
        commands.append("fullscreen enable global")
    elif fullscreen == 1:
        commands.append("fullscreen enable")
    if entry.get("sticky"):
        commands.append("sticky enable")
    percent = entry.get("percent")
    parent_layout = saved_parent_layout(entry)
    if apply_percent and percent and 0 < float(percent) <= 1:
        dimension = "height" if parent_layout == "splitv" else "width"
        commands.append(f"resize set {dimension} {float(percent) * 100:.4g} ppt")
    border = entry.get("border")
    width = entry.get("current_border_width")
    if border in ("normal", "pixel", "csd", "none"):
        suffix = f" {int(width)}" if width is not None and border in ("normal", "pixel") else ""
        commands.append(f"border {border}{suffix}")
    for mark in entry.get("marks") or []:
        if not str(mark).startswith(INTERNAL_MARK_PREFIX):
            commands.append(f"mark --add {sway_quote(mark)}")
    scratchpad_state = entry.get("scratchpad_state")
    if scratchpad_state and scratchpad_state != "none":
        commands.append("move scratchpad")
        workspace = entry.get("workspace") or {}
        if workspace.get("name") != "__i3_scratch" and workspace.get("visible"):
            commands.append("scratchpad show")
    if move_to_workspace and (not scratchpad_state or scratchpad_state == "none"):
        # Prime this restored container as the insertion point for the next
        # window. Doing this after it exists avoids `splitv` on an empty
        # workspace, which Sway rejects.
        commands.append("focus")
        parent_layout = saved_parent_layout(entry)
        if parent_layout in ("splith", "splitv"):
            commands.append(parent_layout)
        elif parent_layout in ("tabbed", "stacking"):
            commands.append(f"layout {parent_layout}")
    for command in commands:
        try:
            client.command(f"{criteria} {command}")
        except SessionError as exc:
            errors.append(str(exc))
    return errors


def apply_window_percentage(
    client: SwayClient, entry: Mapping[str, Any], node: Mapping[str, Any]
) -> list[str]:
    """Size a tiled leaf only after all of its siblings have been mapped."""
    if entry.get("floating"):
        return []
    percent = entry.get("percent")
    node_id = node.get("id")
    if not percent or not node_id or not 0 < float(percent) <= 1:
        return []
    dimension = "height" if saved_parent_layout(entry) == "splitv" else "width"
    try:
        client.command(
            f"[con_id={node_id}] resize set {dimension} {float(percent) * 100:.4g} ppt"
        )
    except SessionError as exc:
        return [str(exc)]
    return []


def cleanup_internal_placeholders(client: SwayClient) -> None:
    try:
        tree = client.get_json("get_tree")
    except SessionError:
        return
    for node in iter_nodes(tree):
        marks = [
            mark
            for mark in node.get("marks") or []
            if str(mark).startswith(INTERNAL_MARK_PREFIX)
        ]
        for mark in marks:
            try:
                if not node.get("pid") and not node.get("app_id") and not node.get("window"):
                    client.command(f"[con_id={node.get('id')}] kill")
                    break
                client.command(f"[con_id={node.get('id')}] unmark {sway_quote(mark)}")
            except SessionError:
                pass


def validate_snapshot(snapshot: Mapping[str, Any]) -> None:
    if snapshot.get("schema") != SCHEMA_NAME:
        raise SessionError("session snapshot has an unknown schema")
    if snapshot.get("version") != SCHEMA_VERSION:
        raise SessionError(
            f"session snapshot version {snapshot.get('version')!r} is unsupported; "
            f"expected {SCHEMA_VERSION}"
        )
    if not snapshot.get("snapshot_id") or not isinstance(snapshot.get("windows"), list):
        raise SessionError("session snapshot is incomplete")


def _saved_adapter_specs(snapshot: Mapping[str, Any]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    current = {entry["name"]: entry for entry in discover_adapters(())}
    for saved in snapshot.get("adapters") or []:
        if not adapter_is_active(saved):
            continue
        name = str(saved.get("name"))
        selected = current.get(name) or {
            "name": name,
            "path": saved.get("path"),
            "phase": saved.get("phase", "normal"),
            "required": True,
        }
        selected = dict(selected)
        selected["saved_result"] = saved.get("result") or {}
        selected["binding"] = saved.get("binding") or {}
        selected["required"] = True
        records.append(selected)
    return records


def restore_session(
    *,
    client: SwayClient | None = None,
    adapter_runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    window_timeout: float = DEFAULT_WINDOW_TIMEOUT,
) -> tuple[int, dict[str, Any]]:
    client = client or SwayClient()
    started = utc_now()
    if not SESSION_FILE.exists():
        report = {
            "schema": REPORT_SCHEMA,
            "version": 1,
            "operation": "restore",
            "success": True,
            "noop": True,
            "started_at": started,
            "finished_at": utc_now(),
            "snapshot_preserved": False,
            "errors": [],
        }
        return 0, report

    snapshot_id: str | None = None
    report: dict[str, Any] = {
        "schema": REPORT_SCHEMA,
        "version": 1,
        "operation": "restore",
        "success": False,
        "started_at": started,
        "snapshot_path": str(SESSION_FILE),
        "snapshot_preserved": True,
        "windows": [],
        "adapters": [],
        "warnings": [],
        "errors": [],
    }
    try:
        with StateLock():
            snapshot = read_json(SESSION_FILE)
            validate_snapshot(snapshot)
            snapshot_id = str(snapshot["snapshot_id"])
            report["snapshot_id"] = snapshot_id
            journal = load_restore_journal(snapshot_id)
            completed_adapters = {
                str(value) for value in journal.get("completed_adapters") or []
            }
            report["retry_journal"] = {
                "path": str(RESTORE_JOURNAL_FILE),
                "resumed_adapters": [],
            }
            update_status("restore", "prepare", "Preparing Sway reconstruction", snapshot_id=snapshot_id)

            adapters = _saved_adapter_specs(snapshot)
            early = [entry for entry in adapters if entry.get("phase") == "early"]
            normal = [entry for entry in adapters if entry.get("phase") != "early"]
            restored_adapters: set[str] = set()
            adapter_errors: list[str] = []

            # The visual overlay must appear before layout/app work begins.
            for adapter in early:
                update_status(
                    "restore", "adapter", f"Restoring {adapter['name']} state", snapshot_id=snapshot_id
                )
                try:
                    result = run_adapter(adapter, "restore", runner=adapter_runner)
                except SessionError as exc:
                    adapter_errors.append(str(exc))
                    report["adapters"].append(
                        {**dict(adapter), "action": "restore", "success": False, "error": str(exc)}
                    )
                else:
                    result["success"] = True
                    report["adapters"].append(result)
                    restored_adapters.add(str(adapter["name"]))

            report["warnings"].extend(
                restore_output_metadata(client, snapshot.get("sway", {}).get("outputs", []))
            )
            update_status("restore", "layout", "Installing saved workspace layouts", snapshot_id=snapshot_id)
            placeholders_installed = install_layouts(client, snapshot, report)

            # Subscribe before adapters launch graphical clients so none of
            # their Sway events can race past the core.
            with client.event_stream() as events:
                for adapter in normal:
                    adapter_name = str(adapter["name"])
                    if adapter_name in completed_adapters:
                        restored_adapters.add(adapter_name)
                        report["retry_journal"]["resumed_adapters"].append(adapter_name)
                        report["adapters"].append(
                            {
                                **dict(adapter),
                                "action": "restore",
                                "success": True,
                                "resumed": True,
                                "note": "adapter already completed in this Sway instance",
                            }
                        )
                        continue
                    update_status(
                        "restore", "adapter", f"Restoring {adapter['name']} state", snapshot_id=snapshot_id
                    )
                    try:
                        result = run_adapter(adapter, "restore", runner=adapter_runner)
                    except SessionError as exc:
                        adapter_errors.append(str(exc))
                        report["adapters"].append(
                            {
                                **dict(adapter),
                                "action": "restore",
                                "success": False,
                                "error": str(exc),
                            }
                        )
                    else:
                        result["success"] = True
                        report["adapters"].append(result)
                        restored_adapters.add(adapter_name)
                        record_completed_adapter(journal, adapter_name)
                        completed_adapters.add(adapter_name)

                claimed: set[Any] = set()
                launched_singletons: set[tuple[str, str]] = set()
                matched_windows: list[
                    tuple[Mapping[str, Any], Mapping[str, Any], dict[str, Any]]
                ] = []
                windows = snapshot.get("windows") or []
                for index, entry in enumerate(windows, start=1):
                    update_status(
                        "restore",
                        "windows",
                        f"Restoring {entry.get('identity') or entry.get('name') or 'window'}",
                        snapshot_id=snapshot_id,
                        current=index,
                        total=len(windows),
                    )
                    outcome: dict[str, Any] = {
                        "saved_node_id": entry.get("node_id"),
                        "identity": entry.get("identity"),
                        "success": True,
                    }
                    if entry.get("restore_policy") == "skip":
                        outcome["status"] = "desktop-component-skipped"
                        report["windows"].append(outcome)
                        continue

                    if not placeholders_installed:
                        prepare_fallback_slot(client, entry)

                    owner = entry.get("managed_by")
                    current_tree = client.get_json("get_tree")
                    matched = find_unclaimed_window(entry, current_tree, claimed)
                    if matched:
                        outcome["status"] = "matched-existing"
                    elif owner and owner in restored_adapters:
                        # Adapter processes may return before the Wayland client
                        # maps. Consume its already queued event, then verify.
                        matched = events.wait_for(entry, claimed, window_timeout)
                        if not matched:
                            current_tree = client.get_json("get_tree")
                            matched = find_unclaimed_window(entry, current_tree, claimed)
                        if matched:
                            outcome["status"] = f"restored-by-{owner}"
                        else:
                            outcome.update(
                                success=False,
                                status=f"{owner}-window-not-observed",
                                error=f"{owner} adapter did not recreate this window",
                            )
                    else:
                        key = launch_key(entry)
                        if is_singleton(entry) and key in launched_singletons:
                            # Never blindly run a singleton once per saved
                            # window. It is responsible for reopening the rest.
                            matched = events.wait_for(entry, claimed, min(window_timeout, 2.0))
                            if not matched:
                                current_tree = client.get_json("get_tree")
                                matched = find_unclaimed_window(entry, current_tree, claimed)
                            if matched:
                                outcome["status"] = "matched-singleton-window"
                            else:
                                outcome["status"] = "deduplicated-singleton"
                                outcome["note"] = "one launch was issued for this singleton application"
                        else:
                            command = launch_command(entry)
                            if not command:
                                outcome.update(
                                    success=False,
                                    status="not-launchable",
                                    error="saved process command line is unavailable",
                                )
                            else:
                                client.command("exec " + command)
                                if is_singleton(entry):
                                    launched_singletons.add(key)
                                matched = events.wait_for(entry, claimed, window_timeout)
                                if not matched:
                                    current_tree = client.get_json("get_tree")
                                    matched = find_unclaimed_window(entry, current_tree, claimed)
                                if matched:
                                    outcome["status"] = "launched-and-matched"
                                else:
                                    outcome.update(
                                        success=False,
                                        status="launch-not-observed",
                                        error="no matching Sway window event arrived before timeout",
                                    )
                    if matched:
                        claimed.add(matched.get("id"))
                        outcome["restored_node_id"] = matched.get("id")
                        metadata_errors = apply_window_metadata(
                            client,
                            entry,
                            matched,
                            move_to_workspace=not placeholders_installed,
                            apply_percent=False,
                        )
                        matched_windows.append((entry, matched, outcome))
                        if metadata_errors:
                            outcome["metadata_errors"] = metadata_errors
                            outcome["success"] = False
                    report["windows"].append(outcome)

            if placeholders_installed:
                cleanup_internal_placeholders(client)
            else:
                finalize_fallback_layouts(client, snapshot.get("workspaces") or [], report)

            # Percent sizes only become stable once every sibling and final
            # workspace layout exists. Applying them during launch causes each
            # later mapping to perturb the earlier geometry.
            for entry, matched, outcome in matched_windows:
                sizing_errors = apply_window_percentage(client, entry, matched)
                if sizing_errors:
                    outcome.setdefault("metadata_errors", []).extend(sizing_errors)
                    outcome["success"] = False

            # Put keyboard focus back only after all fullscreen/floating and
            # deferred sizing state has settled.
            focused_entry = next((entry for entry in windows if entry.get("focused")), None)
            if focused_entry:
                restored = next(
                    (
                        entry
                        for entry in report["windows"]
                        if entry.get("saved_node_id") == focused_entry.get("node_id")
                        and entry.get("restored_node_id")
                    ),
                    None,
                )
                if restored:
                    client.command(f"[con_id={restored['restored_node_id']}] focus")
                elif focused_entry.get("workspace"):
                    client.command(workspace_command(focused_entry["workspace"]))
            failed_windows = [entry for entry in report["windows"] if not entry.get("success")]
            if failed_windows or adapter_errors:
                details = []
                if failed_windows:
                    details.append(
                        f"{len(failed_windows)} window(s) could not be fully reconstructed"
                    )
                if adapter_errors:
                    details.append(f"{len(adapter_errors)} application adapter(s) failed")
                raise SessionError("; ".join(details))

            os.replace(SESSION_FILE, LAST_SESSION_FILE)
            os.chmod(LAST_SESSION_FILE, 0o600)
            _fsync_directory(STATE_DIR)
            clear_restore_journal()
            report.update(
                success=True,
                finished_at=utc_now(),
                snapshot_preserved=False,
                archived_snapshot_path=str(LAST_SESSION_FILE),
            )
            atomic_json(REPORT_FILE, report)
            update_status(
                "restore",
                "complete",
                f"Restored {len(report['windows'])} windows",
                snapshot_id=snapshot_id,
                success=True,
            )
        return 0, report
    except (OSError, SessionError, subprocess.SubprocessError) as exc:
        report["success"] = False
        report["finished_at"] = utc_now()
        report["snapshot_preserved"] = SESSION_FILE.exists()
        report["errors"].append(str(exc))
        try:
            atomic_json(REPORT_FILE, report)
            update_status(
                "restore",
                "failed",
                "Session restore incomplete; snapshot retained",
                snapshot_id=snapshot_id,
                success=False,
                error=str(exc),
            )
        except OSError:
            pass
        return 1, report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    save = subparsers.add_parser("save", help="atomically snapshot the active session")
    save.add_argument("--reason", default="manual")
    save.add_argument(
        "--adapter",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help="add/override an application state adapter",
    )
    save.add_argument(
        "--then",
        nargs=argparse.REMAINDER,
        help="run this command only after a successful committed snapshot",
    )
    subparsers.add_parser("restore", help="reconstruct the pending snapshot")
    subparsers.add_parser("status", help="print the latest progress record as JSON")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "status":
        try:
            print(json.dumps(read_json(STATUS_FILE), indent=2, sort_keys=True))
            return 0
        except (FileNotFoundError, SessionError) as exc:
            print(f"sway-session: {exc}", file=sys.stderr)
            return 1
    if args.command == "save":
        code, report = save_session(args.reason, adapter_specs=args.adapter)
        if code == 0 and args.then:
            command = list(args.then)
            if command and command[0] == "--":
                command.pop(0)
            if not command:
                report["errors"] = ["--then requires a command"]
                return 2
            subprocess.Popen(command, start_new_session=True)
        print(json.dumps(report, sort_keys=True))
        return code
    code, report = restore_session()
    print(json.dumps(report, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
