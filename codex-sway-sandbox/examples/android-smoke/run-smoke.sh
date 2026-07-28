#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"
mkdir -p proof

cleanup() {
  android stop >/dev/null 2>&1 || true
}
trap cleanup EXIT

wait_for_ui_text() {
  local expected="$1" output="$2"
  for _attempt in $(seq 1 60); do
    if android dump-ui "$output" >/dev/null 2>&1 \
        && grep -q "text=\"$expected\"" "$output"; then
      return
    fi
    sleep 0.5
  done
  echo "Android UI text did not appear: $expected" >&2
  return 1
}

android doctor
android build
android unit-test
android lint
android instrumented-test
android install
android launch io.ccw100.sandbox.androidsmoke
adb -s emulator-5554 shell am force-stop io.ccw100.sandbox.androidsmoke
android launch io.ccw100.sandbox.androidsmoke

wait_for_ui_text 'Android smoke ready' proof/before.xml
grep -q 'text="Android smoke ready"' proof/before.xml
grep -q 'text="Tap me"' proof/before.xml
android screenshot proof/before.png

read -r input_x input_y button_x button_y < <(python3 - proof/before.xml <<'PY'
import re
import sys
import xml.etree.ElementTree as ET

root = ET.parse(sys.argv[1]).getroot()

def center(node):
    values = [int(value) for value in re.findall(r"\d+", node.attrib["bounds"])]
    return (values[0] + values[2]) // 2, (values[1] + values[3]) // 2

input_node = next(node for node in root.iter("node")
                  if node.attrib.get("content-desc") == "Smoke input")
button_node = next(node for node in root.iter("node")
                   if node.attrib.get("text") == "Tap me")
print(*center(input_node), *center(button_node))
PY
)

android tap "$input_x" "$input_y"
android text sandbox
android keyevent KEYCODE_BACK
android tap "$button_x" "$button_y"
wait_for_ui_text 'Tap received' proof/after.xml
grep -q 'text="sandbox"' proof/after.xml
grep -q 'text="Tap received"' proof/after.xml
android screenshot proof/after.png
android logcat -d -t 300 >proof/logcat.txt

printf 'ANDROID SMOKE PASS: build, unit, lint, instrumentation, install, launch, screenshot, UI dump, input, logcat\n'
