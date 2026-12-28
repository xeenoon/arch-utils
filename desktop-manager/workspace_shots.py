#!/usr/bin/env python3
"""Cached workspace previews for the $mod+Tab overview.

Sway only renders the visible workspace, so nothing can screenshot
workspace 3 while you are sitting on workspace 4 — those pixels do not
exist anywhere. The overview therefore shows *remembered* pixels: a
watcher thread inside popupd keeps a small JPEG per workspace,
recaptured while that workspace is on screen, so every cache entry is
fresh as of the last moment it was visible.

Capturing on sway's "you left workspace 2" event would be too late — the
event fires *after* the switch, when 2 is already gone. So the watcher
recaptures the *visible* workspace whenever its contents settle
(debounced window/layout events). That also covers every way of leaving
a workspace a keybinding hook would miss: waybar clicks, a bare
`swaymsg workspace`, focus moving across outputs.

This is the GTK-free half of the overview — tree parsing, cache paths,
capture argv and the capture-gating rules — so it tests without a
compositor. overview_popup.py draws it.

Rust-port notes: the dataclasses are plain structs; parse_tree is one
recursive walk with no compositor calls; every impure edge (grim, the
IPC subscribe) is a subprocess at the boundary, and the capture gate is
a pure function of (now, last, popup_active).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from urllib.parse import quote

LOG_PREFIX = "workspace_shots:"

RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
ACTIVE_FILE = f"{RUNTIME_DIR}/waybar-popup-active"
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME",
                                Path.home() / ".cache")) / "popupd" / "workspaces"

# Capture at the output's native pixel size. The overview opens with the
# current workspace's shot filling the whole screen at 1:1, so anything
# smaller is upscaled at exactly the moment it has to pass for the live
# desktop — at half size that is a 3x blow-up on a 1.5x-scaled display.
# Native is also the *cheapest* capture (~0.02s vs ~0.18s), because grim
# resamples nothing; the only cost is bytes, and 250KB a workspace is
# nothing. None means "omit -s" and let grim use the output scale, which
# adapts to whatever display this runs on.
SHOT_SCALE = None
SHOT_QUALITY = 88
SHOT_SUFFIX = ".jpg"

# Quiet period after the last window/layout event before recapturing.
# Long enough that a burst of resize or title events costs one capture,
# short enough that the shot is current by the time you switch away.
DEBOUNCE_S = 0.6
# Floor between two captures of the same workspace, so a chatty window
# (a progress bar, a busy log) cannot spin grim continuously.
MIN_INTERVAL_S = 2.0
# Safety net for when no watcher is running (the overview launched
# standalone): recapture the visible workspace before opening if its shot
# is older than this. With a watcher up, `pending()` decides instead and
# a static screen never pays for a capture at all.
OPEN_STALE_S = 1.5

# Only workspaces sway numbers from 1 up are destinations in the
# overview. That covers the scratchpad (num -1), which is a holding pen
# rather than a place you switch to, and helper workspaces parked at 0 —
# the ytmcli player lives on one — without having to name any of them.
MIN_WORKSPACE_NUM = 1

# Never screenshot these. Matched case-insensitively against the
# workspace name *and* every window's app_id, so the rule follows the
# application rather than the place it happens to be sitting — ytmcli
# moved to another workspace must not start getting captured there.
# These workspaces still appear in the overview; their windows just draw
# as icon and title, the same as any window with no cached pixels.
NO_CAPTURE_MARKERS = ("ytmcli",)


@dataclass(frozen=True)
class Window:
    con_id: int
    app_id: str
    title: str
    rect: tuple  # (x, y, w, h) in logical output coords
    focused: bool


@dataclass(frozen=True)
class Workspace:
    name: str
    num: int
    output: str
    rect: tuple  # (x, y, w, h) of the *output*, so window rects map directly
    visible: bool
    focused: bool
    windows: list = field(default_factory=list)
    con_id: int = 0

    @property
    def shot(self) -> Path:
        return shot_path(self.name)


def _rect(node: dict) -> tuple:
    r = node.get("rect") or {}
    return (r.get("x", 0), r.get("y", 0), r.get("width", 0), r.get("height", 0))


def _is_window(node: dict) -> bool:
    """A leaf with a surface. Split containers carry neither app_id nor
    window_properties; xwayland clients carry only the latter."""
    return bool(node.get("app_id") or node.get("window_properties")
                or node.get("pid"))


def _window_name(node: dict) -> str:
    props = node.get("window_properties") or {}
    return node.get("app_id") or props.get("class") or props.get("instance") or "?"


def workspace_states(raw: str) -> dict:
    """name -> (visible, focused), parsed from `swaymsg -t get_workspaces`.

    Needed because `get_tree` does *not* carry `visible` or `focused` on
    its workspace nodes — only the per-container `focused` flag, which is
    false for every workspace. Since "which workspace is on screen" is
    the one thing the capture side must get right, it comes from the IPC
    call that actually answers it.
    """
    try:
        entries = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}
    if not isinstance(entries, list):
        return {}
    return {entry.get("name"): (bool(entry.get("visible")),
                                bool(entry.get("focused")))
            for entry in entries if isinstance(entry, dict)}


def parse_tree(tree: dict, states: dict = None) -> list:
    """Flatten `swaymsg -t get_tree` into workspaces, each carrying its
    windows in layout order with geometry in logical output coords.

    `states` is the workspace_states() mapping; without it no workspace
    is reported visible, because the tree simply does not say.

    Window rects are kept relative to the *output* rect rather than the
    workspace rect, because that is the frame grim captures — mapping a
    window onto its thumbnail is then one divide, with no gap/bar fudge.
    """
    states = states or {}
    workspaces = []

    def walk_windows(node: dict, out: list) -> None:
        for child in node.get("nodes", []) + node.get("floating_nodes", []):
            if _is_window(child):
                out.append(Window(
                    con_id=child.get("id", 0),
                    app_id=_window_name(child),
                    title=child.get("name") or "",
                    rect=_rect(child),
                    focused=bool(child.get("focused")),
                ))
            walk_windows(child, out)

    def walk(node: dict, output: str, output_rect: tuple) -> None:
        if node.get("type") == "output":
            output, output_rect = node.get("name", "?"), _rect(node)
        if node.get("type") == "workspace":
            name = node.get("name", "?")
            if node.get("num", -1) >= MIN_WORKSPACE_NUM:
                windows = []
                walk_windows(node, windows)
                visible, focused = states.get(name, (False, False))
                workspaces.append(Workspace(
                    name=name,
                    num=node.get("num", -1),
                    output=output,
                    rect=output_rect,
                    visible=visible,
                    focused=focused,
                    windows=windows,
                    con_id=node.get("id", 0),
                ))
            return
        for child in node.get("nodes", []) + node.get("floating_nodes", []):
            walk(child, output, output_rect)

    walk(tree, "?", (0, 0, 0, 0))
    workspaces.sort(key=lambda ws: (ws.num, ws.name))
    return workspaces


def shot_path(workspace_name: str) -> Path:
    """Cache path for a workspace. percent-quoted so `0:__ytmcli` and
    `0__ytmcli` cannot collide into one file."""
    return CACHE_DIR / (quote(workspace_name, safe="") + SHOT_SUFFIX)


def capture_argv(output: str, path) -> list:
    """grim invocation for one whole output.

    The full output rect is captured rather than the workspace rect so
    the thumbnail's frame matches the coordinate space window rects are
    already in."""
    argv = ["grim", "-t", "jpeg", "-q", str(SHOT_QUALITY)]
    if SHOT_SCALE is not None:
        argv += ["-s", str(SHOT_SCALE)]
    return argv + ["-o", output, str(path)]


def skip_capture(workspace: Workspace) -> bool:
    """Whether this workspace is excluded from screenshots entirely."""
    haystacks = [workspace.name] + [w.app_id for w in workspace.windows]
    return any(marker in text.lower()
               for text in haystacks if text
               for marker in NO_CAPTURE_MARKERS)


def popup_active() -> bool:
    """True while any popup owns the screen. Its layer surface would be
    baked into the shot, so captures pause until it closes."""
    try:
        return bool(Path(ACTIVE_FILE).read_text(encoding="utf-8").strip())
    except OSError:
        return False


def should_capture(now: float, last: float, active: bool,
                   min_interval: float = MIN_INTERVAL_S) -> bool:
    """The whole capture gate, as a pure function."""
    if active:
        return False
    return now - last >= min_interval


def shot_age(workspace_name: str, now: float = None) -> float:
    """Seconds since this workspace was last captured; inf if never."""
    try:
        mtime = shot_path(workspace_name).stat().st_mtime
    except OSError:
        return float("inf")
    return (time.time() if now is None else now) - mtime


def needs_fresh_shot(name: str, age: float, pending, stale: float = OPEN_STALE_S) -> bool:
    """Whether the overview must stop and re-grim before it opens.

    `pending` is the watcher's "events arrived since the last capture"
    flag, or None when no watcher is running. With a watcher up, a static
    screen opens instantly however old its shot is — nothing has moved,
    so the old pixels are still the right pixels."""
    if age == float("inf"):
        return True
    if pending is None:
        return age > stale
    return bool(pending)


def sway(*args: str) -> str:
    """swaymsg, or "" if it is missing, slow, or unhappy. Every caller
    treats an empty string as "no compositor data", so a missing sway
    degrades to an empty overview rather than a traceback."""
    try:
        result = subprocess.run(["swaymsg", *args], capture_output=True,
                                text=True, check=False, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout if result.returncode == 0 else ""


def get_workspaces() -> list:
    """The full picture: layout from get_tree, on-screen-ness from
    get_workspaces. Two IPC calls because neither answers alone."""
    raw = sway("-t", "get_tree", "-r")
    if not raw:
        return []
    try:
        tree = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    return parse_tree(tree, workspace_states(sway("-t", "get_workspaces", "-r")))


class ShotCache:
    """Owns the on-disk thumbnails: captures them, forgets dead ones."""

    def __init__(self):
        self._last = {}  # workspace name -> monotonic ts of last capture
        self.available = True   # cleared if grim turns out not to exist
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
        except OSError:
            self.available = False

    def capture(self, workspace: Workspace, force: bool = False) -> bool:
        if not self.available:
            return False
        if skip_capture(workspace):
            # Drop anything captured before the rule covered it, so an
            # excluded app cannot linger in the cache from an old run.
            self.forget(workspace)
            return False
        now = time.monotonic()
        last = self._last.get(workspace.name, 0.0)
        if not force and not should_capture(now, last, popup_active()):
            return False
        path = workspace.shot
        tmp = path.with_suffix(path.suffix + ".part")
        try:
            result = subprocess.run(capture_argv(workspace.output, tmp),
                                    capture_output=True, check=False, timeout=5)
            if result.returncode != 0:
                tmp.unlink(missing_ok=True)
                return False
            # Rename in, so the overview never decodes a half-written file.
            tmp.replace(path)
        except FileNotFoundError:
            # No grim installed. Stop trying: the overview falls back to
            # per-window icons, which needs no screenshots at all.
            self.available = False
            return False
        except (OSError, subprocess.SubprocessError):
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            return False
        self._last[workspace.name] = now
        return True

    def retry_delay(self, workspace: Workspace, now: float = None):
        """Seconds until a failed gated capture is worth retrying.

        ``None`` means retrying cannot help (capture is unavailable or this
        workspace is deliberately excluded); zero means capture now.  This is
        separate from :meth:`capture` so the watcher does not lose a dirty
        screen merely because the rate limit or an open popup deferred it.
        """
        if not self.available or skip_capture(workspace):
            return None
        if popup_active():
            return DEBOUNCE_S
        now = time.monotonic() if now is None else now
        remaining = MIN_INTERVAL_S - (now - self._last.get(workspace.name, 0.0))
        return max(0.0, remaining)

    def capture_visible(self, workspaces: list, force: bool = False) -> int:
        """Capture every workspace currently on an output (one per
        output on a multi-head setup)."""
        return sum(self.capture(ws, force) for ws in workspaces if ws.visible)

    def forget(self, workspace: Workspace) -> None:
        """Remove a workspace's cached shot, if any."""
        try:
            workspace.shot.unlink(missing_ok=True)
        except OSError:
            pass
        self._last.pop(workspace.name, None)

    def prune(self, workspaces: list) -> None:
        """Drop thumbnails for workspaces that no longer exist, and for
        any that have since become excluded from capture."""
        for ws in workspaces:
            if skip_capture(ws):
                self.forget(ws)
        keep = {ws.shot.name for ws in workspaces if not skip_capture(ws)}
        try:
            entries = list(CACHE_DIR.iterdir())
        except OSError:
            return
        for entry in entries:
            if entry.name not in keep and entry.suffix in (SHOT_SUFFIX, ".part"):
                try:
                    entry.unlink()
                    self._last.pop(entry.stem, None)
                except OSError:
                    pass


# The overview needs to know whether the visible workspace's thumbnail
# still matches the screen. Age alone cannot say: a shot from ten minutes
# ago is pixel-perfect if nothing has moved since. What settles it is
# whether any event has landed that the watcher has not yet captured — so
# the overview asks the live watcher, when it is running in the same
# process (it is, inside popupd).
_active_watcher = None


def active_watcher():
    return _active_watcher


class ShotWatcher:
    """Keeps ShotCache current off one `swaymsg -t subscribe` stream.

    Two threads: one blocks on the IPC stream and only ever sets a flag,
    one coalesces that flag into at most one grim per quiet period. The
    split keeps a slow capture from backing up the event socket.
    """

    def __init__(self, cache: ShotCache = None, debounce: float = DEBOUNCE_S,
                 on_event=None, on_captured=None):
        self.cache = cache or ShotCache()
        self.debounce = debounce
        # Called with each workspace just captured, on this thread. The
        # overview uses it to decode the new screenshot before anyone
        # asks for it, so opening does not have to wait on it.
        self.on_captured = on_captured
        # Layout listeners need workspace switches immediately. Title changes
        # only invalidate previews, including for pages showing media progress.
        self.on_event = on_event
        self._dirty = threading.Event()
        self._stop = threading.Event()
        self._threads = []

    def start(self) -> None:
        global _active_watcher
        _active_watcher = self
        self._dirty.set()  # capture the startup workspace once
        for target in (self._listen, self._capture_loop):
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        global _active_watcher
        if _active_watcher is self:
            _active_watcher = None
        self._stop.set()
        self._dirty.set()

    def _announce(self, workspace: Workspace) -> None:
        if self.on_captured is None:
            return
        try:
            self.on_captured(workspace)
        except Exception as exc:
            print(f"{LOG_PREFIX} capture listener failed: {exc}",
                  file=sys.stderr, flush=True)

    def pending(self) -> bool:
        """True when events have arrived that no capture has covered yet
        — i.e. the screen has moved since the last thumbnail."""
        return self._dirty.is_set()

    def _listen(self) -> None:
        """Restarts the subscription if sway drops it (a reload, a
        compositor restart); backs off so a permanently dead socket
        cannot spin."""
        while not self._stop.is_set():
            try:
                proc = subprocess.Popen(
                    ["swaymsg", "-t", "subscribe", "-m", "-r",
                     '["workspace","window"]'],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            except OSError:
                if self._stop.wait(5):
                    return
                continue
            for line in proc.stdout:
                if self._stop.is_set():
                    proc.terminate()
                    return
                self._dirty.set()
                if self.on_event is not None:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(event, dict) or event.get("change") in (None, "title"):
                        continue
                    # A listener that throws must not take the capture loop down.
                    try:
                        self.on_event(event)
                    except Exception as exc:
                        print(f"{LOG_PREFIX} listener failed: {exc}",
                              file=sys.stderr, flush=True)
            proc.wait()
            if self._stop.wait(2):
                return

    def _capture_loop(self) -> None:
        while not self._stop.is_set():
            self._dirty.wait()
            if self._stop.is_set():
                return
            # Coalesce: keep waiting while events are still arriving, so
            # a burst of resizes costs exactly one capture at the end.
            while self._dirty.is_set():
                self._dirty.clear()
                if self._stop.wait(self.debounce):
                    return
            workspaces = get_workspaces()
            if not workspaces:
                continue
            retry_after = []
            for workspace in workspaces:
                if not workspace.visible:
                    continue
                delay = self.cache.retry_delay(workspace)
                if delay is None:
                    continue
                if delay > 0:
                    retry_after.append(delay)
                elif self.cache.capture(workspace):
                    self._announce(workspace)
                elif self.cache.available:
                    # A transient grim/compositor failure is not evidence that
                    # the old pixels became correct. Keep trying, but at the
                    # normal capture floor rather than spinning.
                    retry_after.append(MIN_INTERVAL_S)
            self.cache.prune(workspaces)
            if retry_after:
                # Keep the dirty state alive. Previously it was cleared before
                # capture, so a rate-limited or popup-blocked attempt could be
                # the final attempt forever, leaving the sphere stale until an
                # unrelated later window event happened.
                self._dirty.set()
                if self._stop.wait(min(retry_after)):
                    return


def main() -> int:
    """Standalone watcher, for running the capture side without popupd."""
    watcher = ShotWatcher()
    watcher.start()
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        watcher.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
