#!/usr/bin/env python3
"""Cross-process timing test for `ui profiler` and GTK AT-SPI events."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[2]
UI = [sys.executable, str(ROOT / "container" / "ui.py")]
APP = ROOT / "examples" / "ui-demo" / "profiler-timing-app.py"
LISTENER_TOLERANCE_MS = 20.0
SCHEDULE_TOLERANCE_MS = 20.0


def run(*args, **kwargs):
    return subprocess.run(UI + list(args), check=True, text=True,
                          capture_output=True, **kwargs)


def read_jsonl(path):
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def main():
    work = Path(tempfile.mkdtemp(prefix="ui-profiler-timing-"))
    profile = work / "profile"
    trigger = work / "trigger"
    source_events = work / "source-events.jsonl"
    app = None
    profiler_started = False
    try:
        app = subprocess.Popen(
            [sys.executable, str(APP), "--trigger", str(trigger),
             "--events", str(source_events)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        run("wait", "--window", "ui-timing-fixture", "--timeout", "10")
        result = run("profiler", "on", str(profile), "--app",
                     "ui-timing-fixture", "--interval-ms", "5")
        profiler_started = True
        print(result.stdout.strip())

        trigger.touch()
        app.wait(timeout=5)
        result = run("profiler", "off", "--expect-visual", "3",
                     "--expect-a11y", "3")
        profiler_started = False
        print(result.stdout.strip())

        source = read_jsonl(source_events)
        origin = next(event["monotonic_ns"] for event in source
                      if event["text"] == "trigger")
        stages = [event for event in source if event["text"].startswith("stage")]
        catalog = read_jsonl(profile / "events.jsonl")
        observed = [event for event in catalog
                    if event["kind"] == "a11y-event"
                    and event.get("source") == "label:TimingStatus"
                    and "text-changed:insert" in event.get("detail", "")]

        if len(observed) < len(stages):
            raise AssertionError("only %d TimingStatus insert events for %d stages"
                                 % (len(observed), len(stages)))

        max_listener_error = 0.0
        max_schedule_error = 0.0
        used = set()
        for stage in stages:
            candidates = [(i, event) for i, event in enumerate(observed)
                          if i not in used and
                          event["monotonic_ns"] >= stage["monotonic_ns"]]
            if not candidates:
                raise AssertionError("no listener event after %s" % stage["text"])
            index, event = min(candidates,
                               key=lambda item: item[1]["monotonic_ns"])
            used.add(index)
            listener_error = ((event["monotonic_ns"] -
                               stage["monotonic_ns"]) / 1_000_000)
            actual_delay = (stage["monotonic_ns"] - origin) / 1_000_000
            schedule_error = abs(actual_delay - stage["scheduled_delay_ms"])
            max_listener_error = max(max_listener_error, listener_error)
            max_schedule_error = max(max_schedule_error, schedule_error)
            print("%s scheduled=%dms fired=%.3fms listener_error=%.3fms" %
                  (stage["text"], stage["scheduled_delay_ms"],
                   actual_delay, listener_error))

        if max_listener_error > LISTENER_TOLERANCE_MS:
            raise AssertionError("listener error %.3fms exceeds %.3fms" %
                                 (max_listener_error, LISTENER_TOLERANCE_MS))
        if max_schedule_error > SCHEDULE_TOLERANCE_MS:
            raise AssertionError("schedule error %.3fms exceeds %.3fms" %
                                 (max_schedule_error, SCHEDULE_TOLERANCE_MS))
        print("PASS: 3 cross-process GTK events; max listener error %.3fms; "
              "max schedule error %.3fms" %
              (max_listener_error, max_schedule_error))
        if os.environ.get("KEEP_UI_TIMING_ARTIFACTS") == "1":
            print("profile artifacts retained: %s" % profile)
    finally:
        if profiler_started:
            subprocess.run(UI + ["profiler", "off"], capture_output=True)
        if app and app.poll() is None:
            app.terminate()
            app.wait(timeout=2)
        if os.environ.get("KEEP_UI_TIMING_ARTIFACTS") != "1":
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
