"""Install the per-user native host manifest; never modifies a browser profile."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path

from . import EXTENSION_ID, NATIVE_HOST_NAME

ROOT = Path(__file__).resolve().parent
HOST_WRAPPER = ROOT / "bin" / "native-host"
EXTENSION_DIR = ROOT / "extension"

BROWSER_LOCATIONS = {
    "chromium": Path.home() / ".config/chromium/NativeMessagingHosts",
    "chrome": Path.home() / ".config/google-chrome/NativeMessagingHosts",
    "brave": Path.home() / ".config/BraveSoftware/Brave-Browser/NativeMessagingHosts",
}


def manifest() -> dict[str, object]:
    return {
        "name": NATIVE_HOST_NAME,
        "description": "wifi-popup encrypted Chromium session broker",
        "path": str(HOST_WRAPPER),
        "type": "stdio",
        "allowed_origins": [f"chrome-extension://{EXTENSION_ID}/"],
    }


def install(browser: str, dry_run: bool = False, user_data_dir: Path | None = None) -> list[Path]:
    names = list(BROWSER_LOCATIONS) if browser == "all" else [browser]
    written: list[Path] = []
    body = json.dumps(manifest(), indent=2) + "\n"
    directories = [BROWSER_LOCATIONS[name] for name in names]
    if user_data_dir:
        directories.append(user_data_dir.expanduser().resolve() / "NativeMessagingHosts")
    for directory in dict.fromkeys(directories):
        target = directory / f"{NATIVE_HOST_NAME}.json"
        if not dry_run:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=".native-host-", dir=directory, text=True)
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "w") as output:
                    output.write(body)
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temporary, target)
                target.chmod(0o600)
            except Exception:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass
                raise
        written.append(target)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=(*BROWSER_LOCATIONS, "all"), default="chromium")
    parser.add_argument(
        "--user-data-dir",
        type=Path,
        help="also register in a custom Chromium --user-data-dir (needed by isolated profiles)",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--print-extension-id", action="store_true")
    args = parser.parse_args(argv)
    if args.print_extension_id:
        print(EXTENSION_ID)
    paths = install(args.browser, args.dry_run, args.user_data_dir)
    print(
        json.dumps(
            {
                "ok": True,
                "native_host_manifests": [str(path) for path in paths],
                "extension_id": EXTENSION_ID,
                "extension_dir": str(EXTENSION_DIR),
                "load_flag": f"--load-extension={EXTENSION_DIR}",
                "dry_run": args.dry_run,
            },
            separators=(",", ":"),
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
