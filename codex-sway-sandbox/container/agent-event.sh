#!/usr/bin/env bash
set -euo pipefail

kind="${1:?event kind required}"
agent="${2:?agent name required}"
exit_code="${3:-0}"
event_dir="$HOME/.sandbox"
event_file="$event_dir/agent-events.jsonl"
mkdir -p "$event_dir"
chmod 700 "$event_dir"
python3 - "$event_file" "$kind" "$agent" "$exit_code" <<'PY'
import datetime
import json
import os
import sys

path, kind, agent, exit_code = sys.argv[1:]
record = {
    "version": 1,
    "createdAt": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "kind": kind,
    "agent": agent,
    "exitCode": int(exit_code),
}
fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
with os.fdopen(fd, "a", encoding="utf-8") as stream:
    json.dump(record, stream, separators=(",", ":"))
    stream.write("\n")
PY
