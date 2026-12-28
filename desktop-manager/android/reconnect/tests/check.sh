#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
javac --release 17 -Xlint:all -Werror -d "$tmp" src/ConnectionGate.java tests/ConnectionGateTest.java
java -ea -cp "$tmp" io.github.archutils.reconnect.ConnectionGateTest
python3 - <<'PY'
from pathlib import Path
from xml.etree import ElementTree

manifest = ElementTree.parse("AndroidManifest.xml")
ns = "{http://schemas.android.com/apk/res/android}"
assert {p.get(ns + "name") for p in manifest.findall("uses-permission")} == {
    "android.permission." + name for name in (
        "ACCESS_NETWORK_STATE", "RECEIVE_BOOT_COMPLETED", "FOREGROUND_SERVICE",
        "FOREGROUND_SERVICE_SPECIAL_USE", "POST_NOTIFICATIONS", "WRITE_SECURE_SETTINGS",
    )
}
for name in ("service", "receiver"):
    assert manifest.find(f"application/{name}").get(ns + "exported") == "false"
actions = {a.get(ns + "name") for a in manifest.findall(".//receiver/intent-filter/action")}
assert actions == {"android.intent.action.BOOT_COMPLETED", "android.intent.action.MY_PACKAGE_REPLACED"}
print("Permission and startup checks passed")
PY
