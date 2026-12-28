"""Validated remaps of the desktop's default-mode Sway bindings."""

import getpass
import glob
import json
import os
import re
import shlex
import string
import subprocess
from pathlib import Path

from .settings import ROOT, SLOTS, sway, write_atomic

SHORTCUTS = ROOT / "shortcuts.conf"
SWAY = Path.home() / ".config/sway"
TEMPLATE = Path(__file__).resolve().parents[1] / "config/sway/config"
SYSTEM_INCLUDES = Path("/etc/sway/config.d")
INCLUDE = "include ~/.config/desktop-manager/shortcuts.conf"
INSTALL = "~/.local/share/desktop-manager/current"
HEADER = "# Desktop Manager shortcuts v1 · "
MODIFIERS = {"Mod4": "Super", "Control": "Ctrl", "Mod1": "Alt", "Shift": "Shift"}
MOUSE = {"button8": "Mouse back", "button9": "Mouse forward", "button2": "Middle click"}
MEDIA = {
    "XF86AudioMute": "Mute audio",
    "XF86AudioLowerVolume": "Volume down",
    "XF86AudioRaiseVolume": "Volume up",
    "XF86AudioMicMute": "Mute microphone",
    "XF86MonBrightnessDown": "Brightness down",
    "XF86MonBrightnessUp": "Brightness up",
}
SPECIAL = {**{f"F{i}": f"F{i}" for i in range(1, 25)}, "Print": "Print Screen", **MEDIA}
KEYS = {
    **{s: s.upper() for s in string.ascii_lowercase + string.digits},
    "Return": "Enter",
    "space": "Space",
    "Tab": "Tab",
    "BackSpace": "Backspace",
    "Left": "Left",
    "Right": "Right",
    "Up": "Up",
    "Down": "Down",
    "Insert": "Insert",
    "Delete": "Delete",
    "Home": "Home",
    "End": "End",
    "Prior": "Page Up",
    "Next": "Page Down",
    "minus": "−",
    "equal": "=",
    "comma": ",",
    "period": ".",
    "slash": "/",
    "backslash": "\\",
    "bracketleft": "[",
    "bracketright": "]",
    "semicolon": ";",
    "apostrophe": "'",
    "grave": "`",
    **SPECIAL,
}
# Use the original chord as the stable identifier. Commands and Sway flags
# come only from our shipped config, never from the preferences file.
GROUPS = {
    "Windows": {
        "Mod4+Shift+q": "Close window",
        "Mod4+f": "Toggle fullscreen",
        "Mod4+Shift+space": "Toggle floating",
        "Mod4+Tab": "Window overview",
        "Mod4+r": "Enter resize mode",
        "Mod4+Shift+minus": "Move to scratchpad",
        "Mod4+minus": "Show scratchpad",
        "Mod4+a": "Focus parent",
        "Mod4+b": "Split horizontally",
        "Mod4+Shift+v": "Split vertically",
        "Mod4+s": "Stack windows",
        "Mod4+w": "Show tabs",
        "Mod4+e": "Toggle split layout",
        **{f"Mod4+{key}": f"Focus {key.lower()}" for key in ("Left", "Right", "Up", "Down")},
        **{
            f"Mod4+Shift+{key}": f"Move window {key.lower()}"
            for key in ("Left", "Right", "Up", "Down")
        },
    },
    "Apps": {
        "Mod4+i": "Settings",
        "Mod4+Shift+g": "App gallery",
        "Mod4+q": "Quick apps",
        "Mod4+p": "Displays",
        "Mod4+Return": "Terminal",
        "Mod4+c": "Browser",
        "Mod4+space": "App launcher",
        "Mod4+d": "Command launcher",
        "Mod4+v": "Clipboard",
        **{f"Mod4+F{i}": f"Launch quick app {i}" for i in range(1, SLOTS + 1)},
    },
    "Workspaces": {
        **{f"Mod4+{i % 10}": f"Switch to workspace {i}" for i in range(1, 11)},
        **{f"Mod4+Shift+{i % 10}": f"Move to workspace {i}" for i in range(1, 11)},
    },
    "System": {
        "Mod4+l": "Lock screen",
        "Print": "Take a screenshot",
        "Mod4+Shift+s": "Record screen",
        **MEDIA,
        "Mod4+Shift+c": "Reload Sway",
        "Mod4+Shift+e": "Show exit confirmation",
    },
}
ACTIONS = {key: title for group in GROUPS.values() for key, title in group.items()}
LABELS = MODIFIERS | KEYS | MOUSE


def display(chord):
    return " + ".join(LABELS[part] for part in chord.split("+"))


def validate(changes):
    if not isinstance(changes, dict) or not changes.keys() <= ACTIONS.keys():
        raise ValueError("Unknown shortcut action")
    used = {}
    for action, title in ACTIONS.items():
        chord = changes.get(action, action)
        if not isinstance(chord, str) or not chord:
            raise ValueError("Expected a shortcut")
        *mods, key = chord.split("+")
        if mods != [mod for mod in MODIFIERS if mod in mods] or (
            key not in KEYS and key not in MOUSE
        ):
            raise ValueError("Unsupported key or modifier")
        if "Mod4" in mods and "Control" in mods:
            raise ValueError("Super + Ctrl opens the desktop picker.")
        if key not in SPECIAL and key not in ("button8", "button9") and not set(mods) - {"Shift"}:
            raise ValueError("Add Super, Ctrl or Alt to keep ordinary typing and clicks available.")
        if chord in used:
            raise ValueError(f"{display(chord)} is assigned to {used[chord]} and {title}.")
        used[chord] = title


def bindings():
    """Read only the ordinary, named shortcuts in the trusted template."""
    result = {}
    for line in TEMPLATE.read_text().splitlines():
        match = re.fullmatch(r"\s*bindsym (?:(--no-repeat|--locked) )?(\S+) (.+)", line)
        if match:
            flag, key, command = match.groups()
            key = key.replace("$mod", "Mod4")
            if key in ACTIONS:
                result[key] = (flag, command.replace("__REPO_DIR__", "$desktop_manager"))
    if result.keys() != ACTIONS.keys():
        raise ValueError("The desktop shortcut list does not match the Sway configuration.")
    return result


def commands(previous, changes):
    validate(previous)
    validate(changes)
    source = bindings()
    remove, add = [], []
    for action in ACTIONS:
        old, new = previous.get(action, action), changes.get(action, action)
        if old == new:
            continue
        flag, command = source[action]
        old_flags = "--locked " if flag == "--locked" else ""
        new_flags = f"{flag} " if flag else ""
        if old.split("+")[-1] in MOUSE:
            old_flags += "--whole-window "
        if new.split("+")[-1] in MOUSE:
            new_flags += "--whole-window "
        remove.append(f"unbindsym {old_flags}{old}")
        add.append(f"bindsym {new_flags}{new} {command}")
    return remove + add


def render(changes):
    return (
        HEADER
        + json.dumps(changes, sort_keys=True)
        + "\n"
        + "".join(line + "\n" for line in commands({}, changes))
    )


def load():
    try:
        text = SHORTCUTS.read_text()
    except FileNotFoundError:
        return {}
    if text.startswith(HEADER):
        try:
            changes = json.loads(text[len(HEADER) :].split("\n", 1)[0])
            if text == render(changes):
                return changes
        except ValueError:
            pass
    raise ValueError("Unexpected shortcuts.conf contents. Move the file aside and reload Sway.")


def personal_bindings():
    """Reserve explicit personal bindings, following ordinary includes without running shell code."""
    seen, reserved = set(), set()
    variables = {"$mod": "Mod4"}
    aliases = {name.lower(): name for name in LABELS}
    aliases.update(
        super="Mod4",
        ctrl="Control",
        alt="Mod1",
        btn_middle="button2",
        btn_side="button8",
        btn_extra="button9",
        page_up="Prior",
        page_down="Next",
    )

    def expand(value):
        return re.sub(r"\$[\w-]+", lambda match: variables.get(match[0], match[0]), value)

    def read(path):
        if path in seen or not path.is_file():
            return
        seen.add(path)
        if len(seen) > 128 or path.stat().st_size > 1024 * 1024:
            raise ValueError("Sway includes are too large to check safely.")
        for line in path.read_text().replace("\\\n", " ").splitlines():
            line = line.strip()
            if not re.match(r"(?:(?:un)?bindsym|include|set)\s", line):
                continue
            parts = shlex.split(line, comments=True)
            if len(parts) < 2:
                continue
            if parts[0] == "set":
                variables[parts[1]] = expand(" ".join(parts[2:]))
            elif parts[0] == "include":
                for item in parts[1:]:
                    item = os.path.expanduser(os.path.expandvars(expand(item)))
                    if "$" in item or "`" in item:
                        raise ValueError("Unable to check a dynamic Sway include safely.")
                    pattern = path.parent / item
                    for name in sorted(glob.glob(str(pattern))):
                        read(Path(name).resolve())
            else:
                chord = next((part for part in parts[1:] if not part.startswith("--")), "")
                chord = expand(chord)
                if "$" in chord or " " in chord or chord == "{":
                    raise ValueError("Unable to check a personal Sway shortcut safely.")
                *mods, key = [aliases.get(part.lower(), part) for part in chord.split("+")]
                reserved.add("+".join([mod for mod in MODIFIERS if mod in mods] + [key]))

    for name in ("outputs", "workspaces"):
        read(SWAY / name)
    for path in sorted(SYSTEM_INCLUDES.glob("*")):
        read(path)
    read(SWAY / "local.conf")
    if getpass.getuser() == "sandbox":
        # sandbox-bindings.sh owns these after load, including their Alt variants.
        reserved.update(
            f"{mod}+{key}" for mod in ("Mod4", "Mod1") for key in ["Return", "c", *string.digits]
        )
    return reserved


def _query(topic, field):
    reply = sway("-t", topic)
    if not reply or not isinstance(reply, dict) or not isinstance(reply.get(field), str):
        raise RuntimeError(f"Unexpected Sway reply to {topic}")
    return reply[field]


def _directives(text):
    return [
        line.strip()
        for line in text.splitlines()
        if re.match(
            r"\s*(?:set|include|mode|floating_modifier|(?:un)?bind\w+)\s", line, re.IGNORECASE
        )
    ]


def _runtime_root():
    active = _directives(_query("get_config", "config"))
    error = "Load the current Desktop Manager Sway configuration before applying."
    if "set $mod Mod4" not in active:
        raise RuntimeError(error)
    if INCLUDE in active:
        # The include alone does not establish that these are our bindings.
        # Use the loaded install path only for comparison, never in IPC.
        prefix = "set $desktop_manager "
        root = Path(next((line[len(prefix) :] for line in active if line.startswith(prefix)), ""))
        installed = active
    else:
        # A fresh deployment can precede the next Sway reload. Accept only the
        # previous desktop map, with exactly the new variable and include missing.
        root = Path(INSTALL).expanduser()
        path = SWAY / "config"
        if _query("get_version", "loaded_config_file_name") != str(path) or not path.is_file():
            raise RuntimeError(error)
        installed = _directives(path.read_text())
    if not root.is_absolute() or root.resolve() != TEMPLATE.parents[2]:
        raise RuntimeError(error)
    expected = _directives(TEMPLATE.read_text().replace("__REPO_DIR__", str(root)))
    # build.sh renders one of two terminal/browser definitions.
    optional = ("set $term ", "set $browser ")
    if any(sum(line.startswith(prefix) for line in installed) != 1 for prefix in optional):
        raise RuntimeError(error)
    if installed != [
        line for line in expected if not line.startswith(optional) or line in installed
    ]:
        raise RuntimeError(error)
    if INCLUDE in active:
        return "$desktop_manager"
    additions = {f"set $desktop_manager {root}", INCLUDE}
    if active != [line for line in installed if line not in additions]:
        raise RuntimeError(error)
    return INSTALL


def defaults(saved, reserved):
    """Keep personal overrides and any remaps whose default they now occupy."""
    keep = {k: v for k, v in saved.items() if k in reserved or v in reserved}
    for key in list(keep.values()):
        while key in saved and key not in keep:
            keep[key] = saved[key]
            key = saved[key]
    return keep


def save(previous, changes):
    """Change only affected bindings. Sway reloads the include before personal overrides."""
    update = commands(previous, changes)
    if not update:
        return
    if load() != previous or SHORTCUTS.is_symlink():
        raise ValueError("Shortcuts changed elsewhere. Reopen Settings before applying.")
    reserved = personal_bindings()
    for action, title in ACTIONS.items():
        old, new = previous.get(action, action), changes.get(action, action)
        if old != new and reserved.intersection({action, old, new}):
            raise ValueError(f"{title} conflicts with a personal Sway binding.")
    root = _runtime_root()
    if _query("get_binding_state", "name") != "default":
        raise RuntimeError("Leave resize or another Sway mode before applying shortcuts.")
    text = render(changes)
    try:
        sway("; ".join(update).replace("$desktop_manager", root))
        if load() != previous or SHORTCUTS.is_symlink():
            raise ValueError("Shortcuts changed while applying. Reopen Settings.")
        write_atomic(SHORTCUTS, text)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        # A rejected IPC batch can still have applied some of its commands.
        try:
            rollback = "; ".join(commands(changes, previous))
            sway(rollback.replace("$desktop_manager", root))
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
            raise RuntimeError(
                "Could not restore all shortcuts. Reload Sway to recover."
            ) from error
        raise
