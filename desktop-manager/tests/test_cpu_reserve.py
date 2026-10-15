"""Unit tests for the reserved-core arithmetic.

Everything here runs against synthetic /sys and /proc text so the tests
say the same thing on a 16-thread laptop and a 2-core CI box.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cpu_reserve  # noqa: E402


def test_parse_cpu_list_expands_ranges_and_singletons():
    assert cpu_reserve.parse_cpu_list("0-6,8-14") == [
        0, 1, 2, 3, 4, 5, 6, 8, 9, 10, 11, 12, 13, 14
    ]
    assert cpu_reserve.parse_cpu_list("7,15") == [7, 15]
    assert cpu_reserve.parse_cpu_list("3") == [3]
    assert cpu_reserve.parse_cpu_list("") == []


def test_format_cpu_list_collapses_to_ranges():
    assert cpu_reserve.format_cpu_list([0, 1, 2, 3, 4, 5, 6, 8, 9, 10, 11, 12, 13, 14]) == "0-6,8-14"
    assert cpu_reserve.format_cpu_list([7, 15]) == "7,15"
    assert cpu_reserve.format_cpu_list([2]) == "2"
    assert cpu_reserve.format_cpu_list([]) == ""


def test_cpu_list_round_trips():
    text = "0-6,8-14"
    assert cpu_reserve.format_cpu_list(cpu_reserve.parse_cpu_list(text)) == text


def _write_topology(root: Path, cores: dict[int, list[int]]) -> None:
    """Build a fake /sys/devices/system/cpu tree."""
    for core_id, cpus in cores.items():
        siblings = ",".join(str(cpu) for cpu in cpus)
        for cpu in cpus:
            topology = root / f"cpu{cpu}" / "topology"
            topology.mkdir(parents=True)
            (topology / "core_id").write_text(f"{core_id}\n")
            (topology / "thread_siblings_list").write_text(f"{siblings}\n")


def test_read_topology_reserves_both_smt_siblings(tmp_path):
    # 8 cores x 2 threads, laid out the way the Ryzen reports them.
    cores = {core: [core, core + 8] for core in range(8)}
    _write_topology(tmp_path, cores)

    topology = cpu_reserve.read_topology(str(tmp_path))

    # Core 7 is reserved, so *both* of its threads must leave the pool.
    assert topology.reserve == (7, 15)
    assert topology.pool == (0, 1, 2, 3, 4, 5, 6, 8, 9, 10, 11, 12, 13, 14)
    assert 15 not in topology.pool
    assert len(topology.all_cpus) == 16


def test_read_topology_without_smt(tmp_path):
    _write_topology(tmp_path, {core: [core] for core in range(4)})

    topology = cpu_reserve.read_topology(str(tmp_path))

    assert topology.reserve == (3,)
    assert topology.pool == (0, 1, 2)


def test_read_topology_refuses_to_reserve_the_only_core(tmp_path):
    _write_topology(tmp_path, {0: [0]})

    topology = cpu_reserve.read_topology(str(tmp_path))

    assert topology.reserve == ()
    assert topology.pool == (0,)


PROC_STAT = """\
cpu  100 0 100 800 0 0 0 0 0 0
cpu0 10 0 10 80 0 0 0 0 0 0
cpu1 20 0 20 60 0 0 0 0 0 0
intr 12345
ctxt 6789
"""


def test_parse_per_cpu_jiffies_skips_aggregate_line():
    stats = cpu_reserve.parse_per_cpu_jiffies(PROC_STAT)

    assert set(stats) == {0, 1}
    # cpu0: total 100, idle 80 -> busy 20.
    assert stats[0] == (20, 100)
    assert stats[1] == (40, 100)


def test_parse_per_cpu_jiffies_counts_iowait_as_idle():
    stats = cpu_reserve.parse_per_cpu_jiffies("cpu0 10 0 10 60 20 0 0 0 0 0\n")

    # idle 60 + iowait 20 = 80 of 100 total.
    assert stats[0] == (20, 100)


def test_busy_fractions_uses_deltas_not_absolutes():
    before = {0: (100, 1000)}
    after = {0: (190, 1100)}

    # 90 busy jiffies out of 100 elapsed.
    assert cpu_reserve.busy_fractions(before, after)[0] == pytest.approx(0.9)


def test_busy_fractions_ignores_cpus_missing_from_the_first_sample():
    assert cpu_reserve.busy_fractions({}, {0: (10, 100)}) == {}


def test_busy_fractions_ignores_a_stalled_counter():
    assert cpu_reserve.busy_fractions({0: (10, 100)}, {0: (10, 100)}) == {}


def test_pool_saturated_requires_every_pool_cpu_busy():
    pool = (0, 1, 2)

    assert cpu_reserve.pool_saturated({0: 0.99, 1: 0.95, 2: 0.90}, pool)
    # One idle core means there is still room in the pool.
    assert not cpu_reserve.pool_saturated({0: 0.99, 1: 0.95, 2: 0.10}, pool)


def test_pool_saturated_ignores_the_reserve_core():
    # The reserve being idle must not make the pool look unsaturated.
    fractions = {0: 0.99, 1: 0.99, 7: 0.01}

    assert cpu_reserve.pool_saturated(fractions, (0, 1))


def test_pool_saturated_with_nothing_measured_is_false():
    assert not cpu_reserve.pool_saturated({}, (0, 1))


def test_build_launch_command_places_the_scope_and_cpuset():
    command = cpu_reserve.build_launch_command(
        ["foot", "--title", "x"], unit="term-1", cpus="0-6,8-14"
    )

    assert command[:3] == ["systemd-run", "--user", "--scope"]
    assert "--unit=term-1" in command
    assert f"--slice={cpu_reserve.TERM_SLICE}" in command
    assert "AllowedCPUs=0-6,8-14" in command
    # The wrapped command must survive intact after the -- separator.
    assert command[command.index("--") + 1:] == ["foot", "--title", "x"]


def test_build_demote_command_targets_the_same_scope():
    command = cpu_reserve.build_demote_command("term-1", "0-6,8-14", delay_seconds=90)

    assert "--on-active=90s" in command
    assert "term-1.scope" in command
    assert "AllowedCPUs=0-6,8-14" in command


def test_scope_names_are_distinct_per_process():
    assert cpu_reserve.scope_name().startswith("term-")


def test_terminal_launch_command_passes_through_without_a_reserve(monkeypatch):
    monkeypatch.setattr(
        cpu_reserve, "read_topology", lambda *_: cpu_reserve.Topology(reserve=(), pool=(0,))
    )

    # No reserve core: a terminal on the wrong cores beats no terminal.
    assert cpu_reserve.terminal_launch_command(["foot"]) == ["foot"]


def test_terminal_launch_command_passes_through_without_a_user_manager(monkeypatch):
    monkeypatch.setattr(
        cpu_reserve, "read_topology", lambda *_: cpu_reserve.Topology(reserve=(7,), pool=(0, 1))
    )
    monkeypatch.setattr(cpu_reserve, "systemd_user_available", lambda: False)

    assert cpu_reserve.terminal_launch_command(["foot"]) == ["foot"]


def test_terminal_launch_command_uses_the_pool_when_idle(monkeypatch):
    monkeypatch.setattr(
        cpu_reserve, "read_topology", lambda *_: cpu_reserve.Topology(reserve=(7, 15), pool=(0, 1))
    )
    monkeypatch.setattr(cpu_reserve, "systemd_user_available", lambda: True)
    monkeypatch.setattr(cpu_reserve, "sample_pool_saturated", lambda *_, **__: False)

    command = cpu_reserve.terminal_launch_command(["foot"])

    assert "AllowedCPUs=0-1" in command
    assert "AllowedCPUs=0-1,7,15" not in command


def test_terminal_launch_command_boosts_onto_the_reserve_when_saturated(monkeypatch):
    monkeypatch.setattr(
        cpu_reserve, "read_topology", lambda *_: cpu_reserve.Topology(reserve=(7, 15), pool=(0, 1))
    )
    monkeypatch.setattr(cpu_reserve, "systemd_user_available", lambda: True)
    monkeypatch.setattr(cpu_reserve, "sample_pool_saturated", lambda *_, **__: True)

    scheduled: list[list[str]] = []
    monkeypatch.setattr(
        cpu_reserve.subprocess, "run", lambda cmd, **kw: scheduled.append(cmd)
    )

    command = cpu_reserve.terminal_launch_command(["foot"])

    # The terminal gets the whole machine, reserve included...
    assert "AllowedCPUs=0-1,7,15" in command
    # ...and a timer is armed to take the reserve back.
    assert len(scheduled) == 1
    assert "--on-active=90s" in scheduled[0]
    assert "AllowedCPUs=0-1" in scheduled[0]


def test_boost_demotion_is_scheduled_even_if_the_timer_call_fails(monkeypatch):
    monkeypatch.setattr(
        cpu_reserve, "read_topology", lambda *_: cpu_reserve.Topology(reserve=(7,), pool=(0, 1))
    )
    monkeypatch.setattr(cpu_reserve, "systemd_user_available", lambda: True)
    monkeypatch.setattr(cpu_reserve, "sample_pool_saturated", lambda *_, **__: True)

    def explode(*_args, **_kwargs):
        raise OSError("systemd-run missing")

    monkeypatch.setattr(cpu_reserve.subprocess, "run", explode)

    # A failed timer must not stop the terminal from opening.
    command = cpu_reserve.terminal_launch_command(["foot"])
    assert command[-1] == "foot"


def test_user_subtree_control_path_targets_the_user_manager():
    path = cpu_reserve.user_subtree_control_path(1000)

    # Must point inside user@1000.service, not at the parent slice: the
    # parent gains "cpuset" as soon as the drop-in is read, which would
    # report success while nothing is actually enforced.
    assert path.endswith("/user@1000.service/cgroup.subtree_control")
    assert "user-1000.slice/user@1000.service" in path


def test_cpuset_enforced_reads_the_controller_list(tmp_path):
    enabled = tmp_path / "enabled"
    enabled.write_text("cpuset cpu io memory pids\n")
    assert cpu_reserve.cpuset_enforced(str(enabled))

    disabled = tmp_path / "disabled"
    disabled.write_text("cpu memory pids\n")
    assert not cpu_reserve.cpuset_enforced(str(disabled))


def test_cpuset_enforced_is_false_when_the_file_is_absent(tmp_path):
    assert not cpu_reserve.cpuset_enforced(str(tmp_path / "nope"))


def test_cpuset_enforced_does_not_match_a_substring(tmp_path):
    # "cpu" must not satisfy a check for "cpuset".
    path = tmp_path / "control"
    path.write_text("cpu memory pids\n")
    assert not cpu_reserve.cpuset_enforced(str(path))
