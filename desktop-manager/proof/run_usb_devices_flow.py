#!/usr/bin/env python3
"""Replay the attached-device popup flow through its AT-SPI semantics.

The sandbox normally provides the ``ui`` front-end for this same accessibility
tree. This runner keeps the committed flow replayable on installs where that
front-end is absent, as it is in the current verification sandbox.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi


ROOT = Path(__file__).resolve().parents[1]


def descendants(accessible):
    yield accessible
    try:
        count = accessible.get_child_count()
    except Exception:
        return
    for index in range(count):
        child = accessible.get_child_at_index(index)
        if child is not None:
            yield from descendants(child)


def find(selector: str):
    role, name = selector.split(":", 1)
    desktop = Atspi.get_desktop(0)
    for item in descendants(desktop):
        try:
            if item.get_role_name() == role and item.get_name() == name:
                return item
        except Exception:
            continue
    return None


def wait_for(selector: str, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        item = find(selector)
        if item is not None:
            return item
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {selector}")


def run(path: Path) -> None:
    flow = json.loads(path.read_text(encoding="utf-8"))
    env = os.environ.copy()
    modules = env.get("GTK_MODULES", "")
    env["GTK_MODULES"] = ":".join(filter(None, (modules, "gail", "atk-bridge")))
    process = subprocess.Popen(flow["launch"], cwd=ROOT, env=env)
    print(f"FLOW {flow['name']}")
    try:
        for number, step in enumerate(flow["steps"], 1):
            action, selector = next(iter(step.items()))
            if action in ("wait", "assert"):
                wait_for(selector)
            elif action == "click":
                target = wait_for(selector)
                interface = target.get_action_iface()
                if interface is None or not interface.do_action(0):
                    raise AssertionError(f"could not click {selector}")
            else:
                raise AssertionError(f"unknown flow action {action}")
            print(f"PASS {number:02d} {action} {selector}")
        print(f"PASS {len(flow['steps'])}/{len(flow['steps'])} steps")
    finally:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {sys.argv[0]} FLOW.json")
    run(Path(sys.argv[1]).resolve())
