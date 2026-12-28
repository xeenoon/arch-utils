#!/usr/bin/env python3
"""Opt in to native Dolphin defaults. Never run at login or when opening a folder."""

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

HOME = Path.home()
DATA = Path(os.getenv("XDG_DATA_HOME") or HOME / ".local/share")
RC = Path(os.getenv("XDG_CONFIG_HOME") or HOME / ".config") / "dolphinrc"
STATE = Path(os.getenv("XDG_STATE_HOME") or HOME / ".local/state")
BACKUP = STATE / "desktop-manager/backups/dolphin-appearance"
PALETTE = Path(__file__).resolve().parents[1] / "config/dolphin/DesktopInk.colors"
SCHEME = DATA / "color-schemes" / PALETTE.name
VIEW = DATA / "dolphin/view_properties/global/.directory"
DETAILS = b"[Dolphin]\nVersion=4\nViewMode=1\n"
COLOR = ("UiSettings", "ColorScheme", PALETTE.stem)
DEFAULTS = (
    COLOR,
    ("DetailsMode", "IconSize", "22"),
    ("DetailsMode", "PreviewSize", "22"),
    ("IconsMode", "TextWidthIndex", "2"),
    ("General", "ShowStatusBar", "FullWidth"),
)


def read(group, key, default=""):
    args = ["--file", RC, "--group", group, "--key", key, "--default", default]
    return subprocess.check_output(["kreadconfig6", *args], text=True, timeout=5).rstrip("\n")


def stock_view():
    # Never shadow a user's sorting, zoom, per-folder or dynamic view preferences.
    if VIEW.exists() or VIEW.is_symlink() or VIEW.parent.is_symlink():
        return False
    if read("General", "GlobalViewProps", "true") != "true":
        return False
    if read("General", "DynamicView", "false") != "false":
        return False
    # Dolphin 26 can store its default view in an xattr instead of .directory.
    if VIEW.parent.exists():
        for name in os.listxattr(VIEW.parent):
            if name.startswith("user.kde.fm.viewproperties"):
                for line in os.getxattr(VIEW.parent, name).splitlines():
                    if line not in (
                        b"[Dolphin]",
                        b"Version=4",
                        b"",
                    ) and not line.startswith(b"Timestamp="):
                        return False
    return True


def contents(path):
    return path.read_bytes() if path.exists() else None


def edit_config(before, changes, *, undo=False):
    """Let KConfig edit a private copy, then publish all keys together."""
    RC.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=RC.parent) as directory:
        staged = Path(directory) / RC.name
        if undo and before == contents(BACKUP / "applied"):
            # Exact restoration is safe only if Dolphin hasn't saved other changes.
            after = contents(BACKUP / RC.name)
            if after is not None:
                staged.write_bytes(after)
        else:
            if before is not None:
                staged.write_bytes(before)
            for group, key, value in changes:
                if undo and read(group, key) != value:
                    continue
                args = ["--file", staged, "--group", group, "--key", key]
                subprocess.run(
                    ["kwriteconfig6", *args, "--delete" if undo else value],
                    check=True,
                    timeout=5,
                )
            after = contents(staged)
        if after == before:
            return
        if RC.is_symlink() or contents(RC) != before:
            raise RuntimeError("Dolphin settings changed during setup. Try again.")
        if after is None:
            RC.unlink()
        else:
            if not undo:
                (BACKUP / "applied").write_bytes(after)
            staged.chmod(RC.stat().st_mode & 0o777 if RC.exists() else 0o600)
            staged.replace(RC)


def apply(preview):
    if BACKUP.exists():
        print(f"Already applied. Original settings in {BACKUP}")
        return
    before = contents(RC)
    changes = [(g, k, v) for g, k, v in DEFAULTS if read(g, k, "<unset>") == "<unset>"]
    files = {}
    if COLOR in changes:
        if SCHEME.is_symlink() or (SCHEME.exists() and SCHEME.read_bytes() != PALETTE.read_bytes()):
            raise RuntimeError(f"Preserving an existing colour scheme at {SCHEME}")
        if not SCHEME.exists():
            files[SCHEME] = PALETTE.read_bytes()
    if stock_view():
        files[VIEW] = DETAILS
    if not changes and not files:
        print("No defaults to add.")
        return
    for group, key, value in changes:
        print(f"{RC} [{group}] {key}={value}")
    for path in files:
        print(f"Create {path}")
    if preview:
        return

    BACKUP.mkdir(mode=0o700, parents=True)
    print(f"Backup in {BACKUP}")
    try:
        if before is not None:
            (BACKUP / RC.name).write_bytes(before)
        (BACKUP / "changes.json").write_text(json.dumps(changes))
        for path, data in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(data)
            (BACKUP / path.name).write_bytes(data)
        edit_config(before, changes)
    except Exception:
        remove_installed_files()
        raise


def remove_installed_files():
    for path in (SCHEME, VIEW):
        installed = BACKUP / path.name
        if (
            installed.is_file()
            and not path.is_symlink()
            and contents(path) == installed.read_bytes()
        ):
            path.unlink()
    archive = BACKUP.with_name(f"dolphin-{datetime.now():%Y%m%d-%H%M%S-%f}")
    BACKUP.rename(archive)
    print(f"Backup retained in {archive}")


def undo():
    if not BACKUP.exists():
        print("No active Dolphin appearance backup.")
        return
    if RC.exists() and (BACKUP / "applied").exists():
        edit_config(contents(RC), json.loads((BACKUP / "changes.json").read_text()), undo=True)
    remove_installed_files()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--preview", action="store_true", help="show changes without writing")
    actions.add_argument("--apply", action="store_true", help="back up and add missing defaults")
    actions.add_argument("--undo", action="store_true", help="remove unchanged defaults")
    args = parser.parse_args()
    if RC.is_symlink():
        raise RuntimeError(f"Preserving symlinked settings at {RC}")
    if args.undo:
        undo()
    else:
        apply(args.preview)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
