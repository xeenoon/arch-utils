#!/usr/bin/env bash
set -euo pipefail

swaymsg -t get_tree | python3 -c '
import json
import sys

def walk(node):
    if node.get("app_id") in {"dev.ytmcli.gui", "dev.ytmcli.gui.hybrid"}:
        print(node["id"])
        return True
    return any(walk(child) for child in node.get("nodes", []) + node.get("floating_nodes", []))

walk(json.load(sys.stdin))
'
