#!/usr/bin/env python3
"""ui — semantic desktop automation for the sandbox (sway + AT-SPI).

Gives agents structured eyes and deterministic hands for the sandbox desktop:
widgets are addressed by role and label (selectors like `button:Submit`), not
by guessed pixel coordinates. Coordinates are computed from the AT-SPI
accessibility tree merged with sway's window geometry, actions are injected
through wlpointer/wtype, and every action can be recorded into a re-runnable
JSON flow (`ui run flow.json`).

Run `ui --help` for the full guide.
"""

import argparse
import datetime
import hashlib
import io
import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import warnings

warnings.filterwarnings("ignore")

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi

# ---------------------------------------------------------------------------
# selectors

ROLE_ALIASES = {
    "button": "push button",
    "entry": "text",
    "textbox": "text",
    "field": "text",
    "checkbox": "check box",
    "check": "check box",
    "radio": "radio button",
    "combo": "combo box",
    "tab": "page tab",
    "menuitem": "menu item",
    "window": "frame",
}

# roles GTK3 actually reports (it says "push button" on some versions and
# "button" on others; normalize both directions when matching)
ROLE_EQUIV = {
    "push button": {"push button", "button"},
    "button": {"push button", "button"},
    "text": {"text", "entry", "password text"},
    "frame": {"frame", "window", "dialog"},
}



def parse_selector(sel):
    """'role:Name@N' -> (role|None, name, index|None). Role part is only
    treated as a role if it's a known role/alias, so names containing ':'
    still work."""
    index = None
    if "@" in sel:
        head, _, idx = sel.rpartition("@")
        if idx.isdigit():
            sel, index = head, int(idx)
    role = None
    name = sel
    if ":" in sel:
        maybe_role, _, rest = sel.partition(":")
        r = maybe_role.strip().lower()
        if r in ROLE_ALIASES or r in ROLE_EQUIV or " " in r or r in (
                "label", "slider", "menu", "combo box", "check box",
                "radio button", "page tab", "menu item", "frame", "dialog",
                "text", "push button", "drawing area", "panel", "filler",
                "scroll bar", "separator", "table", "tree", "icon", "image",
                "statusbar", "tool bar", "list", "list item", "canvas"):
            role = ROLE_ALIASES.get(r, r)
            name = rest
    return role, name.strip(), index


def role_matches(want, have):
    if want is None:
        return True
    return have in ROLE_EQUIV.get(want, {want})


# ---------------------------------------------------------------------------
# sway

def sway_windows():
    tree = json.loads(subprocess.run(
        ["swaymsg", "-t", "get_tree"], capture_output=True, text=True,
        check=True).stdout)
    wins = []

    def walk(node):
        if node.get("app_id") or node.get("window_properties"):
            r, wr = node["rect"], node["window_rect"]
            wins.append({
                "app_id": node.get("app_id")
                or node.get("window_properties", {}).get("class", ""),
                "title": node.get("name") or "",
                "focused": node.get("focused", False),
                "visible": node.get("visible", True),
                "x": r["x"] + wr["x"], "y": r["y"] + wr["y"],
                "w": wr["width"], "h": wr["height"],
            })
        for child in node.get("nodes", []) + node.get("floating_nodes", []):
            walk(child)

    walk(tree)
    return wins


# ---------------------------------------------------------------------------
# AT-SPI

def atspi_apps():
    desktop = Atspi.get_desktop(0)
    apps = []
    for i in range(desktop.get_child_count()):
        app = desktop.get_child_at_index(i)
        if app is not None:
            apps.append(app)
    return apps


def state_names(acc):
    st = acc.get_state_set()
    out = set()
    for name in ("VISIBLE", "SHOWING", "SENSITIVE", "FOCUSED", "CHECKED",
                 "SELECTED", "EXPANDED"):
        try:
            if st.contains(getattr(Atspi.StateType, name)):
                out.add(name.lower())
        except Exception:
            pass
    return out


class Widget:
    def __init__(self, acc, role, name, states, win, frame_off, ext):
        self.acc = acc
        self.role = role
        self.name = name or ""
        self.states = states
        self.win = win  # sway window dict or None (popup/unmapped)
        # extents relative to the frame, normalized by the frame's own offset
        self.rx = ext.x - frame_off[0]
        self.ry = ext.y - frame_off[1]
        self.w = ext.width
        self.h = ext.height

    @property
    def abs_x(self):
        return None if self.win is None else self.win["x"] + self.rx

    @property
    def abs_y(self):
        return None if self.win is None else self.win["y"] + self.ry

    @property
    def center(self):
        if self.win is None:
            return None
        return (self.abs_x + self.w // 2, self.abs_y + self.h // 2)

    def value_iface(self):
        try:
            return self.acc.get_value_iface()
        except Exception:
            return None

    def text_content(self):
        """Live text of labels/entries (accessible names can be static)."""
        if self.role not in ("label", "text", "password text", "statusbar",
                             "paragraph", "heading"):
            return ""
        try:
            t = self.acc.get_text_iface()
            if t:
                n = min(Atspi.Text.get_character_count(t), 500)
                # unbound call: t.get_text is shadowed by Accessible.get_text
                return Atspi.Text.get_text(t, 0, n) or ""
        except Exception:
            pass
        return ""

    def describe(self):
        v = self.value_iface()
        val = ""
        if v:
            try:
                val = " value=%g range %g..%g" % (
                    v.get_current_value(), v.get_minimum_value(),
                    v.get_maximum_value())
            except Exception:
                pass
        flags = [f for f in ("checked", "selected", "focused")
                 if f in self.states]
        if "sensitive" not in self.states:
            flags.append("disabled")
        pos = ""
        if self.center:
            pos = " center=(%d,%d) pos=(%d,%d) size=%dx%d" % (
                *self.center, self.abs_x, self.abs_y, self.w, self.h)
        else:
            pos = " (no on-screen coords: popup or unmapped; use `ui invoke`" \
                  " or keyboard)"
        text = self.text_content()
        shown = " text=%r" % text if text and text != self.name else ""
        return "%s%s%s%s" % (pos, val, shown,
                             (" " + ",".join(flags)) if flags else "")


def collect_widgets(app_filter=None, include_hidden=False):
    """Walk every AT-SPI app, match its frames to sway windows, and return a
    flat list of Widgets with absolute coordinates."""
    wins = sway_windows()
    widgets = []
    for app in atspi_apps():
        try:
            app_name = app.get_name() or ""
        except Exception:
            continue
        if app_filter and app_filter.lower() not in app_name.lower():
            # frame titles may still match; check below per-frame
            pass
        for i in range(app.get_child_count()):
            frame = app.get_child_at_index(i)
            if frame is None:
                continue
            fstates = state_names(frame)
            if "showing" not in fstates and not include_hidden:
                continue
            try:
                ftitle = frame.get_name() or ""
            except Exception:
                ftitle = ""
            if app_filter and app_filter.lower() not in app_name.lower() \
                    and app_filter.lower() not in ftitle.lower():
                continue
            win = None
            for w in wins:
                if (app_name and w["app_id"] == app_name) or \
                        (ftitle and w["title"] == ftitle):
                    win = w
                    break
            frame_off = (0, 0)
            try:
                fext = frame.get_component_iface().get_extents(
                    Atspi.CoordType.WINDOW)
                frame_off = (fext.x, fext.y)
                fw = Widget(frame, frame.get_role_name(), ftitle, fstates,
                            win, (0, 0), fext)
                fw.app_name = app_name
                widgets.append(fw)
            except Exception:
                continue

            def walk(acc, depth):
                if depth > 25:
                    return
                try:
                    n = acc.get_child_count()
                except Exception:
                    return
                for j in range(min(n, 512)):
                    c = acc.get_child_at_index(j)
                    if c is None:
                        continue
                    try:
                        cstates = state_names(c)
                        showing = "showing" in cstates and "visible" in cstates
                        if showing or include_hidden:
                            comp = c.get_component_iface()
                            if comp is not None:
                                ext = comp.get_extents(Atspi.CoordType.WINDOW)
                                wd = Widget(c, c.get_role_name(),
                                            c.get_name(), cstates, win,
                                            frame_off, ext)
                                wd.app_name = app_name
                                widgets.append(wd)
                    except Exception:
                        pass
                    walk(c, depth + 1)

            walk(frame, 0)
    return widgets


CONTAINER_ROLES = {"filler", "panel", "frame", "dialog", "scroll pane",
                   "viewport", "split pane", "tool bar", "menu bar",
                   "page tab list", "box", "grid", "separator", "scroll bar"}


def find_widgets(selector, app_filter=None, include_hidden=False):
    role, name, index = parse_selector(selector)
    cands = []
    for wd in collect_widgets(app_filter, include_hidden):
        if not role_matches(role, wd.role):
            continue
        if role is None and wd.role in CONTAINER_ROLES:
            continue
        wname = (wd.name or "").lower()
        wtext = wd.text_content().lower()
        target = name.lower()
        if target == "":
            cands.append((2, wd))
        elif wname == target or wtext == target:
            cands.append((0, wd))
        elif wname.startswith(target) or target in wname or \
                (wtext and target in wtext):
            cands.append((1, wd))
    if not cands:
        return []
    best = min(c[0] for c in cands)
    matches = [wd for score, wd in cands if score == best]
    if index is not None:
        if 1 <= index <= len(matches):
            return [matches[index - 1]]
        return []
    return matches


def resolve_one(selector, app_filter=None, timeout=5.0, need_coords=True,
                include_hidden=False):
    """Resolve selector to exactly one widget, retrying until timeout (UIs
    need time to draw). Ambiguity is an error listing the candidates."""
    deadline = time.time() + timeout
    last = []
    while True:
        matches = find_widgets(selector, app_filter, include_hidden)
        usable = [m for m in matches if not need_coords or m.center]
        if len(usable) == 1:
            return usable[0]
        if len(usable) > 1:
            lines = ["ambiguous selector %r matches %d widgets:" %
                     (selector, len(usable))]
            for i, m in enumerate(usable, 1):
                lines.append("  %s@%d %s" % (fmt_selector(m), i, m.describe()))
            lines.append("disambiguate with @N (e.g. %s@1) or --app" %
                         selector)
            die("\n".join(lines))
        last = matches
        if time.time() >= deadline:
            break
        time.sleep(0.2)
    msg = "no widget matches %r" % selector
    if last:
        msg += " with on-screen coordinates (matches exist in popups or " \
               "unmapped windows; try `ui invoke %s` or keyboard navigation)" \
               % selector
    msg += "\nrun `ui inspect` to see every widget and its exact selector"
    die(msg)


def fmt_selector(wd):
    role = wd.role
    if wd.name:
        return "%s:%s" % (role, wd.name)
    return "%s:" % role


def die(msg, code=1):
    print("ui: " + msg, file=sys.stderr)
    sys.exit(code)


# ---------------------------------------------------------------------------
# low-level injection

def run_cmd(argv):
    subprocess.run(argv, check=True)


def pointer_move(x, y):
    run_cmd(["wlpointer", "move", str(int(x)), str(int(y))])


def pointer_click(x, y, button="left", double=False):
    profile_marker("input-dispatch", "pointer-click", x=int(x), y=int(y),
                   button=button, double=double)
    run_cmd(["wlpointer", "move-click", str(int(x)), str(int(y)), button])
    if double:
        time.sleep(0.05)
        run_cmd(["wlpointer", "click", button])
    profile_marker("input-return", "pointer-click", x=int(x), y=int(y),
                   button=button, double=double)


def pointer_drag(x1, y1, x2, y2, steps=12, button="left"):
    # a single wlpointer invocation: the virtual pointer must stay alive for
    # the whole gesture or the button is auto-released mid-drag
    run_cmd(["wlpointer", "drag", str(int(x1)), str(int(y1)),
             str(int(x2)), str(int(y2)), button, str(steps)])


def send_keys(combos):
    # one wlkeyboard invocation = one virtual keyboard for the whole
    # sequence, so selections survive between keystrokes
    profile_marker("input-dispatch", "keyboard", combos=list(combos))
    run_cmd(["wlkeyboard"] + list(combos))
    profile_marker("input-return", "keyboard", combos=list(combos))


def type_text(text, enter=False, tab=False, clear=False):
    ascii_ok = all(ord(c) < 128 for c in text)
    argv = ["wlkeyboard"]
    if clear:
        argv += ["ctrl+a"]
    if ascii_ok:
        argv += ["--text", text]
        if tab:
            argv += ["Tab"]
        if enter:
            argv += ["Return"]
        profile_marker("input-dispatch", "keyboard-text", length=len(text),
                       enter=enter, tab=tab, clear=clear)
        run_cmd(argv)
        profile_marker("input-return", "keyboard-text", length=len(text),
                       enter=enter, tab=tab, clear=clear)
        return
    # non-ASCII: wtype synthesizes unicode keymaps for plain text fine
    if clear:
        run_cmd(["wlkeyboard", "ctrl+a", "BackSpace"])
    profile_marker("input-dispatch", "unicode-text", length=len(text))
    run_cmd(["wtype", text])
    profile_marker("input-return", "unicode-text", length=len(text))
    if tab:
        send_keys(["Tab"])
    if enter:
        send_keys(["Return"])


# ---------------------------------------------------------------------------
# recording

RECORD_STATE = os.path.join(
    os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "ui-record.path")
PROFILE_STATE = os.path.join(
    os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "ui-profiler.json")


def record_target():
    p = os.environ.get("UI_RECORD")
    if p:
        return p
    try:
        with open(RECORD_STATE) as f:
            return f.read().strip() or None
    except OSError:
        return None


def record_step(step):
    path = record_target()
    if not path:
        return
    flow = {"name": os.path.basename(path), "steps": []}
    try:
        with open(path) as f:
            flow = json.load(f)
    except (OSError, ValueError):
        pass
    flow.setdefault("steps", []).append(step)
    with open(path, "w") as f:
        json.dump(flow, f, indent=2)
        f.write("\n")
    print("[recorded -> %s]" % path, file=sys.stderr)


# ---------------------------------------------------------------------------
# actions (shared by CLI and the flow runner)

def act_click(target, app=None, button="left", double=False, timeout=5.0,
              origin=None):
    if isinstance(target, (list, tuple)):
        x, y = target
        pointer_click(x, y, button, double)
        return "clicked (%d,%d)" % (x, y)
    wd = resolve_one(target, app, timeout, need_coords=origin is None)
    if "sensitive" not in wd.states:
        die("%r is disabled" % target)
    if origin is None:
        x, y = wd.center
    else:
        x = int(origin[0]) + wd.rx + wd.w // 2
        y = int(origin[1]) + wd.ry + wd.h // 2
    pointer_click(x, y, button, double)
    return "clicked %s at (%d,%d)" % (fmt_selector(wd), x, y)


def act_move(target, app=None, timeout=5.0):
    if isinstance(target, (list, tuple)):
        pointer_move(*target)
        return "moved to (%d,%d)" % tuple(target)
    wd = resolve_one(target, app, timeout)
    pointer_move(*wd.center)
    return "moved to %s (%d,%d)" % (fmt_selector(wd), *wd.center)


def resolve_point(spec, app=None, timeout=5.0):
    """A point is 'x,y' (absolute), 'selector' (widget center), or
    'selector+dx,dy' (offset from the widget's top-left corner) — the last
    form keeps flows layout-independent for canvas-style widgets."""
    if isinstance(spec, (list, tuple)):
        return tuple(spec)
    parts = spec.replace(",", " ").split()
    if len(parts) == 2 and all(p.lstrip("-").isdigit() for p in parts):
        return (int(parts[0]), int(parts[1]))
    m = re.match(r"^(.*)\+(-?\d+),(-?\d+)$", spec)
    if m:
        wd = resolve_one(m.group(1), app, timeout)
        return (wd.abs_x + int(m.group(2)), wd.abs_y + int(m.group(3)))
    return resolve_one(spec, app, timeout).center


def act_drag(frm, to, app=None, steps=12, timeout=5.0):
    x1, y1 = resolve_point(frm, app, timeout)
    x2, y2 = resolve_point(to, app, timeout)
    pointer_drag(x1, y1, x2, y2, steps)
    return "dragged (%d,%d) -> (%d,%d)" % (x1, y1, x2, y2)


def act_slider(target, value, app=None, timeout=5.0):
    wd = resolve_one(target, app, timeout)
    v = wd.value_iface()
    if not v:
        die("%r has no value interface" % target)
    lo, hi = v.get_minimum_value(), v.get_maximum_value()
    value = max(lo, min(hi, float(value)))
    frac = (value - lo) / (hi - lo) if hi > lo else 0
    # click warps the GTK slider to the pointer, then arrow keys fine-tune
    x = wd.abs_x + int(frac * wd.w)
    y = wd.abs_y + wd.h // 2
    pointer_click(x, y)
    time.sleep(0.15)
    try:
        step = v.get_minimum_increment() or 1
    except Exception:
        step = 1
    for _ in range(60):
        cur = v.get_current_value()
        diff = value - cur
        if abs(diff) < step / 2 or abs(diff) < 1e-9:
            break
        send_keys(["Right" if diff > 0 else "Left"])
        time.sleep(0.03)
    cur = v.get_current_value()
    if abs(cur - value) > max(step, (hi - lo) / 100.0):
        die("slider %s ended at %g, wanted %g" % (target, cur, value))
    return "set %s to %g" % (fmt_selector(wd), cur)


def act_invoke(target, action=None, app=None, timeout=5.0):
    wd = resolve_one(target, app, timeout, need_coords=False,
                     include_hidden=True)
    try:
        act = wd.acc.get_action_iface()
    except Exception:
        act = None
    if not act:
        die("%r has no actions" % target)
    names = []
    for i in range(act.get_n_actions()):
        try:
            names.append(act.get_action_name(i))
        except Exception:
            names.append(str(i))
    idx = 0
    if action:
        if action not in names:
            die("%r has actions %s, not %r" % (target, names, action))
        idx = names.index(action)
    act.do_action(idx)
    return "invoked %r on %s" % (names[idx], fmt_selector(wd))


def act_type(text, enter=False, tab=False, clear=False):
    type_text(text, enter, tab, clear)
    return "typed %d chars" % len(text)


def act_key(combos):
    send_keys(combos)
    return "sent " + " ".join(combos)


def act_snapshot(path):
    run_cmd(["grim", path])
    return "screenshot -> " + path


def act_vision_click(target, app=None, annotation=None, no_caption=False):
    """Refresh one visual scene and click a model-derived ID or label.

    This is primarily a flow primitive. Interactive agents normally call the
    separate `ui-vision inspect` and `ui-vision click` commands so they can see
    the compact scene before deciding what to do.
    """
    inspect_argv = ["ui-vision", "inspect"]
    if app:
        inspect_argv += ["--app", app]
    if annotation:
        inspect_argv += ["--annotate", annotation]
    if no_caption:
        inspect_argv.append("--no-caption")
    inspected = subprocess.run(inspect_argv, capture_output=True, text=True)
    if inspected.returncode:
        die("visual inspect failed: " +
            (inspected.stderr.strip() or inspected.stdout.strip()))
    clicked = subprocess.run(
        ["ui-vision", "click", str(target)], capture_output=True, text=True)
    if clicked.returncode:
        die("visual click failed: " +
            (clicked.stderr.strip() or clicked.stdout.strip()))
    summary = inspected.stdout.splitlines()[0] if inspected.stdout else "scene"
    return "%s; %s" % (summary, clicked.stdout.strip())


def act_vision_wait(label, app=None, annotation=None, timeout=10.0,
                    min_elements=None, min_interactive=None):
    """Wait until one-frame visual perception can read a label."""
    deadline = time.time() + timeout
    last_error = ""
    while True:
        argv = ["ui-vision", "inspect", "--no-caption",
                "--expect-text", label]
        if min_elements is not None:
            argv += ["--expect-elements", str(min_elements)]
        if min_interactive is not None:
            argv += ["--expect-interactive", str(min_interactive)]
        if app:
            argv += ["--app", app]
        if annotation:
            argv += ["--annotate", annotation]
        result = subprocess.run(argv, capture_output=True, text=True)
        if result.returncode == 0:
            summary = result.stdout.splitlines()[0] \
                if result.stdout else "visual scene"
            return "%s; visual text %r satisfied" % (summary, label)
        last_error = result.stderr.strip() or result.stdout.strip()
        if time.time() >= deadline:
            die("timeout (%gs) waiting for visual text %r: %s" %
                (timeout, label, last_error))
        time.sleep(0.2)


def wait_condition(kind, value, timeout=10.0, app=None):
    deadline = time.time() + timeout
    settle_hash, settle_since = None, None
    while True:
        ok = False
        if kind == "window":
            ok = any(value.lower() in (w["app_id"] or "").lower()
                     or value.lower() in (w["title"] or "").lower()
                     for w in sway_windows())
        elif kind == "gone-window":
            ok = not any(value.lower() in (w["app_id"] or "").lower()
                         or value.lower() in (w["title"] or "").lower()
                         for w in sway_windows())
        elif kind == "selector":
            ok = bool(find_widgets(value, app))
        elif kind == "gone":
            ok = not find_widgets(value, app)
        elif kind == "label":
            ok = any(value.lower() in (wd.name or "").lower()
                     or value.lower() in wd.text_content().lower()
                     for wd in collect_widgets(app))
        elif kind == "focused":
            ok = any("focused" in wd.states
                     for wd in find_widgets(value, app))
        elif kind == "settle":
            h = hash(tuple(sorted(
                (wd.role, wd.name, wd.rx, wd.ry, wd.w, wd.h)
                for wd in collect_widgets(app))))
            now = time.time()
            if h != settle_hash:
                settle_hash, settle_since = h, now
            elif (now - settle_since) * 1000 >= float(value):
                return "ui settled for %sms" % value
        if ok:
            return "wait %s=%r satisfied" % (kind, value)
        if time.time() >= deadline:
            die("timeout (%gs) waiting for %s=%r" % (timeout, kind, value))
        time.sleep(0.2)


# ---------------------------------------------------------------------------
# inspect

def cmd_inspect(args):
    widgets = collect_widgets(args.app, include_hidden=args.all)
    if args.json:
        out = []
        for wd in widgets:
            out.append({
                "app": getattr(wd, "app_name", ""), "role": wd.role,
                "name": wd.name, "selector": fmt_selector(wd),
                "states": sorted(wd.states), "x": wd.abs_x, "y": wd.abs_y,
                "w": wd.w, "h": wd.h,
                "center": wd.center,
                "text": wd.text_content() or None,
            })
        print(json.dumps(out, indent=2))
        return
    cur_frame = None
    # count duplicate selectors so we can print the disambiguated form
    from collections import Counter
    counts = Counter(fmt_selector(w) for w in widgets)
    seen = Counter()
    for wd in widgets:
        if wd.role in ("frame", "dialog", "window"):
            cur_frame = wd
            focus = " FOCUSED" if (wd.win and wd.win["focused"]) else ""
            where = "rect=(%d,%d %dx%d)" % (wd.abs_x, wd.abs_y, wd.w, wd.h) \
                if wd.center else "(not on screen)"
            print("== %s window app=%s title=%r %s%s" % (
                wd.role, getattr(wd, "app_name", ""), wd.name, where, focus))
            continue
        if wd.role in CONTAINER_ROLES and not args.all:
            continue
        if not wd.name and wd.role in ("label",):
            continue
        sel = fmt_selector(wd)
        seen[sel] += 1
        shown = sel + ("@%d" % seen[sel] if counts[sel] > 1 else "")
        print("  [%s] %s" % (shown, wd.describe()))


# ---------------------------------------------------------------------------
# pixel measurement

def pixel_measurements(first, second=None):
    """Return compositor-pixel bounds and edge relationships.

    Right/bottom are exclusive, matching sway and AT-SPI width/height math.
    A positive gap is empty space, zero means touching, and a negative gap is
    the number of overlapping pixels on that axis.
    """
    result = {
        "first.x": first.abs_x, "first.y": first.abs_y,
        "first.width": first.w, "first.height": first.h,
        "first.right": first.abs_x + first.w,
        "first.bottom": first.abs_y + first.h,
    }
    if second is None:
        return result
    result.update({
        "second.x": second.abs_x, "second.y": second.abs_y,
        "second.width": second.w, "second.height": second.h,
        "second.right": second.abs_x + second.w,
        "second.bottom": second.abs_y + second.h,
        "left_delta": second.abs_x - first.abs_x,
        "top_delta": second.abs_y - first.abs_y,
        "right_delta": (second.abs_x + second.w) - (first.abs_x + first.w),
        "bottom_delta": (second.abs_y + second.h) - (first.abs_y + first.h),
    })
    if first.abs_x <= second.abs_x:
        result["gap_x"] = second.abs_x - (first.abs_x + first.w)
    else:
        result["gap_x"] = first.abs_x - (second.abs_x + second.w)
    if first.abs_y <= second.abs_y:
        result["gap_y"] = second.abs_y - (first.abs_y + first.h)
    else:
        result["gap_y"] = first.abs_y - (second.abs_y + second.h)
    return result


def parse_expectations(items):
    expected = {}
    for item in items or []:
        key, sep, raw = item.partition("=")
        if not sep or not re.fullmatch(r"-?\d+", raw):
            die("expectation must be KEY=INTEGER, got %r" % item)
        expected[key] = int(raw)
    return expected


def measure(first_selector, second_selector=None, app=None, timeout=5.0,
            expectations=None):
    first = resolve_one(first_selector, app, timeout)
    second = resolve_one(second_selector, app, timeout) \
        if second_selector else None
    values = pixel_measurements(first, second)
    expected = expectations or {}
    unknown = sorted(set(expected) - set(values))
    if unknown:
        die("unknown measurement(s) %s; available: %s" %
            (", ".join(unknown), ", ".join(values)))
    failed = [(key, want, values[key]) for key, want in expected.items()
              if values[key] != want]
    if failed:
        die("pixel assertion failed: " + "; ".join(
            "%s expected %d, measured %d" % row for row in failed))
    return values, first, second


def format_measurement(values, first, second=None):
    lines = ["first  %s x=%d y=%d width=%d height=%d right=%d bottom=%d" % (
        fmt_selector(first), values["first.x"], values["first.y"],
        values["first.width"], values["first.height"],
        values["first.right"], values["first.bottom"])]
    if second:
        lines.append(
            "second %s x=%d y=%d width=%d height=%d right=%d bottom=%d" % (
                fmt_selector(second), values["second.x"], values["second.y"],
                values["second.width"], values["second.height"],
                values["second.right"], values["second.bottom"]))
        lines.append(
            "edges  left_delta=%d top_delta=%d right_delta=%d "
            "bottom_delta=%d gap_x=%d gap_y=%d" % (
                values["left_delta"], values["top_delta"],
                values["right_delta"], values["bottom_delta"],
                values["gap_x"], values["gap_y"]))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# opt-in visual and accessibility profiler

def timestamp_utc(ns):
    sec, nanos = divmod(ns, 1_000_000_000)
    base = datetime.datetime.fromtimestamp(
        sec, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    return "%s.%09dZ" % (base, nanos)


def read_profile_state():
    try:
        with open(PROFILE_STATE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def process_alive(pid):
    try:
        with open("/proc/%d/stat" % pid) as f:
            if f.read().split()[2] == "Z":
                return False
        os.kill(pid, 0)
        return True
    except (OSError, IndexError):
        return False


def reap_child(pid):
    try:
        return os.waitpid(pid, os.WNOHANG)[0] == pid
    except ChildProcessError:
        return False


def append_profile_event(directory, kind, detail=None, **fields):
    now_wall, now_mono = time.time_ns(), time.monotonic_ns()
    event = {
        "kind": kind,
        "timestamp": timestamp_utc(now_wall),
        "timestamp_ns": now_wall,
        "monotonic_ns": now_mono,
    }
    if detail is not None:
        event["detail"] = detail
    event.update(fields)
    line = (json.dumps(event, sort_keys=True) + "\n").encode()
    fd = os.open(os.path.join(directory, "events.jsonl"),
                 os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)
    return event


def profile_marker(kind, detail=None, **fields):
    state = read_profile_state()
    if state and process_alive(state.get("pid", -1)):
        return append_profile_event(state["directory"], kind, detail, **fields)
    return None


def profile_counts(directory):
    counts = {}
    try:
        with open(os.path.join(directory, "events.jsonl")) as f:
            for line in f:
                try:
                    kind = json.loads(line)["kind"]
                    counts[kind] = counts.get(kind, 0) + 1
                except (ValueError, KeyError):
                    pass
    except OSError:
        pass
    return counts


def profile_start(directory, interval_ms=20.0, app=None):
    state = read_profile_state()
    if state and process_alive(state.get("pid", -1)):
        die("profiler already running in %s" % state["directory"])
    directory = os.path.abspath(directory)
    os.makedirs(directory, exist_ok=True)
    if os.listdir(directory):
        die("profiler output directory is not empty: %s" % directory)
    log_path = os.path.join(directory, "worker.log")
    argv = [sys.executable, os.path.abspath(__file__), "_profile_worker",
            directory, "--interval-ms", str(interval_ms)]
    if app:
        argv += ["--app", app]
    with open(log_path, "w") as log:
        proc = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True)
    deadline = time.time() + 5
    while time.time() < deadline:
        state = read_profile_state()
        if state and state.get("pid") == proc.pid:
            return state
        if proc.poll() is not None:
            break
        time.sleep(0.02)
    die("profiler failed to start; see %s" % log_path)


def profile_stop(expect_visual=0, expect_a11y=0):
    state = read_profile_state()
    if not state or not process_alive(state.get("pid", -1)):
        die("profiler is not running")
    os.kill(state["pid"], signal.SIGTERM)
    deadline = time.time() + 10
    while time.time() < deadline:
        if reap_child(state["pid"]) or not process_alive(state["pid"]):
            break
        time.sleep(0.02)
    if process_alive(state["pid"]):
        die("profiler did not stop within 10s")
    counts = profile_counts(state["directory"])
    visual = counts.get("visual-change", 0)
    a11y = counts.get("a11y-event", 0)
    if visual < expect_visual or a11y < expect_a11y:
        die("profiler assertions failed: visual-change=%d (want >=%d), "
            "a11y-event=%d (want >=%d)" %
            (visual, expect_visual, a11y, expect_a11y))
    return state, counts


def profile_report(directory):
    path = os.path.join(os.path.abspath(directory), "events.jsonl")
    try:
        with open(path) as f:
            events = [json.loads(line) for line in f if line.strip()]
    except OSError as e:
        die("cannot read profile: %s" % e)
    if not events:
        return "profile has no events"
    def occurred_at(event):
        return event.get("capture_ended_monotonic_ns", event["monotonic_ns"])

    base = occurred_at(events[0])
    lines = ["profile %s: %d catalogued events" %
             (os.path.dirname(path), len(events))]
    for event in events:
        elapsed = (occurred_at(event) - base) / 1_000_000
        detail = event.get("detail", "")
        if event.get("source"):
            detail = "%s %s" % (event["source"], detail)
        suffix = " screenshot=%s" % event["screenshot"] \
            if event.get("screenshot") else ""
        lines.append("%10.3f ms  %-14s %s%s" %
                     (elapsed, event["kind"], detail, suffix))
    return "\n".join(lines)


def capture_frame(app=None):
    argv = ["grim"]
    geometry = None
    if app:
        matches = [w for w in sway_windows()
                   if app.lower() in w["app_id"].lower()
                   or app.lower() in w["title"].lower()]
        if matches:
            w = matches[0]
            geometry = "%d,%d %dx%d" % (w["x"], w["y"], w["w"], w["h"])
            argv += ["-g", geometry]
    argv += ["-t", "ppm", "-"]
    started = time.monotonic_ns()
    result = subprocess.run(argv, capture_output=True, check=True)
    ended = time.monotonic_ns()
    return result.stdout, geometry, started, ended


def save_frame_png(ppm, path):
    try:
        from PIL import Image
    except ImportError:
        die("profiler requires python-pillow")
    image = Image.open(io.BytesIO(ppm))
    image.save(path, "PNG", optimize=True)


def profile_worker(directory, interval_ms=20.0, app=None):
    os.makedirs(directory, exist_ok=True)
    running = threading.Event()
    running.set()
    start_wall, start_mono = time.time_ns(), time.monotonic_ns()
    state = {
        "pid": os.getpid(), "directory": directory,
        "started": timestamp_utc(start_wall), "started_ns": start_wall,
        "started_monotonic_ns": start_mono,
        "interval_ms": interval_ms, "app": app,
    }
    with open(PROFILE_STATE, "w") as f:
        json.dump(state, f, indent=2)
        f.write("\n")
    with open(os.path.join(directory, "metadata.json"), "w") as f:
        json.dump({**state, "capture": "cursor-free Wayland screencopy",
                   "timestamp_clock": "CLOCK_MONOTONIC nanoseconds",
                   "sampling_resolution_ms": interval_ms}, f, indent=2)
        f.write("\n")

    def stop(_signum=None, _frame=None):
        running.clear()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    latest = {"screenshot": None}
    frames = queue.Queue(maxsize=8)

    def write_frames():
        while True:
            item = frames.get()
            if item is None:
                frames.task_done()
                return
            ppm, path = item
            try:
                save_frame_png(ppm, path)
            except Exception as e:
                append_profile_event(directory, "capture-error", str(e))
            finally:
                frames.task_done()

    frame_writer = threading.Thread(target=write_frames, daemon=True)
    frame_writer.start()

    def on_accessibility_event(event, _data=None):
        try:
            source = event.source
            application = source.get_application()
            application_name = application.get_name() if application else ""
            if app and app.lower() not in (application_name or "").lower():
                return
            source_desc = "%s:%s" % (source.get_role_name(),
                                       source.get_name() or "")
        except Exception:
            if app:
                return
            application_name = ""
            source_desc = "unknown"
        append_profile_event(
            directory, "a11y-event", event.type, source=source_desc,
            application=application_name,
            detail1=event.detail1, detail2=event.detail2,
            screenshot=latest["screenshot"])

    listener = Atspi.EventListener.new(on_accessibility_event)
    for event_type in ("object:", "window:", "document:"):
        listener.register(event_type)

    event_thread = threading.Thread(target=Atspi.event_main, daemon=True)
    event_thread.start()
    append_profile_event(directory, "profiler-start", "capture enabled",
                         interval_ms=interval_ms, app=app)
    previous = None
    frame_number = 0
    try:
        while running.is_set():
            loop_started = time.monotonic_ns()
            try:
                ppm, geometry, capture_started, capture_ended = \
                    capture_frame(app)
                digest = hashlib.sha256(ppm).hexdigest()
                if previous is None or digest != previous:
                    frame_number += 1
                    elapsed_ms = (capture_ended - start_mono) / 1_000_000
                    filename = "frame-%06d-%012.3fms.png" % (
                        frame_number, elapsed_ms)
                    frames.put((ppm, os.path.join(directory, filename)))
                    latest["screenshot"] = filename
                    append_profile_event(
                        directory,
                        "baseline" if previous is None else "visual-change",
                        "frame pixels changed" if previous else
                        "initial frame",
                        screenshot=filename, sha256=digest, geometry=geometry,
                        capture_started_monotonic_ns=capture_started,
                        capture_ended_monotonic_ns=capture_ended,
                        capture_duration_ms=(capture_ended - capture_started)
                        / 1_000_000)
                previous = digest
            except Exception as e:
                append_profile_event(directory, "capture-error", str(e))
            spent = (time.monotonic_ns() - loop_started) / 1_000_000_000
            running.wait(max(0, interval_ms / 1000 - spent))
    finally:
        frames.put(None)
        frames.join()
        append_profile_event(directory, "profiler-stop", "capture disabled")
        for event_type in ("object:", "window:", "document:"):
            listener.deregister(event_type)
        try:
            Atspi.event_quit()
        except Exception:
            pass
        state_now = read_profile_state()
        if state_now and state_now.get("pid") == os.getpid():
            try:
                os.unlink(PROFILE_STATE)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# flow runner

def run_flow(path, transcript=None):
    with open(path) as f:
        flow = json.load(f)
    steps = flow.get("steps", [])
    name = flow.get("name", os.path.basename(path))
    log_lines = []

    def log(line):
        print(line, flush=True)
        log_lines.append(line)

    log("flow %r: %d steps" % (name, len(steps)))
    failed = False
    for i, step in enumerate(steps, 1):
        do = step.get("do")
        t0 = time.time()
        desc = json.dumps({k: v for k, v in step.items() if k != "do"})
        try:
            profile_marker("flow-step-start", do, step=i, arguments=step)
            msg = run_step(step)
            profile_marker("flow-step-end", do, step=i)
            log("[%d/%d] %-8s %s  ok: %s (%.1fs)" % (
                i, len(steps), do, desc, msg, time.time() - t0))
        except SystemExit as e:
            log("[%d/%d] %-8s %s  FAILED (%.1fs)" % (
                i, len(steps), do, desc, time.time() - t0))
            shot = os.path.splitext(path)[0] + "-failed.png"
            try:
                act_snapshot(shot)
                log("failure screenshot: " + shot)
            except Exception:
                pass
            failed = True
            break
        time.sleep(float(step.get("sleep", 0.2)))
    verdict = "FAIL" if failed else "PASS"
    log("flow %r: %s" % (name, verdict))
    if transcript:
        with open(transcript, "w") as f:
            f.write("\n".join(log_lines) + "\n")
    sys.exit(1 if failed else 0)


def run_step(step):
    do = step.get("do")
    app = step.get("app")
    timeout = float(step.get("timeout", 8))
    if do == "exec":
        # string commands go through a shell so redirections and & behave
        # the way people writing flows expect
        subprocess.Popen(step["cmd"], shell=isinstance(step["cmd"], str),
                         start_new_session=True,
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        if step.get("wait_window"):
            return wait_condition("window", step["wait_window"], timeout)
        return "launched"
    if do == "click":
        return act_click(step.get("target") or (step["x"], step["y"]), app,
                         step.get("button", "left"),
                         step.get("double", False), timeout,
                         step.get("origin"))
    if do == "vision-click":
        return act_vision_click(step["target"], app, step.get("annotation"),
                                step.get("no_caption", False))
    if do == "vision-wait":
        return act_vision_wait(step["label"], app, step.get("annotation"),
                               timeout, step.get("min_elements"),
                               step.get("min_interactive"))
    if do == "move":
        return act_move(step.get("target") or (step["x"], step["y"]), app,
                        timeout)
    if do == "drag":
        return act_drag(step["from"], step["to"], app,
                        int(step.get("steps", 12)), timeout)
    if do == "slider":
        return act_slider(step["target"], step["value"], app, timeout)
    if do == "invoke":
        return act_invoke(step["target"], step.get("action"), app, timeout)
    if do == "type":
        return act_type(step["text"], step.get("enter", False),
                        step.get("tab", False), step.get("clear", False))
    if do == "key":
        combos = step["combo"]
        return act_key([combos] if isinstance(combos, str) else combos)
    if do == "wait":
        for kind in ("window", "gone-window", "selector", "gone", "label",
                     "focused", "settle"):
            if kind in step:
                return wait_condition(kind, step[kind], timeout, app)
        die("wait step needs one of window/gone-window/selector/gone/label/"
            "focused/settle")
    if do == "snapshot":
        return act_snapshot(step["file"])
    if do == "measure":
        values, first, second = measure(
            step["first"], step.get("second"), app, timeout,
            step.get("expect"))
        return format_measurement(values, first, second).replace("\n", "; ")
    if do == "profiler":
        op = step["op"]
        if op == "on":
            state = profile_start(step["directory"],
                                  float(step.get("interval_ms", 20)), app)
            return "profiler on -> %s (pid %d)" % (
                state["directory"], state["pid"])
        if op == "mark":
            event = profile_marker("mark", step.get("label", "flow mark"))
            if not event:
                die("profiler is not running")
            return "profile mark at %s" % event["timestamp"]
        if op == "off":
            state, counts = profile_stop(
                int(step.get("expect_visual", 0)),
                int(step.get("expect_a11y", 0)))
            return "profiler off -> %s; %s" % (
                state["directory"], ", ".join(
                    "%s=%d" % item for item in sorted(counts.items())))
        die("profiler flow op must be on, mark, or off")
    if do == "sleep":
        time.sleep(float(step["seconds"]))
        return "slept %gs" % float(step["seconds"])
    die("unknown flow step %r" % do)


# ---------------------------------------------------------------------------
# CLI

GUIDE = """\
ui — semantic desktop automation (sway + AT-SPI + wlpointer/wtype)

SEE the screen (always start here):
  ui inspect                 every visible window and widget, with the exact
                             selector to use and its on-screen center
  ui inspect --app demo      limit to apps/windows matching "demo"
  ui inspect --json          machine-readable version
  ui find 'button:Submit'    resolve a selector without acting on it

If AT-SPI is incomplete (custom canvas, Wine, custom rendering), use the
separate one-frame visual tool: `ui-vision inspect`, then `ui-vision click @N`.
Prefer this `ui` tool when accessibility is healthy because it exposes exact
roles, state, values, focus, and actions.

SELECTORS are 'role:Name' as printed by `ui inspect`, e.g.
  button:Submit   check box:Subscribe   slider:Volume   text:Name
  radio button:Green   page tab:Drag    label:Status
Name matching is case-insensitive (exact beats substring). If several widgets
match, the error lists them; append @N to pick one (e.g. 'text:@2').

ACT on widgets (each retries until the widget appears, default 5s):
  ui click 'button:Submit'            click a widget's center
  ui click 640 400                    click raw coordinates (last resort)
  ui click 'text:Name'                focus an entry, then:
  ui click 'text:Name' --origin 10 20 click using a known layer-shell origin
  ui type 'Sir Lancelot' --tab        type into the focused widget;
                                      --clear replaces existing content,
                                      --tab / --enter to move on
  ui key ctrl+a Delete                keyboard shortcuts / navigation
                                      (BackSpace, Tab, arrows, ctrl+shift+t)
  ui slider 'slider:Volume' 75        set a slider to an exact value
  ui drag '520,300' --to '760,410'    press-move-release (real drag)
  ui drag 'drawing area:Canvas+52,52' --to 'drawing area:Canvas+345,235'
                                      drag points can be widget-relative:
                                      'selector+dx,dy' offsets from the
                                      widget's top-left, so flows survive
                                      the window moving
  ui invoke 'menu item:Quit'          fire a widget's AT-SPI action directly —
                                      works for menus/popups that have no
                                      reliable on-screen coordinates
  ui move 'button:Reset'              just move the pointer

WAIT for the UI instead of sleeping:
  ui wait --window demo               a window exists (sway app_id/title)
  ui wait --label 'Saved:'            some visible label contains the text
  ui wait --selector 'button:OK'      a widget exists
  ui wait --gone 'dialog:'            a widget disappeared
  ui wait --focused 'text:Name'       a widget has keyboard focus
  ui wait --settle 300                no UI changes for 300ms
  (all take --timeout SECONDS, default 10)

VERIFY: ui inspect after acting — labels/values show the app's real state.
  ui snapshot /tmp/shot.png           screenshot for a visual check

MEASURE exact compositor-pixel geometry and assert layouts:
  ui measure 'panel:Left' 'panel:Right'
                                      bounds, edge deltas, gaps/overlaps;
                                      right/bottom edges are exclusive
  ui measure 'panel:Left' 'panel:Right' --expect gap_x=5 \
      --expect first.width=100         exits nonzero if either value differs

PROFILE UI timing (opt-in only; cursor motion is not recorded):
  ui profiler on /tmp/profile --app myapp --interval-ms 20
                                      start a detached frame + AT-SPI recorder
  ui profiler mark 'clicked Save'     add an exact timestamped marker
  ui profiler status                  show whether collection is active
  ui profiler off                     stop collection and print event counts
  ui profiler report /tmp/profile     timeline of semantic events and changed
                                      screenshots; JSONL retains nanoseconds
The interval is a sampling target, not false sub-sample precision. Use --app to
exclude unrelated windows and keep captures small. Output includes metadata,
events.jsonl, worker.log, and one PNG for each changed cursor-free frame.

RECORD a re-runnable test case while you work:
  ui record start /tmp/flow.json     every subsequent successful ui action is
                                     appended as a step
  ...do the task with ui commands...
  ui record stop
  ui run /tmp/flow.json              replay: PASS/(FAIL+screenshot) per step
Flow files are plain JSON: {"steps":[{"do":"click","target":"button:OK"},
{"do":"vision-click","target":"Save","app":"canvas-app"},
{"do":"vision-wait","label":"Saved","app":"canvas-app"},
{"do":"type","text":"hi","enter":true},{"do":"wait","label":"Saved"},
{"do":"exec","cmd":"myapp","wait_window":"myapp"},{"do":"slider","target":
"slider:Volume","value":75},{"do":"measure","first":"panel:A","second":
"panel:B","expect":{"gap_x":5}},{"do":"profiler","op":"on","directory":
"/tmp/p"},{"do":"profiler","op":"off","expect_visual":2}, ...]}
Hand-edit freely; add {"do":"wait",...} steps to make replays robust.

NOTES
  - Popup surfaces (open menus, combo dropdowns) have no reliable screen
    coordinates on wayland: use `ui click --origin X Y` when the surface origin
    is known, `ui invoke` for actions, or keyboard navigation (Down/Return).
  - Typing goes to the keyboard focus: click the entry first, and
    `ui wait --focused 'text:Name'` if unsure.
"""


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "_profile_worker":
        worker_parser = argparse.ArgumentParser(add_help=False)
        worker_parser.add_argument("command")
        worker_parser.add_argument("directory")
        worker_parser.add_argument("--interval-ms", type=float, default=20.0)
        worker_parser.add_argument("--app")
        worker_args = worker_parser.parse_args()
        profile_worker(worker_args.directory, worker_args.interval_ms,
                       worker_args.app)
        return

    ap = argparse.ArgumentParser(
        prog="ui", add_help=False,
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=GUIDE)
    ap.add_argument("--help", "-h", action="store_true")
    sub = ap.add_subparsers(dest="cmd")

    def common(p, timeout=5.0):
        p.add_argument("--app", help="limit to apps/windows matching this")
        p.add_argument("--timeout", type=float, default=timeout)

    p = sub.add_parser("inspect")
    p.add_argument("--app")
    p.add_argument("--json", action="store_true")
    p.add_argument("--all", action="store_true",
                   help="include hidden/unmapped widgets and containers")

    p = sub.add_parser("find")
    p.add_argument("selector")
    common(p, 0.1)

    p = sub.add_parser("click")
    p.add_argument("target", nargs="+",
                   help="selector, or two integers X Y")
    p.add_argument("--button", default="left",
                   choices=["left", "right", "middle"])
    p.add_argument("--double", action="store_true")
    p.add_argument("--origin", nargs=2, type=int, metavar=("X", "Y"),
                   help="known screen origin for a layer-shell frame")
    common(p)

    p = sub.add_parser("move")
    p.add_argument("target", nargs="+")
    common(p)

    p = sub.add_parser("drag")
    p.add_argument("frm", metavar="from", help="selector or 'x,y'")
    p.add_argument("--to", required=True, help="selector or 'x,y'")
    p.add_argument("--steps", type=int, default=12)
    common(p)

    p = sub.add_parser("slider")
    p.add_argument("target")
    p.add_argument("value", type=float)
    common(p)

    p = sub.add_parser("invoke")
    p.add_argument("target")
    p.add_argument("action", nargs="?")
    common(p)

    p = sub.add_parser("type")
    p.add_argument("text")
    p.add_argument("--enter", action="store_true")
    p.add_argument("--tab", action="store_true")
    p.add_argument("--clear", action="store_true",
                   help="select-all first, replacing existing content")

    p = sub.add_parser("key")
    p.add_argument("combos", nargs="+")

    p = sub.add_parser("wait")
    for opt in ("window", "gone-window", "selector", "gone", "label",
                "focused", "settle"):
        p.add_argument("--" + opt)
    common(p, 10.0)

    p = sub.add_parser("snapshot")
    p.add_argument("file", nargs="?",
                   default="/tmp/ui-snapshot.png")

    p = sub.add_parser("measure")
    p.add_argument("first")
    p.add_argument("second", nargs="?")
    p.add_argument("--expect", action="append", default=[],
                   metavar="KEY=INTEGER")
    p.add_argument("--json", action="store_true")
    common(p)

    p = sub.add_parser("profiler")
    p.add_argument("op", choices=["on", "off", "status", "mark", "report"])
    p.add_argument("value", nargs="?",
                   help="output directory for on/report; label for mark")
    p.add_argument("--interval-ms", type=float, default=20.0)
    p.add_argument("--app", help="capture only the matching app window")
    p.add_argument("--expect-visual", type=int, default=0)
    p.add_argument("--expect-a11y", type=int, default=0)

    p = sub.add_parser("record")
    p.add_argument("op", choices=["start", "stop", "status"])
    p.add_argument("file", nargs="?")

    p = sub.add_parser("run")
    p.add_argument("flow")
    p.add_argument("--transcript")

    args = ap.parse_args()
    if args.help or not args.cmd:
        ap.print_help()
        return

    if args.cmd == "inspect":
        cmd_inspect(args)
    elif args.cmd == "find":
        matches = find_widgets(args.selector, args.app)
        if not matches:
            die("no widget matches %r" % args.selector)
        for i, wd in enumerate(matches, 1):
            suffix = "@%d" % i if len(matches) > 1 else ""
            print("[%s%s] %s" % (fmt_selector(wd), suffix, wd.describe()))
    elif args.cmd == "click":
        target = parse_target(args.target)
        print(act_click(target, args.app, args.button, args.double,
                        args.timeout, args.origin))
        record_step(strip_none({"do": "click",
                                "target": target if isinstance(target, str)
                                else None,
                                "x": target[0] if isinstance(target, tuple)
                                else None,
                                "y": target[1] if isinstance(target, tuple)
                                else None,
                                "app": args.app,
                                "button": args.button if args.button != "left"
                                else None,
                                "double": args.double or None,
                                "origin": args.origin}))
    elif args.cmd == "move":
        target = parse_target(args.target)
        print(act_move(target, args.app, args.timeout))
    elif args.cmd == "drag":
        print(act_drag(args.frm, args.to, args.app, args.steps, args.timeout))
        record_step(strip_none({"do": "drag", "from": args.frm,
                                "to": args.to, "app": args.app}))
    elif args.cmd == "slider":
        print(act_slider(args.target, args.value, args.app, args.timeout))
        record_step(strip_none({"do": "slider", "target": args.target,
                                "value": args.value, "app": args.app}))
    elif args.cmd == "invoke":
        print(act_invoke(args.target, args.action, args.app, args.timeout))
        record_step(strip_none({"do": "invoke", "target": args.target,
                                "action": args.action, "app": args.app}))
    elif args.cmd == "type":
        print(act_type(args.text, args.enter, args.tab, args.clear))
        record_step(strip_none({"do": "type", "text": args.text,
                                "enter": args.enter or None,
                                "tab": args.tab or None,
                                "clear": args.clear or None}))
    elif args.cmd == "key":
        print(act_key(args.combos))
        record_step({"do": "key", "combo": args.combos})
    elif args.cmd == "wait":
        for kind in ("window", "gone_window", "selector", "gone", "label",
                     "focused", "settle"):
            val = getattr(args, kind)
            if val is not None:
                k = kind.replace("_", "-")
                print(wait_condition(k, val, args.timeout, args.app))
                record_step(strip_none({"do": "wait", k: val,
                                        "timeout": args.timeout
                                        if args.timeout != 10.0 else None,
                                        "app": args.app}))
                return
        die("wait needs one of --window/--gone-window/--selector/--gone/"
            "--label/--focused/--settle")
    elif args.cmd == "snapshot":
        print(act_snapshot(args.file))
    elif args.cmd == "measure":
        values, first, second = measure(
            args.first, args.second, args.app, args.timeout,
            parse_expectations(args.expect))
        if args.json:
            print(json.dumps(values, indent=2, sort_keys=True))
        else:
            print(format_measurement(values, first, second))
            if args.expect:
                print("pixel assertions: PASS (%s)" % ", ".join(args.expect))
    elif args.cmd == "profiler":
        if args.op == "on":
            if not args.value:
                die("profiler on needs an output directory")
            state = profile_start(args.value, args.interval_ms, args.app)
            print("profiler on -> %s (pid %d, target interval %.3fms%s)" % (
                state["directory"], state["pid"], state["interval_ms"],
                ", app=" + state["app"] if state["app"] else ""))
        elif args.op == "off":
            state, counts = profile_stop(args.expect_visual,
                                         args.expect_a11y)
            print("profiler off -> %s" % state["directory"])
            print("events: " + ", ".join(
                "%s=%d" % item for item in sorted(counts.items())))
        elif args.op == "status":
            state = read_profile_state()
            if state and process_alive(state.get("pid", -1)):
                print("profiler on -> %s (pid %d)" %
                      (state["directory"], state["pid"]))
            else:
                print("profiler off")
        elif args.op == "mark":
            event = profile_marker("mark", args.value or "manual mark")
            if not event:
                die("profiler is not running")
            print("marked %s at %s" % (event["detail"], event["timestamp"]))
        else:
            if not args.value:
                die("profiler report needs an output directory")
            print(profile_report(args.value))
    elif args.cmd == "record":
        if args.op == "start":
            if not args.file:
                die("record start needs a file path")
            path = os.path.abspath(args.file)
            with open(RECORD_STATE, "w") as f:
                f.write(path)
            if not os.path.exists(path):
                with open(path, "w") as f:
                    json.dump({"name": os.path.basename(path), "steps": []},
                              f, indent=2)
            print("recording ui actions to %s (ui record stop to end)" % path)
        elif args.op == "stop":
            path = record_target()
            try:
                os.unlink(RECORD_STATE)
            except OSError:
                pass
            print("recording stopped" + (" (%s)" % path if path else ""))
        else:
            path = record_target()
            print("recording to %s" % path if path else "not recording")
    elif args.cmd == "run":
        run_flow(args.flow, args.transcript)


def parse_target(parts):
    if len(parts) == 2 and all(p.lstrip("-").isdigit() for p in parts):
        return (int(parts[0]), int(parts[1]))
    return " ".join(parts)


def strip_none(d):
    return {k: v for k, v in d.items() if v is not None}


if __name__ == "__main__":
    main()
