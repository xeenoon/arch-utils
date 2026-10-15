#!/usr/bin/env python3
"""Per-process CPU/memory sampling from /proc, for the processes popup.

A :class:`ProcessSampler` keeps the previous jiffie snapshot so each
:meth:`ProcessSampler.sample` returns CPU% as the share of wall-clock
CPU time the process used between the two calls — the same model
Windows Task Manager and ``top`` use, normalised so 100% means every
logical CPU fully busy.

Kept separate from the GTK popup so the arithmetic is unit-testable
without a display (see tests/test_process_list.py).
"""

from __future__ import annotations

import os
from dataclasses import dataclass


CLK_TCK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
PAGE_SIZE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
try:
    NCPU = len(os.sched_getaffinity(0))
except (AttributeError, OSError):
    NCPU = os.cpu_count() or 1


@dataclass
class ProcessInfo:
    pid: int
    name: str
    cpu_percent: float
    mem_bytes: int
    user: str = ""


def total_cpu_jiffies(proc_stat_text: str) -> int:
    """Sum of the fields on the aggregate ``cpu`` line of /proc/stat."""
    for line in proc_stat_text.splitlines():
        if line.startswith("cpu "):
            return sum(int(value) for value in line.split()[1:])
    return 0


def parse_proc_stat(stat_text: str) -> tuple[str, int]:
    """Return (comm, utime+stime jiffies) from a /proc/<pid>/stat line.

    comm can hold spaces and parentheses, so split on the last ')': the
    numeric fields all live after it. utime/stime are fields 14/15 in
    the 1-indexed layout, i.e. indices 11/12 counting from the field
    right after comm.
    """
    open_paren = stat_text.find("(")
    close_paren = stat_text.rfind(")")
    comm = stat_text[open_paren + 1:close_paren]
    rest = stat_text[close_paren + 2:].split()
    # rest[0] is state; utime is field 14 -> rest index 11, stime index 12.
    utime = int(rest[11])
    stime = int(rest[12])
    return comm, utime + stime


def _read(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as handle:
        return handle.read()


class ProcessSampler:
    """Stateful sampler: call :meth:`sample` repeatedly to get CPU deltas."""

    def __init__(self, proc_root: str = "/proc"):
        self.proc_root = proc_root
        self._prev_proc: dict[int, int] = {}
        self._prev_total: int = 0
        self._uid_names: dict[int, str] = {}

    def _username(self, uid: int) -> str:
        if uid not in self._uid_names:
            try:
                import pwd
                self._uid_names[uid] = pwd.getpwuid(uid).pw_name
            except (KeyError, ImportError):
                self._uid_names[uid] = str(uid)
        return self._uid_names[uid]

    def _pids(self) -> list[int]:
        pids = []
        for entry in os.listdir(self.proc_root):
            if entry.isdigit():
                pids.append(int(entry))
        return pids

    def sample(self) -> list[ProcessInfo]:
        """Return every readable process, sorted by CPU% descending."""
        try:
            total = total_cpu_jiffies(_read(f"{self.proc_root}/stat"))
        except OSError:
            total = self._prev_total
        total_delta = total - self._prev_total
        # NCPU * 100 spread across the whole busy delta; guard the first
        # call (delta 0) so we don't divide by zero.
        scale = (NCPU * 100.0 / total_delta) if total_delta > 0 else 0.0

        infos: list[ProcessInfo] = []
        current: dict[int, int] = {}
        for pid in self._pids():
            base = f"{self.proc_root}/{pid}"
            try:
                comm, proc_jiffies = parse_proc_stat(_read(f"{base}/stat"))
            except (OSError, ValueError, IndexError):
                continue  # process vanished or unreadable between listdir/read
            current[pid] = proc_jiffies
            delta = proc_jiffies - self._prev_proc.get(pid, proc_jiffies)
            cpu_percent = max(0.0, delta * scale)

            mem_bytes = 0
            try:
                resident_pages = int(_read(f"{base}/statm").split()[1])
                mem_bytes = resident_pages * PAGE_SIZE
            except (OSError, ValueError, IndexError):
                pass

            user = ""
            try:
                user = self._username(os.stat(base).st_uid)
            except OSError:
                pass

            infos.append(ProcessInfo(pid, comm, cpu_percent, mem_bytes, user))

        self._prev_proc = current
        self._prev_total = total
        infos.sort(key=lambda info: (info.cpu_percent, info.mem_bytes),
                   reverse=True)
        return infos


def format_bytes(num: int) -> str:
    """Human-readable memory size, e.g. 1536000 -> '1.5 MB'."""
    value = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} TB"
