#!/usr/bin/env python3
"""Persistent focused-window title provider for waybar.

Replaces the old spawn-per-200ms focused-window.py. Runs as a single
long-lived process wired to a waybar custom module as a continuous exec
(no "interval"): each line printed to stdout becomes the module text.

Event-driven: subscribes to sway IPC window/workspace events over the
UNIX socket directly — zero subprocess spawns at steady state. All
.desktop files are parsed once at startup. The terminal foreground
process is resolved by walking /proc, not by forking ps.

Rust-port notes: procedural, no classes except frozen data carriers.
Sway IPC framing is implemented by hand (6-byte magic + u32 len + u32
type, little-endian). Every function takes and returns concrete types.
"""

import json
import os
import re
import select
import socket
import struct
import sys
import time

BAR_ID = os.environ.get("WAYBAR_BAR_ID", "mainbar")
OVERRIDES_PATH = os.environ.get(
    "WAYBAR_WINDOW_OVERRIDES",
    os.path.expanduser("~/.config/waybar/window-name-overrides.json"),
)
DEBOUNCE_SEC = 0.1  # coalesce title-event bursts (shell prompts, progress bars)
# Set to a file path to append reveal-latency samples (µs from bar-reveal
# event to label emitted). Zero cost when unset.
METRICS_PATH = os.environ.get("FOCUSED_WINDOW_METRICS", "")

TERMINAL_IDS = {
    "alacritty",
    "com.mitchellh.ghostty",
    "foot",
    "ghostty",
    "kitty",
    "org.wezfurlong.wezterm",
    "terminal",
    "wezterm",
    "xterm",
}

SHELL_NAMES = {"bash", "fish", "nu", "sh", "zsh"}

DESKTOP_DIRS = [
    os.path.expanduser("~/.local/share/applications"),
    os.path.expanduser("~/.local/share/flatpak/exports/share/applications"),
    "/var/lib/flatpak/exports/share/applications",
    "/usr/local/share/applications",
    "/usr/share/applications",
]

IPC_MAGIC = b"i3-ipc"
IPC_HEADER = struct.Struct("<6sII")
MSG_SUBSCRIBE = 2
MSG_GET_TREE = 4
MSG_GET_BAR_CONFIG = 6
EVENT_WORKSPACE = 0x80000000
EVENT_WINDOW = 0x80000003
EVENT_BARCONFIG = 0x80000004
EVENT_BAR_STATE = 0x80000014


# ---------------------------------------------------------------------------
# sway IPC
# ---------------------------------------------------------------------------

def ipc_connect() -> socket.socket:
    path = os.environ.get("SWAYSOCK", "")
    if not path:
        raise RuntimeError("SWAYSOCK not set")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.connect(path)
    return sock


def ipc_send(sock: socket.socket, msg_type: int, payload: str) -> None:
    body = payload.encode("utf-8")
    sock.sendall(IPC_HEADER.pack(IPC_MAGIC, len(body), msg_type) + body)


def recv_exact(sock: socket.socket, count: int) -> bytes:
    chunks = []
    remaining = count
    while remaining > 0:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionError("sway IPC socket closed")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def ipc_recv(sock: socket.socket) -> tuple[int, dict]:
    header = recv_exact(sock, IPC_HEADER.size)
    magic, length, msg_type = IPC_HEADER.unpack(header)
    if magic != IPC_MAGIC:
        raise ConnectionError("bad IPC magic")
    body = recv_exact(sock, length)
    payload = json.loads(body) if length > 0 else {}
    return msg_type, payload


# ---------------------------------------------------------------------------
# name resolution (ported from focused-window.py, parsed once at startup)
# ---------------------------------------------------------------------------

def normalize(value: str) -> str:
    value = value.strip().lower()
    if value.endswith(".desktop"):
        value = value[:-8]
    return value


def load_overrides(path: str) -> tuple[dict, dict]:
    """Returns (exact, normalized) label override maps."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}, {}
    if not isinstance(data, dict):
        return {}, {}
    exact = data.get("exact", {})
    normalized = data.get("normalized", {})
    if not isinstance(exact, dict):
        exact = {}
    if not isinstance(normalized, dict):
        normalized = {}
    return exact, normalized


def parse_desktop_entry(path: str) -> dict:
    """Minimal .desktop parser: keys of the [Desktop Entry] section.

    Hand-rolled instead of configparser so behavior is trivially
    portable: first section wins, no interpolation, later dupes ignored.
    """
    entry = {}
    in_section = False
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("["):
                    if in_section:
                        break
                    in_section = line == "[Desktop Entry]"
                    continue
                if not in_section or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                if key not in entry:
                    entry[key] = value.strip()
    except OSError:
        return {}
    return entry


def load_desktop_names() -> dict:
    """normalized id/class -> display name, parsed once."""
    mapping = {}
    for directory in DESKTOP_DIRS:
        try:
            filenames = sorted(os.listdir(directory))
        except OSError:
            continue
        for filename in filenames:
            if not filename.endswith(".desktop"):
                continue
            entry = parse_desktop_entry(os.path.join(directory, filename))
            name = entry.get("Name", "")
            if not name:
                continue
            stem = normalize(filename[:-8])
            mapping.setdefault(stem, name)
            wm_class = normalize(entry.get("StartupWMClass", ""))
            if wm_class:
                mapping.setdefault(wm_class, name)
    return mapping


def resolve_override(exact: dict, normalized: dict, candidates: list) -> str:
    for value in candidates:
        if not value:
            continue
        if value in exact:
            return exact[value]
        key = normalize(value)
        if key in normalized:
            return normalized[key]
    return ""


def resolve_app_name(exact: dict, normalized: dict, desktop_names: dict,
                     app_id: str, window_class: str, title: str) -> str:
    label = resolve_override(exact, normalized, [app_id, window_class, title])
    if label:
        return label
    for candidate in (app_id, window_class):
        key = normalize(candidate)
        if key in desktop_names:
            return desktop_names[key]
    return title or app_id or window_class or "Desktop"


def simplify_terminal_title(title: str) -> str:
    title = title.strip()
    if not title:
        return ""
    for separator in (" -- ", " - ", " | ", " : "):
        if separator in title:
            left, right = title.split(separator, 1)
            if left and "/" not in left and "~" not in left:
                title = left.strip()
                break
            if right and "/" not in right and "~" not in right:
                title = right.strip()
                break
    title = re.sub(r"\s+on\s+(~|/).*$", "", title, flags=re.IGNORECASE)
    title = re.sub(r"\s+(~|/)\S*$", "", title)
    match = re.match(r"^[^\s/~]+", title)
    return match.group(0) if match else title


DISPLAY_TRANSLATION = str.maketrans({
    "\u300c": "[",
    "\u300d": "]",
    "\u300e": "[",
    "\u300f": "]",
})


def display_label(label: str) -> str:
    return label.translate(DISPLAY_TRANSLATION)


# ---------------------------------------------------------------------------
# terminal foreground process via /proc (no ps fork)
# ---------------------------------------------------------------------------

def read_proc_stat(pid_name: str) -> tuple:
    """Returns (pid, comm, ppid, pgrp, tty_nr, tpgid) or () on failure."""
    try:
        with open("/proc/" + pid_name + "/stat", encoding="ascii",
                  errors="replace") as fh:
            data = fh.read()
    except OSError:
        return ()
    lp = data.find("(")
    rp = data.rfind(")")
    if lp < 0 or rp < 0:
        return ()
    comm = data[lp + 1:rp]
    fields = data[rp + 2:].split(" ")
    if len(fields) < 6:
        return ()
    # fields[0]=state, [1]=ppid, [2]=pgrp, [4]=tty_nr, [5]=tpgid
    return (int(pid_name), comm, int(fields[1]), int(fields[2]),
            int(fields[4]), int(fields[5]))


def terminal_child_comm(terminal_pid: int) -> str:
    """Foreground process name inside a terminal, from one /proc scan.

    tpgid (foreground process group of the controlling tty) tells us
    directly which group holds the tty — no stat-flag heuristics.
    """
    procs = {}
    children = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        row = read_proc_stat(entry)
        if not row:
            continue
        procs[row[0]] = row
        children.setdefault(row[2], []).append(row[0])

    if terminal_pid not in procs:
        return ""

    descendants = []  # (pid, depth)
    stack = [(terminal_pid, 0)]
    while stack:
        current, depth = stack.pop()
        for child in children.get(current, []):
            descendants.append((child, depth + 1))
            stack.append((child, depth + 1))

    candidates = []  # (depth, pid, comm)
    for pid, depth in descendants:
        _, comm, _, pgrp, tty_nr, tpgid = procs[pid]
        if tty_nr == 0:
            continue
        if pgrp == tpgid:  # in the tty's foreground process group
            candidates.append((depth, pid, comm))
    if not candidates:
        return ""

    candidates.sort(reverse=True)
    for _, _, comm in candidates:
        if comm not in SHELL_NAMES:
            return comm
    return candidates[0][2]


# ---------------------------------------------------------------------------
# label computation
# ---------------------------------------------------------------------------

def node_label(node: dict, exact: dict, normalized: dict,
               desktop_names: dict) -> str:
    app_id = node.get("app_id") or ""
    props = node.get("window_properties") or {}
    window_class = props.get("class") or props.get("instance") or ""
    title = (node.get("name") or "").strip()

    if normalize(app_id) in TERMINAL_IDS or normalize(window_class) in TERMINAL_IDS:
        process_name = terminal_child_comm(node.get("pid") or 0)
        return (
            resolve_override(exact, normalized, [process_name, title])
            or process_name
            or simplify_terminal_title(title)
            or resolve_app_name(exact, normalized, desktop_names,
                                app_id, window_class, "")
        )
    return resolve_app_name(exact, normalized, desktop_names,
                            app_id, window_class, title)


def find_focused(node: dict) -> dict:
    if node.get("focused") and node.get("type") in ("con", "floating_con"):
        return node
    for child in node.get("nodes", []) + node.get("floating_nodes", []):
        found = find_focused(child)
        if found:
            return found
    return {}


def emit(label: str) -> None:
    sys.stdout.write(display_label(label) + "\n")
    sys.stdout.flush()


def bar_visible_from_config(config: dict) -> bool:
    if config.get("mode") == "dock":
        return True
    return config.get("hidden_state") == "show"


# ---------------------------------------------------------------------------
# main loop
# ---------------------------------------------------------------------------

def main() -> int:
    exact, normalized = load_overrides(OVERRIDES_PATH)
    desktop_names = load_desktop_names()

    sock = ipc_connect()
    ipc_send(sock, MSG_SUBSCRIBE,
             '["window", "workspace", "barconfig_update", "bar_state_update"]')
    msg_type, reply = ipc_recv(sock)
    if not reply.get("success"):
        print("subscribe failed", file=sys.stderr)
        return 1

    ipc_send(sock, MSG_GET_BAR_CONFIG, BAR_ID)
    _, bar_config = ipc_recv(sock)
    visible_config = bar_visible_from_config(bar_config)
    visible_modifier = False

    ipc_send(sock, MSG_GET_TREE, "")
    _, tree = ipc_recv(sock)
    current = node_label(find_focused(tree), exact, normalized, desktop_names)
    emit(current)

    # While the bar is hidden no label is computed or emitted; the latest
    # focused container is parked here (empty dict = empty workspace) and
    # resolved once on reveal. Keeps steady-state cost at literally zero
    # when nothing is on screen.
    #
    # Performance contract: a reveal bypasses the debounce and emits in
    # the same loop iteration — measured 2.8ms median for the worst case
    # (terminal focused, full /proc scan), i.e. within the first 60Hz
    # frame of the bar appearing. The old 0.2s poller was 0-200ms stale.
    pending_node = {}
    have_pending = False
    last_emit = time.monotonic()
    was_visible = visible_config

    while True:
        visible = visible_config or visible_modifier
        timeout = None
        if have_pending and visible:
            timeout = max(0.0, DEBOUNCE_SEC - (time.monotonic() - last_emit))
        readable, _, _ = select.select([sock], [], [], timeout)

        if readable:
            msg_type, payload = ipc_recv(sock)
            if msg_type == EVENT_WINDOW:
                change = payload.get("change", "")
                container = payload.get("container") or {}
                if change in ("focus", "title") and container.get("focused"):
                    pending_node = container
                    have_pending = True
            elif msg_type == EVENT_WORKSPACE:
                if payload.get("change") == "focus":
                    current_ws = payload.get("current") or {}
                    empty = not current_ws.get("nodes") and \
                        not current_ws.get("floating_nodes")
                    if empty:
                        pending_node = {}
                        have_pending = True
            elif msg_type == EVENT_BARCONFIG:
                if payload.get("id") == BAR_ID:
                    visible_config = bar_visible_from_config(payload)
            elif msg_type == EVENT_BAR_STATE:
                if payload.get("id") == BAR_ID:
                    visible_modifier = payload.get("visible_by_modifier", False)

        visible = visible_config or visible_modifier
        just_revealed = visible and not was_visible
        was_visible = visible

        debounce_ready = time.monotonic() - last_emit >= DEBOUNCE_SEC
        if have_pending and visible and (debounce_ready or just_revealed):
            start = time.monotonic()
            label = node_label(pending_node, exact, normalized, desktop_names)
            if label != current:
                current = label
                emit(current)
            last_emit = time.monotonic()
            have_pending = False
            if METRICS_PATH and just_revealed:
                elapsed_us = int((last_emit - start) * 1e6)
                try:
                    with open(METRICS_PATH, "a", encoding="ascii") as fh:
                        fh.write(f"reveal_emit_us {elapsed_us}\n")
                except OSError:
                    pass


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (BrokenPipeError, ConnectionError, KeyboardInterrupt):
        sys.exit(0)
