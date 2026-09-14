#!/usr/bin/env python3
"""Keep one physical core clear for the desktop UI.

The last physical core (both its SMT siblings) is the *reserve*; every
other logical CPU is the *main pool*. Interactive terminals -- and so
everything they spawn, since a render inherits the cgroup of the shell
that started it -- are confined to the main pool. sway, waybar and the
popup daemon stay unconfined, so the reserve is the one place on the
machine that a runaway build can never touch.

The exception is the case that makes a wedged machine unusable: opening
a *new* terminal when the pool is already flat out. Such a terminal is
launched with the reserve temporarily added to its cpuset, then demoted
back to the pool once it has had time to start -- the reserve is a
lifeboat for getting a shell, not a second pool to squat in.

The arithmetic is kept free of subprocess and systemd calls so it can be
unit-tested without touching the machine (see tests/test_cpu_reserve.py).
"""

from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

CPU_ROOT = "/sys/devices/system/cpu"

# A pool CPU counts as busy above this share of wall clock; the pool is
# saturated only when *every* pool CPU is over it. One pegged core while
# others idle is a normal single-threaded job, not a wedged machine.
BUSY_THRESHOLD = 0.85

# Wall-clock window used to measure utilisation. Long enough not to trip
# on a scheduling blip, short enough that opening a terminal still feels
# instant.
SAMPLE_SECONDS = 0.25

# How long a lifeboat terminal keeps the reserve before it is demoted to
# the pool. Covers foot+tmux starting and the shell drawing a prompt.
BOOST_SECONDS = 90

TERM_SLICE = "term.slice"


@dataclass(frozen=True)
class Topology:
    reserve: tuple[int, ...]
    pool: tuple[int, ...]

    @property
    def all_cpus(self) -> tuple[int, ...]:
        return tuple(sorted(self.reserve + self.pool))


def parse_cpu_list(text: str) -> list[int]:
    """Expand a kernel CPU list ("0-6,8-14") into individual CPU numbers."""
    cpus: list[int] = []
    for chunk in text.strip().split(","):
        if not chunk:
            continue
        if "-" in chunk:
            start, end = chunk.split("-", 1)
            cpus.extend(range(int(start), int(end) + 1))
        else:
            cpus.append(int(chunk))
    return sorted(set(cpus))


def format_cpu_list(cpus) -> str:
    """Collapse CPU numbers into the range notation systemd expects."""
    ordered = sorted(set(cpus))
    if not ordered:
        return ""
    spans: list[tuple[int, int]] = []
    start = previous = ordered[0]
    for cpu in ordered[1:]:
        if cpu == previous + 1:
            previous = cpu
            continue
        spans.append((start, previous))
        start = previous = cpu
    spans.append((start, previous))
    return ",".join(
        str(low) if low == high else f"{low}-{high}" for low, high in spans
    )


def read_topology(cpu_root: str = CPU_ROOT) -> Topology:
    """Reserve the highest-numbered physical core, siblings included.

    SMT siblings share execution resources, so reserving cpu7 while the
    pool still runs on cpu15 would hand the UI half a core that a render
    is already contending for. Both threads go, or neither does.
    """
    cores: dict[int, set[int]] = {}
    root = Path(cpu_root)
    for entry in sorted(root.glob("cpu[0-9]*")):
        topology = entry / "topology"
        core_id_file = topology / "core_id"
        if not core_id_file.is_file():
            continue
        core_id = int(core_id_file.read_text().strip())
        siblings_file = topology / "thread_siblings_list"
        if siblings_file.is_file():
            siblings = parse_cpu_list(siblings_file.read_text())
        else:
            siblings = [int(entry.name[3:])]
        cores.setdefault(core_id, set()).update(siblings)

    if len(cores) < 2:
        # Single core, or topology we cannot read: reserving the only
        # core would leave nothing to work on. Reserve nothing.
        online = sorted(
            int(entry.name[3:])
            for entry in root.glob("cpu[0-9]*")
            if (entry / "topology").is_dir()
        )
        return Topology(reserve=(), pool=tuple(online))

    reserve_core = max(cores)
    reserve = tuple(sorted(cores[reserve_core]))
    pool = tuple(
        sorted(cpu for core, cpus in cores.items() if core != reserve_core for cpu in cpus)
    )
    return Topology(reserve=reserve, pool=pool)


def parse_per_cpu_jiffies(proc_stat_text: str) -> dict[int, tuple[int, int]]:
    """Return {cpu: (busy_jiffies, total_jiffies)} from /proc/stat.

    Per-CPU lines are ``cpuN user nice system idle iowait irq softirq
    steal ...``. Time spent idle or blocked on I/O is not the CPU being
    unavailable to us, so both are subtracted from the busy figure.
    """
    stats: dict[int, tuple[int, int]] = {}
    for line in proc_stat_text.splitlines():
        if not line.startswith("cpu") or line.startswith("cpu "):
            continue
        fields = line.split()
        label = fields[0]
        if not label[3:].isdigit():
            continue
        values = [int(value) for value in fields[1:]]
        total = sum(values)
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        stats[int(label[3:])] = (total - idle, total)
    return stats


def busy_fractions(
    before: dict[int, tuple[int, int]],
    after: dict[int, tuple[int, int]],
) -> dict[int, float]:
    """Per-CPU busy share between two /proc/stat snapshots."""
    fractions: dict[int, float] = {}
    for cpu, (busy_after, total_after) in after.items():
        if cpu not in before:
            continue
        busy_before, total_before = before[cpu]
        total_delta = total_after - total_before
        if total_delta <= 0:
            continue
        fractions[cpu] = (busy_after - busy_before) / total_delta
    return fractions


def pool_saturated(
    fractions: dict[int, float],
    pool,
    threshold: float = BUSY_THRESHOLD,
) -> bool:
    """True when every pool CPU we could measure is above the threshold."""
    measured = [fractions[cpu] for cpu in pool if cpu in fractions]
    if not measured:
        return False
    return all(fraction >= threshold for fraction in measured)


def _read_proc_stat() -> str:
    try:
        with open("/proc/stat", "r", encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        return ""


def sample_pool_saturated(
    topology: Topology,
    seconds: float = SAMPLE_SECONDS,
    threshold: float = BUSY_THRESHOLD,
) -> bool:
    """Measure the pool over a short window and report saturation."""
    if not topology.reserve:
        return False
    before = parse_per_cpu_jiffies(_read_proc_stat())
    if not before:
        return False
    time.sleep(seconds)
    after = parse_per_cpu_jiffies(_read_proc_stat())
    return pool_saturated(busy_fractions(before, after), topology.pool, threshold)


def scope_name(prefix: str = "term") -> str:
    return f"{prefix}-{os.getpid()}-{int(time.time())}"


def build_launch_command(
    command,
    *,
    unit: str,
    cpus: str,
    slice_name: str = TERM_SLICE,
) -> list[str]:
    """systemd-run invocation placing `command` in its own transient scope.

    A scope (rather than a service) keeps the terminal a child of the
    caller, so foot still inherits the Wayland socket and environment it
    was launched with.
    """
    return [
        "systemd-run",
        "--user",
        "--scope",
        "--quiet",
        "--collect",
        f"--unit={unit}",
        f"--slice={slice_name}",
        "-p",
        f"AllowedCPUs={cpus}",
        "--",
        *command,
    ]


def build_demote_command(
    unit: str,
    cpus: str,
    *,
    delay_seconds: int = BOOST_SECONDS,
) -> list[str]:
    """Transient timer that hands the reserve back after the boost window.

    Uses a one-shot systemd timer rather than a background thread so the
    demotion still happens if the launching process is gone by then.
    """
    return [
        "systemd-run",
        "--user",
        "--quiet",
        "--collect",
        f"--on-active={delay_seconds}s",
        f"--unit={unit}-demote",
        "--",
        "systemctl",
        "--user",
        "set-property",
        f"{unit}.scope",
        f"AllowedCPUs={cpus}",
    ]


def systemd_user_available() -> bool:
    """Whether a user manager is up to accept transient units."""
    if not os.environ.get("XDG_RUNTIME_DIR"):
        return False
    try:
        result = subprocess.run(
            ["systemctl", "--user", "is-system-running"],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    # "degraded" is still a working manager; only a failed connection matters.
    return result.returncode == 0 or b"degraded" in result.stdout


def terminal_launch_command(command) -> list[str]:
    """Wrap a terminal command so it lands in the right cpuset.

    Returns `command` unchanged when the machine cannot place it (no
    reserve core, or no user manager): a terminal that starts on the
    wrong cores beats one that does not start.
    """
    topology = read_topology()
    if not topology.reserve or not systemd_user_available():
        return list(command)

    pool = format_cpu_list(topology.pool)
    unit = scope_name()

    if sample_pool_saturated(topology):
        # Pool is flat out: hand this terminal the reserve so it can
        # actually start, and schedule its demotion before returning.
        boosted = format_cpu_list(topology.all_cpus)
        try:
            subprocess.run(
                build_demote_command(unit, pool),
                check=False,
                capture_output=True,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            pass
        return build_launch_command(command, unit=unit, cpus=boosted)

    return build_launch_command(command, unit=unit, cpus=pool)


def user_subtree_control_path(uid: int | None = None) -> str:
    """cgroup.subtree_control of the *user manager*, not of its parent slice.

    The system manager enables cpuset on user-<uid>.slice for its own
    children as soon as the delegation drop-in is read, so that file says
    "cpuset" long before anything is enforced. The slices we confine live
    one level deeper, under user@<uid>.service, and only a manager that
    was *started* with cpuset delegated enables it there.
    """
    if uid is None:
        uid = os.getuid()
    return (
        f"/sys/fs/cgroup/user.slice/user-{uid}.slice"
        f"/user@{uid}.service/cgroup.subtree_control"
    )


def cpuset_enforced(subtree_control_path: str | None = None) -> bool:
    """Whether AllowedCPUs= on our slices is actually applied."""
    path = subtree_control_path or user_subtree_control_path()
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return "cpuset" in handle.read().split()
    except OSError:
        return False


def _main(argv) -> int:
    topology = read_topology()
    if not argv or argv[0] == "show":
        print(f"reserve : {format_cpu_list(topology.reserve) or '(none)'}")
        print(f"pool    : {format_cpu_list(topology.pool)}")
        if topology.reserve:
            print(f"saturated: {sample_pool_saturated(topology)}")
            if cpuset_enforced():
                print("enforced: yes")
            else:
                # Print an absolute path: this hint is read from whatever
                # directory the user happens to be in, and a relative one
                # sends them to a file that is not there.
                setup = Path(__file__).resolve().parent / "scripts" / "setup-reserved-core.sh"
                print("enforced: NO -- AllowedCPUs is being ignored.")
                print("          The running user manager was started before")
                print("          cpuset was delegated to it. Log out and back")
                print("          in, or run:")
                print(f"          {setup} --restart-manager --no-swap")
        return 0
    if argv[0] == "wrap":
        command = argv[1:]
        if not command:
            print("usage: cpu_reserve.py wrap -- <command>", flush=True)
            return 2
        os.execvp(*_execable(terminal_launch_command(command)))
    print(f"unknown command: {argv[0]}", flush=True)
    return 2


def _execable(command):
    return command[0], command


if __name__ == "__main__":
    import sys

    raise SystemExit(_main(sys.argv[1:]))
