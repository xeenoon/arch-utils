import os
import sys


sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import process_list
from process_list import ProcessSampler


def test_parse_proc_stat_handles_parens_and_spaces_in_comm():
    # comm = "(sh) proc" with embedded space and parens; state R follows.
    line = "1234 ((sh) proc) R 1 1234 1234 0 -1 0 0 0 0 0 " \
           "111 222 0 0 20 0 1 0 999 0 0"
    comm, jiffies = process_list.parse_proc_stat(line)
    assert comm == "(sh) proc"
    assert jiffies == 111 + 222


def test_total_cpu_jiffies_sums_only_the_aggregate_line():
    text = "cpu  10 20 30 40 0 0 0 0 0 0\ncpu0 5 10 15 20 0 0 0 0 0 0\n"
    assert process_list.total_cpu_jiffies(text) == 100


def _write(base, pid, jiffies, resident_pages=10):
    d = os.path.join(base, str(pid))
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "stat"), "w") as fh:
        # pid (comm) state ... utime(14) stime(15) ...
        fields = ["0"] * 22
        fields[11] = str(jiffies)  # utime -> field 14
        fields[12] = "0"           # stime -> field 15
        fh.write(f"{pid} (proc{pid}) S " + " ".join(fields))
    with open(os.path.join(d, "statm"), "w") as fh:
        fh.write(f"100 {resident_pages} 0 0 0 0 0")


def test_sampler_reports_zero_on_first_call_then_delta(tmp_path):
    base = str(tmp_path)
    # aggregate /proc/stat
    with open(os.path.join(base, "stat"), "w") as fh:
        fh.write("cpu 0 0 0 0 0 0 0 0 0 0\n")
    _write(base, 100, jiffies=0)

    sampler = ProcessSampler(proc_root=base)
    first = sampler.sample()
    assert first[0].cpu_percent == 0.0  # no prior snapshot -> 0

    # advance: total CPU by 100 jiffies, process by 50 -> 50% of one core.
    with open(os.path.join(base, "stat"), "w") as fh:
        fh.write("cpu 100 0 0 0 0 0 0 0 0 0\n")
    _write(base, 100, jiffies=50)

    second = sampler.sample()
    proc = next(p for p in second if p.pid == 100)
    # scale = NCPU*100/100 = NCPU; cpu = 50 * NCPU/100 * ... -> 50*NCPU.
    assert proc.cpu_percent == 50.0 * process_list.NCPU
    assert proc.mem_bytes == 10 * process_list.PAGE_SIZE


def test_sample_is_sorted_by_cpu_descending(tmp_path):
    base = str(tmp_path)
    with open(os.path.join(base, "stat"), "w") as fh:
        fh.write("cpu 0 0 0 0 0 0 0 0 0 0\n")
    _write(base, 1, jiffies=0)
    _write(base, 2, jiffies=0)
    sampler = ProcessSampler(proc_root=base)
    sampler.sample()

    with open(os.path.join(base, "stat"), "w") as fh:
        fh.write("cpu 100 0 0 0 0 0 0 0 0 0\n")
    _write(base, 1, jiffies=10)
    _write(base, 2, jiffies=80)
    result = sampler.sample()
    assert [p.pid for p in result] == [2, 1]


def test_format_bytes():
    assert process_list.format_bytes(512) == "512 B"
    assert process_list.format_bytes(1536) == "1.5 KB"
    assert process_list.format_bytes(5 * 1024 * 1024) == "5.0 MB"


def test_popup_height_is_capped_at_half_the_output():
    import processes_popup
    list_height, window_height = processes_popup.popup_geometry(
        row_count=200, output_height=800)
    assert window_height == 408
    assert list_height < 200 * processes_popup.ROW_HEIGHT


def test_short_process_list_keeps_natural_height():
    import processes_popup
    list_height, window_height = processes_popup.popup_geometry(
        row_count=3, output_height=1200)
    assert list_height == processes_popup.ROW_HEIGHT * 3 + \
        processes_popup.ROW_SPACING * 2
    assert window_height < 600
