#!/usr/bin/env python3
"""Readiness checks and guarded setup for exact whole-system resume.

The power menu can expose hibernate immediately, but it must not pretend that
the action is safe when the host has only zram or an unencrypted resume area.
This helper provides a machine-readable preflight and an intentionally strict
swapfile installer for hosts whose root filesystem is already encrypted.

It never hibernates the machine itself.  The destructive transition remains a
separate, explicit ``systemctl hibernate`` action in the power menu.
"""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import Any


ZERO_RESUME_VALUES = {"", "0:0", "0:0\n"}
DEFAULT_SWAPFILE = Path("/swapfile")


def _read(path: str | Path, default: str = "") -> str:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return default


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, text=True, capture_output=True, check=False)


def parse_memtotal_kib(meminfo: str) -> int:
    match = re.search(r"^MemTotal:\s+(\d+)\s+kB\s*$", meminfo, re.MULTILINE)
    return int(match.group(1)) if match else 0


def parse_proc_swaps(text: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 5:
            continue
        name, kind, size_kib, used_kib, priority = fields[:5]
        try:
            size = int(size_kib) * 1024
            used = int(used_kib) * 1024
            prio = int(priority)
        except ValueError:
            continue
        rows.append(
            {
                "name": name,
                "type": kind,
                "size_bytes": size,
                "used_bytes": used,
                "priority": prio,
                "persistent": not name.startswith("/dev/zram"),
            }
        )
    return rows


def root_mount() -> dict[str, str]:
    result = _run(["findmnt", "-J", "-o", "SOURCE,FSTYPE,OPTIONS", "/"])
    if result.returncode != 0:
        return {"source": "", "fstype": "", "options": ""}
    try:
        filesystems = json.loads(result.stdout).get("filesystems", [])
        entry = filesystems[0]
    except (ValueError, IndexError, KeyError, TypeError):
        return {"source": "", "fstype": "", "options": ""}
    return {
        "source": str(entry.get("source", "")),
        "fstype": str(entry.get("fstype", "")),
        "options": str(entry.get("options", "")),
    }


def block_stack(source: str) -> list[dict[str, str]]:
    if not source.startswith("/dev/"):
        return []
    result = _run(["lsblk", "-s", "-J", "-o", "PATH,TYPE,FSTYPE", source])
    if result.returncode != 0:
        return []
    try:
        roots = json.loads(result.stdout).get("blockdevices", [])
    except ValueError:
        return []
    output: list[dict[str, str]] = []

    def walk(nodes: list[dict[str, Any]]) -> None:
        for node in nodes:
            output.append(
                {
                    "path": str(node.get("path", "")),
                    "type": str(node.get("type", "")),
                    "fstype": str(node.get("fstype", "")),
                }
            )
            walk(node.get("children") or [])

    walk(roots)
    return output


def filesystem_is_encrypted(source: str, stack: list[dict[str, str]]) -> bool:
    if source.startswith("/dev/mapper/"):
        return True
    return any(
        item.get("type") == "crypt" or item.get("fstype") in {"crypto_LUKS", "BitLocker"}
        for item in stack
    )


def login1_capability(property_name: str) -> str:
    result = _run(
        [
            "busctl",
            "call",
            "org.freedesktop.login1",
            "/org/freedesktop/login1",
            "org.freedesktop.login1.Manager",
            property_name,
        ]
    )
    if result.returncode != 0:
        return "unknown"
    match = re.search(r'"([^"]+)"', result.stdout)
    return match.group(1) if match else result.stdout.strip()


def inspect_host() -> dict[str, Any]:
    state_tokens = _read("/sys/power/state").split()
    disk_modes = _read("/sys/power/disk").split()
    image_size = int(_read("/sys/power/image_size", "0") or "0")
    memtotal = parse_memtotal_kib(_read("/proc/meminfo")) * 1024
    swaps = parse_proc_swaps(_read("/proc/swaps"))
    persistent = [entry for entry in swaps if entry["persistent"]]
    root = root_mount()
    stack = block_stack(root["source"])
    root_encrypted = filesystem_is_encrypted(root["source"], stack)
    resume = _read("/sys/power/resume")
    resume_offset = _read("/sys/power/resume_offset", "0")
    persistent_capacity = max((entry["size_bytes"] for entry in persistent), default=0)
    hibernate_supported = "disk" in state_tokens
    capacity_ok = persistent_capacity >= image_size > 0
    resume_configured = resume not in ZERO_RESUME_VALUES
    login1 = {
        "hibernate": login1_capability("CanHibernate"),
        "hybrid_sleep": login1_capability("CanHybridSleep"),
        "suspend_then_hibernate": login1_capability("CanSuspendThenHibernate"),
    }
    hibernate_authorized = login1["hibernate"] in {"yes", "challenge"}
    exact_ready = (
        hibernate_supported
        and capacity_ok
        and resume_configured
        and root_encrypted
        and hibernate_authorized
    )
    suggested_size = max(16 * 1024**3, math.ceil(memtotal / 1024**3) * 1024**3)

    blockers: list[str] = []
    if not hibernate_supported:
        blockers.append("kernel does not expose the disk sleep state")
    if not persistent:
        blockers.append("there is no persistent disk-backed swap target")
    elif not capacity_ok:
        blockers.append("the persistent swap target is smaller than the current image limit")
    if not resume_configured:
        blockers.append("the running kernel has no resume device configured")
    if not root_encrypted:
        blockers.append("the root filesystem is not encrypted; a root swapfile would expose RAM secrets")
    if not hibernate_authorized:
        blockers.append(
            f"logind reports hibernate capability {login1['hibernate']!r} instead of 'yes' or 'challenge'"
        )

    return {
        "schema": 1,
        "hibernate_supported": hibernate_supported,
        "disk_modes": disk_modes,
        "login1": login1,
        "memory_bytes": memtotal,
        "image_limit_bytes": image_size,
        "suggested_swap_bytes": suggested_size,
        "swaps": swaps,
        "persistent_swap_capacity_bytes": persistent_capacity,
        "resume_device": resume,
        "resume_offset": resume_offset,
        "root": {**root, "encrypted": root_encrypted, "block_stack": stack},
        "exact_resume_ready": exact_ready,
        "blockers": blockers,
    }


def human_size(value: int) -> str:
    if value <= 0:
        return "0 B"
    units = ["B", "KiB", "MiB", "GiB", "TiB"]
    size = float(value)
    for unit in units:
        if size < 1024 or unit == units[-1]:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TiB"


def print_report(report: dict[str, Any]) -> None:
    status = "READY" if report["exact_resume_ready"] else "NOT READY"
    print(f"Exact hibernation: {status}")
    print(f"RAM: {human_size(report['memory_bytes'])}")
    print(f"Current image limit: {human_size(report['image_limit_bytes'])}")
    print(f"Suggested encrypted swap: {human_size(report['suggested_swap_bytes'])}")
    root = report["root"]
    print(f"Root: {root['source']} ({root['fstype']}), encrypted={root['encrypted']}")
    print(f"Resume device: {report['resume_device'] or 'none'}")
    if report["blockers"]:
        print("Blockers:")
        for blocker in report["blockers"]:
            print(f"  - {blocker}")


def _require_root() -> None:
    if os.geteuid() != 0:
        raise RuntimeError("installation requires root; rerun this subcommand with sudo")


def _ensure_regular_file_target(path: Path) -> None:
    if path.exists() and not path.is_file():
        raise RuntimeError(f"refusing non-regular swapfile target: {path}")
    parent = path.parent
    if not parent.exists() or not parent.is_dir():
        raise RuntimeError(f"swapfile parent does not exist: {parent}")


def first_filefrag_offset(path: Path) -> int:
    result = _run(["filefrag", "-v", str(path)])
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "filefrag failed")
    # First extent line resembles: " 0: 0.. 123: 456.. 579: ..."
    match = re.search(r"^\s*0:\s+\d+\.\.\s*\d+:\s+(\d+)\.\.", result.stdout, re.MULTILINE)
    if not match:
        raise RuntimeError("could not determine swapfile physical offset")
    physical_block = int(match.group(1))
    block_result = _run(["stat", "-f", "-c", "%S", str(path)])
    if block_result.returncode != 0 or not block_result.stdout.strip().isdigit():
        raise RuntimeError("could not determine swapfile filesystem block size")
    filesystem_block_size = int(block_result.stdout.strip())
    page_size = int(os.sysconf("SC_PAGE_SIZE"))
    byte_offset = physical_block * filesystem_block_size
    if byte_offset % page_size:
        raise RuntimeError("swapfile physical offset is not page aligned")
    return byte_offset // page_size


def _append_unique_line(path: Path, line: str) -> None:
    existing = _read(path)
    if line in existing.splitlines():
        return
    with path.open("a", encoding="utf-8") as handle:
        if existing and not existing.endswith("\n"):
            handle.write("\n")
        handle.write(line + "\n")


def ensure_kernel_arguments(text: str, arguments: list[str]) -> str:
    tokens = text.split()
    keys = {argument.split("=", 1)[0] for argument in arguments}
    tokens = [token for token in tokens if token.split("=", 1)[0] not in keys]
    tokens.extend(arguments)
    return " ".join(tokens) + "\n"


def ensure_resume_hook(text: str) -> str:
    match = re.search(r"^[ \t]*HOOKS=\(([^)]*)\)[ \t]*$", text, re.MULTILINE)
    if not match:
        raise RuntimeError("could not find a simple HOOKS=(...) declaration in mkinitcpio.conf")
    hooks = match.group(1).split()
    hooks = [hook for hook in hooks if hook != "resume"]
    if "filesystems" not in hooks:
        raise RuntimeError("mkinitcpio HOOKS has no filesystems hook")
    insert_at = hooks.index("filesystems")
    hooks.insert(insert_at, "resume")
    replacement = "HOOKS=(" + " ".join(hooks) + ")"
    return text[: match.start()] + replacement + text[match.end() :]


def _atomic_root_file(path: Path, body: str) -> Path:
    backup = path.with_name(path.name + ".wifi-popup.bak")
    if not backup.exists():
        shutil.copy2(path, backup)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent, text=True)
    try:
        current_mode = stat.S_IMODE(path.stat().st_mode)
        os.fchmod(fd, current_mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return backup


def install_swapfile(path: Path, size_gib: int) -> dict[str, Any]:
    """Install a resume swapfile, but only on an already encrypted root.

    A plaintext escape hatch is deliberately absent.  This tool is used for a
    feature whose explicit purpose includes persisting Incognito memory.
    """

    _require_root()
    report = inspect_host()
    if not report["root"]["encrypted"]:
        raise RuntimeError(
            "refusing to create a hibernation swapfile on unencrypted root; "
            "create/enroll a LUKS resume partition first"
        )
    _ensure_regular_file_target(path)
    if size_gib < 8:
        raise RuntimeError("hibernation swapfile must be at least 8 GiB")
    if path.exists():
        raise RuntimeError(f"refusing to overwrite existing file: {path}")

    subprocess.run(["fallocate", "-l", f"{size_gib}G", str(path)], check=True)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    subprocess.run(["mkswap", str(path)], check=True)
    _append_unique_line(Path("/etc/fstab"), f"{path} none swap defaults 0 0")
    subprocess.run(["swapon", str(path)], check=True)

    source = report["root"]["source"]
    uuid_result = _run(["findmnt", "-no", "UUID", "/"])
    root_uuid = uuid_result.stdout.strip()
    if not root_uuid:
        raise RuntimeError("could not determine root filesystem UUID")
    offset = first_filefrag_offset(path)
    kernel_cmdline = Path("/etc/kernel/cmdline")
    mkinitcpio_conf = Path("/etc/mkinitcpio.conf")
    if not kernel_cmdline.is_file() or not mkinitcpio_conf.is_file():
        raise RuntimeError("expected /etc/kernel/cmdline and /etc/mkinitcpio.conf")
    arguments = [f"resume=UUID={root_uuid}", f"resume_offset={offset}"]
    new_cmdline = ensure_kernel_arguments(_read(kernel_cmdline), arguments)
    new_mkinitcpio = ensure_resume_hook(mkinitcpio_conf.read_text(encoding="utf-8"))
    cmdline_backup = _atomic_root_file(kernel_cmdline, new_cmdline)
    mkinitcpio_backup = _atomic_root_file(mkinitcpio_conf, new_mkinitcpio)
    try:
        subprocess.run(["mkinitcpio", "-P"], check=True)
    except BaseException:
        # Revert boot configuration.  The swapfile remains valid ordinary swap,
        # but the host will not claim exact-resume readiness.
        shutil.copy2(cmdline_backup, kernel_cmdline)
        shutil.copy2(mkinitcpio_backup, mkinitcpio_conf)
        raise
    return {
        "installed": True,
        "path": str(path),
        "size_gib": size_gib,
        "root_source": source,
        "root_uuid": root_uuid,
        "resume_offset": offset,
        "kernel_arguments": arguments,
        "backups": [str(cmdline_backup), str(mkinitcpio_backup)],
        "next": ["reboot once and rerun hibernate_setup.py check before testing hibernate"],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="inspect exact-resume readiness without changing anything")
    check.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    install = sub.add_parser(
        "install-encrypted-root-swapfile",
        help="guarded installer; refuses hosts whose root is not already encrypted",
    )
    install.add_argument("--path", type=Path, default=DEFAULT_SWAPFILE)
    install.add_argument("--size-gib", type=int, default=16)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "check":
            report = inspect_host()
            if args.json:
                print(json.dumps(report, indent=2, sort_keys=True))
            else:
                print_report(report)
            return 0 if report["exact_resume_ready"] else 1
        result = install_swapfile(args.path, args.size_gib)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"hibernate-setup: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
