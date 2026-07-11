"""Launch Chromium with the session extension and inherited restore metadata."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path


def _flag_value(arguments: list[str], name: str) -> str | None:
    prefix = name + "="
    for index, argument in enumerate(arguments):
        if argument.startswith(prefix):
            return argument.split("=", 1)[1]
        if argument == name and index + 1 < len(arguments):
            return arguments[index + 1]
    return None


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    browser = os.environ.get("WIFI_POPUP_CHROMIUM_BIN")
    if not browser:
        browser = shutil.which("chromium") or shutil.which("google-chrome") or shutil.which("chromium-browser")
    if not browser:
        print("no Chromium executable found", file=sys.stderr)
        return 127
    extension = Path(__file__).resolve().parent / "extension"
    launch_arguments = [browser, f"--load-extension={extension}", *arguments]
    environment = os.environ.copy()
    environment["WIFI_POPUP_BROWSER_ARGV_JSON"] = json.dumps(launch_arguments, separators=(",", ":"))
    # os.execvpe preserves this PID, so the native host can report exact Sway
    # ownership even when Chromium reparents the host through a utility process.
    environment["WIFI_POPUP_BROWSER_PID"] = str(os.getpid())
    environment["WIFI_POPUP_BROWSER_USER_DATA_DIR"] = _flag_value(arguments, "--user-data-dir") or ""
    environment["WIFI_POPUP_BROWSER_PROFILE_DIRECTORY"] = _flag_value(arguments, "--profile-directory") or ""
    environment.setdefault("WIFI_POPUP_BROWSER_INSTANCE", f"profile:{environment['WIFI_POPUP_BROWSER_USER_DATA_DIR'] or 'default'}")
    os.execvpe(browser, launch_arguments, environment)
    return 127


if __name__ == "__main__":
    raise SystemExit(main())
