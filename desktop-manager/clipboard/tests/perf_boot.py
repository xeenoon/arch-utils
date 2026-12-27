"""Boot-time perf test: proves the popup reaches its first rendered frame
within the latency budget, measured from the exact command the sway mod+v
binding executes (sway `exec` spawns `sh -c "<command>"`; this test does the
same, so everything except sway's own keypress dispatch is on the clock).

Timing method: wall-clock t0 is taken immediately before spawning the toggle
command; the daemon writes a millisecond-stamped "popup first-frame" log line
from inside its draw handler. latency = log stamp - t0. Both sides read the
same system clock, so the numbers are directly comparable.

Default mode measures the live daemon (whatever is bound to mod+v right now).
--isolated spins up a throwaway daemon with its own socket + state dir seeded
with 200 history entries (the store maximum), so the numbers cover the
worst-case list and iteration 1 is a true first-open-after-daemon-start.

    python3 tests/perf_boot.py                       # against the live setup
    python3 tests/perf_boot.py --isolated            # worst-case, self-contained
    python3 tests/perf_boot.py --script /path/to/clipboard_popup.py
"""

import argparse
import hashlib
import json
import os
import shlex
import shutil
import signal
import statistics
import subprocess
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path

BUDGET_MS = 50.0
# frame-visible = the popup frame painted at its final on-screen position,
# i.e. what the user perceives as "the popup appeared".
FIRST_FRAME_MARK = "popup frame-visible"
HIDDEN_MARK = "popup hidden"


def state_dir(env: dict) -> Path:
    base = Path(env.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "clipboard-popup"


def log_file(env: dict) -> Path:
    return state_dir(env) / "clipboard-popup.log"


def parse_stamp_ms(line: str) -> float:
    stamp = datetime.strptime(line[:23], "%Y-%m-%d %H:%M:%S.%f")
    return stamp.timestamp() * 1000.0


def wait_for_mark(path: Path, offset: int, mark: str, timeout: float = 5.0) -> tuple[str, int]:
    """Poll the daemon log from byte offset for a line containing mark."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with path.open("r") as handle:
                handle.seek(offset)
                chunk = handle.read()
        except FileNotFoundError:
            chunk = ""
        for line in chunk.splitlines():
            if mark in line:
                return line, offset + len(chunk)
        time.sleep(0.005)
    raise TimeoutError(f"no '{mark}' in {path} within {timeout}s")


def keybind_command(script: Path) -> str:
    # What `bindsym $mod+v exec …` actually runs.
    client = script.with_name("toggle")
    if script.name == "clipboard_popup.py" and client.is_file():
        return shlex.quote(str(client))
    return f"python3 {shlex.quote(str(script))} toggle"


def toggle_once(script: Path, env: dict) -> tuple[float, float, float]:
    """Open the popup once. Returns (total_ms, client_ms, daemon_ms)."""
    log = log_file(env)
    offset = log.stat().st_size if log.exists() else 0

    # A physical mod+v is real input: it wakes the display (this machine
    # powers the panel off after 10s idle via swayidle) before sway dispatches
    # the binding. Inject an equivalent harmless key so the popup is measured
    # against a live display, exactly like a real keybind press.
    subprocess.run(["wtype", "-k", "F24"], check=False)

    t0 = time.time()
    proc = subprocess.Popen(
        ["sh", "-c", keybind_command(script)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    line, offset = wait_for_mark(log, offset, FIRST_FRAME_MARK)
    total_ms = parse_stamp_ms(line) - t0 * 1000.0
    proc.wait(timeout=5)
    client_ms = (time.time() - t0) * 1000.0  # includes our polling; informational
    daemon_ms = float(line.split("+")[1].split("ms")[0])

    # Close it again and wait so iterations do not overlap.
    subprocess.run(
        ["sh", "-c", keybind_command(script)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
    )
    wait_for_mark(log, offset, HIDDEN_MARK)
    return total_ms, client_ms, daemon_ms


def seed_history(state_root: Path, count: int = 200) -> None:
    target = state_root / "clipboard-popup"
    target.mkdir(parents=True, exist_ok=True)
    now = time.time()
    entries = []
    for i in range(count):
        text = f"perf seed entry {i:03d} lorem ipsum dolor sit amet consectetur"
        entries.append(
            {
                "entry_id": uuid.uuid4().hex,
                "kind": "text",
                "mime": "text/plain;charset=utf-8",
                "created_at": now - i * 60,
                "text": text,
                "image_path": None,
                "sha256": hashlib.sha256(text.encode()).hexdigest(),
            }
        )
    (target / "history.json").write_text(json.dumps(entries))


def start_isolated_daemon(script: Path, env: dict) -> subprocess.Popen:
    daemon = subprocess.Popen(
        ["python3", str(script), "daemon"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    wait_for_mark(log_file(env), 0, "warm-up done", timeout=15.0)
    return daemon


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    default_script = Path(__file__).resolve().parent.parent / "clipboard_popup.py"
    parser.add_argument("--script", type=Path, default=default_script)
    parser.add_argument("--iterations", type=int, default=20)
    parser.add_argument("--budget-ms", type=float, default=BUDGET_MS)
    parser.add_argument("--isolated", action="store_true")
    parser.add_argument(
        "--after-copy",
        action="store_true",
        help="wl-copy a fresh unique payload before every open, proving the "
        "first open after a new clipboard capture stays in budget "
        "(use with --isolated; the copies land in the system clipboard)",
    )
    args = parser.parse_args()

    env = dict(os.environ)
    daemon = None
    tmp = None
    if args.isolated:
        tmp = tempfile.mkdtemp(prefix="clipboard-perf-")
        env["XDG_STATE_HOME"] = tmp
        env["CLIPBOARD_POPUP_SOCK"] = os.path.join(tmp, "perf.sock")
        seed_history(Path(tmp))
        daemon = start_isolated_daemon(args.script, env)
        time.sleep(0.3)

    # Wake the display before the first measured run (panel resume after the
    # 10s idle power-off takes ~300ms and is not popup boot time).
    subprocess.run(["wtype", "-k", "F24"], check=False)
    time.sleep(0.5)

    print(f"command under test: sh -c '{keybind_command(args.script)}'")
    print(f"budget: {args.budget_ms:.0f}ms, iterations: {args.iterations}"
          + (" (isolated daemon, 200 seeded entries; iteration 1 is first-open)" if args.isolated else " (live daemon)"))

    results = []
    try:
        for i in range(args.iterations):
            if args.after_copy:
                subprocess.run(["wl-copy", f"perf after-copy payload {uuid.uuid4().hex}"], check=True)
                time.sleep(0.6)  # wl-paste --watch -> capture-hook -> daemon refresh
            total_ms, _client_ms, daemon_ms = toggle_once(args.script, env)
            results.append(total_ms)
            flag = "" if total_ms <= args.budget_ms else "  <-- OVER BUDGET"
            print(f"  run {i + 1:2d}: {total_ms:6.1f}ms total ({daemon_ms:.1f}ms in daemon){flag}")
            time.sleep(0.15)
    finally:
        if daemon is not None:
            os.killpg(daemon.pid, signal.SIGTERM)
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)

    results.sort()
    p95 = results[max(0, int(len(results) * 0.95) - 1)]
    print(
        f"\nmin {results[0]:.1f}ms  median {statistics.median(results):.1f}ms  "
        f"mean {statistics.fmean(results):.1f}ms  p95 {p95:.1f}ms  max {results[-1]:.1f}ms"
    )
    over = [ms for ms in results if ms > args.budget_ms]
    if over:
        print(f"FAIL: {len(over)}/{len(results)} runs over {args.budget_ms:.0f}ms budget")
        return 1
    print(f"PASS: all {len(results)} runs within {args.budget_ms:.0f}ms budget")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
