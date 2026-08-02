#!/usr/bin/env bash
set -euo pipefail

readonly DEVICE_XML=/sdcard/sandbox-cockpit-window.xml

dump_tree() {
  adb shell uiautomator dump "$DEVICE_XML" >/dev/null
  adb shell cat "$DEVICE_XML" | sed 's/></>\n</g'
}

center_for_node() {
  local node="$1" bounds x1 y1 x2 y2
  bounds="$(sed -n 's/.*bounds="\[\([0-9]*\),\([0-9]*\)\]\[\([0-9]*\),\([0-9]*\)\]".*/\1 \2 \3 \4/p' <<<"$node")"
  read -r x1 y1 x2 y2 <<<"$bounds"
  [[ -n "${x1:-}" ]] || { echo "android-ui-action: node has no bounds" >&2; exit 1; }
  echo "$(((x1 + x2) / 2)) $(((y1 + y2) / 2))"
}

case "${1:-}" in
  click-desc)
    [[ $# == 2 ]] || { echo "usage: $0 click-desc <description>" >&2; exit 2; }
    node="$(dump_tree | grep -F "content-desc=\"$2\"" | head -1)"
    [[ -n "$node" ]] || { echo "android-ui-action: description not found: $2" >&2; exit 1; }
    read -r x y <<<"$(center_for_node "$node")"
    adb shell input tap "$x" "$y"
    echo "clicked content-desc '$2' at $x,$y"
    ;;
  wait-text)
    [[ $# == 2 ]] || { echo "usage: $0 wait-text <text>" >&2; exit 2; }
    for _ in $(seq 1 20); do
      if dump_tree | grep -Fq "text=\"$2\""; then
        echo "found text '$2'"
        exit 0
      fi
    done
    echo "android-ui-action: timed out waiting for text: $2" >&2
    exit 1
    ;;
  hide-ime)
    if adb shell dumpsys input_method | grep -Fq 'mInputShown=true'; then
      adb shell input keyevent BACK
      echo "hid Android IME"
    else
      echo "Android IME already hidden"
    fi
    ;;
  *)
    echo "usage: $0 {click-desc|wait-text|hide-ime} [value]" >&2
    exit 2
    ;;
esac
