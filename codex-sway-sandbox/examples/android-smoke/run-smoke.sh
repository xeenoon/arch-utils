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

wait_for_ui_package() {
  local expected="$1" output="$2"
  for _attempt in $(seq 1 60); do
    if android dump-ui "$output" >/dev/null 2>&1 \
        && grep -q "package=\"$expected\"" "$output"; then
      return
    fi
    sleep 0.5
  done
  echo "Android UI package did not appear: $expected" >&2
  return 1
}

wait_for_ime() {
  for _attempt in $(seq 1 60); do
    if adb -s emulator-5554 shell dumpsys input_method \
        | grep 'mIsInputViewShown=' \
        | tail -1 \
        | grep -q 'mIsInputViewShown=true'; then
      sleep 0.5
      return
    fi
    sleep 0.25
  done
  echo 'Android soft keyboard did not appear' >&2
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
grep -q 'text="TAP ME"' proof/before.xml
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
                   if node.attrib.get("class") == "android.widget.Button")
print(*center(input_node), *center(button_node))
PY
)

android soft-keyboard on
android tap "$input_x" "$input_y"
wait_for_ime
android screenshot proof/keyboard.png

# Exercise the rendered LatinIME keys themselves. These centers are expressed
# as fractions of the fixed Pixel 6 AVD display, rather than host-window pixels.
read -r screen_width screen_height < <(
  adb -s emulator-5554 shell wm size \
    | sed -n 's/.*Physical size: \([0-9]*\)x\([0-9]*\).*/\1 \2/p' \
    | tr -d '\r'
)
top_row_y=$((screen_height * 70 / 100))
middle_row_y=$((screen_height * 77 / 100))
android tap "$((screen_width * 45 / 100))" "$top_row_y" # t
android tap "$((screen_width * 25 / 100))" "$top_row_y" # e
android tap "$((screen_width * 20 / 100))" "$middle_row_y" # s
android tap "$((screen_width * 45 / 100))" "$top_row_y" # t
wait_for_ui_text 'test' proof/typed.xml
grep -q 'text="test"' proof/typed.xml
android screenshot proof/typed.png

android keyevent KEYCODE_BACK
android tap "$button_x" "$button_y"
wait_for_ui_text 'Tap received' proof/after.xml
grep -q 'text="test"' proof/after.xml
grep -q 'text="Tap received"' proof/after.xml
android screenshot proof/after.png

read -r swipe_x swipe_start_y swipe_end_y < <(python3 - proof/after.xml <<'PY'
import re
import sys
import xml.etree.ElementTree as ET

root = ET.parse(sys.argv[1]).getroot()
node = next(node for node in root.iter("node")
            if node.attrib.get("content-desc") == "Swipe target")
left, top, right, bottom = [int(value) for value in
                            re.findall(r"\d+", node.attrib["bounds"])]
print((left + right) // 2, bottom - 20, top + 20)
PY
)
android swipe "$swipe_x" "$swipe_start_y" "$swipe_x" "$swipe_end_y" 500
wait_for_ui_text 'Swipe received' proof/swiped.xml
android screenshot proof/swiped.png

adb -s emulator-5554 shell cmd statusbar expand-notifications
wait_for_ui_package com.android.systemui proof/notification-shade.xml
android screenshot proof/notification-shade.png
android keyevent KEYCODE_BACK

android home
wait_for_ui_package com.android.launcher3 proof/home.xml
android screenshot proof/home.png
android recents
wait_for_ui_package com.android.launcher3 proof/recents.xml
android screenshot proof/recents.png

android launch io.ccw100.sandbox.androidsmoke
wait_for_ui_package io.ccw100.sandbox.androidsmoke proof/relaunched.xml
android force-stop io.ccw100.sandbox.androidsmoke
if adb -s emulator-5554 shell pidof io.ccw100.sandbox.androidsmoke \
    | grep -q '[0-9]'; then
  echo 'Android app process survived force-stop' >&2
  exit 1
fi
android launch io.ccw100.sandbox.androidsmoke
wait_for_ui_text 'Android smoke ready' proof/final.xml
android screenshot proof/final.png
android logcat -d -t 300 >proof/logcat.txt

printf 'ANDROID SMOKE PASS: build, unit, lint, instrumentation, install, launch, screenshots, UI dump, soft keyboard taps, swipe, Home, Recents, force-stop, relaunch, logcat\n'
