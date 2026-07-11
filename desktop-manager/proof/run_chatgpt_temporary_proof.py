#!/usr/bin/env python3
"""Non-destructive proof for a live ChatGPT Temporary Chat.

The harness captures exactly ``https://chatgpt.com/?temporary-chat=true`` from
an already-running Chromium extension context.  It never reloads or closes the
source tab.  It validates the encrypted structured transcript and MHTML, asks
the normal restore path (``offline=fallback``) to duplicate it, screenshots the
live and automatically selected archive side by side, then closes only the
duplicate window.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import email
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time
from typing import Any

from PIL import Image, ImageChops


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chromium_session.paths import runtime_dir
from chromium_session.storage import SnapshotStore


CLI = ROOT / "chromium_session/bin/chromium-session"
DEFAULT_URL = "https://chatgpt.com/?temporary-chat=true"


class ProofError(RuntimeError):
    pass


class TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def run_json(argv: list[str], timeout: float = 120) -> dict[str, Any]:
    result = subprocess.run(
        argv,
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
        timeout=timeout,
    )
    payload = None
    for line in reversed(result.stdout.splitlines()):
        try:
            candidate = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(candidate, dict):
            payload = candidate
            break
    if result.returncode or not payload or not payload.get("ok"):
        raise ProofError(
            f"command failed ({result.returncode}): {' '.join(argv)}; "
            f"stdout={result.stdout[-2000:]!r}; stderr={result.stderr[-2000:]!r}"
        )
    return payload


def sway_json(message_type: str) -> Any:
    result = subprocess.run(
        ["swaymsg", "-t", message_type, "-r"],
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise ProofError(result.stderr.strip() or f"swaymsg {message_type} failed")
    return json.loads(result.stdout)


def sway(command: str) -> None:
    result = subprocess.run(
        ["swaymsg", "-t", "command", command],
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise ProofError(result.stderr.strip() or f"Sway command failed: {command}")


def leaf_windows() -> dict[int, dict[str, Any]]:
    output: dict[int, dict[str, Any]] = {}

    def walk(node: dict[str, Any], workspace: str | None = None) -> None:
        if node.get("type") == "workspace":
            workspace = str(node.get("name", ""))
        children = (node.get("nodes") or []) + (node.get("floating_nodes") or [])
        if node.get("pid") and not children and node.get("id") is not None:
            output[int(node["id"])] = {**node, "workspace": workspace}
        for child in children:
            walk(child, workspace)

    walk(sway_json("get_tree"))
    return output


def wait_for_new_window(before: set[int], timeout: float = 20) -> int:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = leaf_windows()
        new = set(current) - before
        chromium = [
            node_id
            for node_id in new
            if "chrom" in str(current[node_id].get("app_id", "")).casefold()
        ]
        if chromium:
            return chromium[0]
        time.sleep(0.1)
    raise ProofError("restored Chromium archive window did not appear in Sway")


def screenshot(path: Path) -> None:
    result = subprocess.run(["grim", str(path)], capture_output=True, text=True, check=False)
    if result.returncode:
        raise ProofError(result.stderr.strip() or "grim failed")
    path.chmod(0o600)


def half_similarity(path: Path) -> float:
    image = Image.open(path).convert("RGB")
    midpoint = image.width // 2
    width = min(midpoint, image.width - midpoint)
    left = image.crop((0, 0, width, image.height))
    right = image.crop((midpoint, 0, midpoint + width, image.height))
    difference = ImageChops.difference(left, right)
    total = sum(value * (index % 256) for index, value in enumerate(difference.histogram()))
    maximum = left.width * left.height * 3 * 255
    return 1.0 - total / maximum


def decoded_mhtml_text(data: bytes) -> str:
    message = email.message_from_bytes(data)
    extractor = TextExtractor()
    for part in message.walk():
        if part.get_content_type() != "text/html":
            continue
        body = part.get_payload(decode=True) or b""
        extractor.feed(body.decode(part.get_content_charset() or "utf-8", "replace"))
    return " ".join(" ".join(extractor.parts).split())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--workspace", default="8")
    parser.add_argument(
        "--expect",
        action="append",
        default=[],
        help="transcript fragment which must survive (repeatable)",
    )
    parser.add_argument("--keep-duplicate", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    artifact_dir = ROOT / "proof/artifacts" / f"chatgpt-temporary-{timestamp}"
    artifact_dir.mkdir(parents=True, mode=0o700)
    artifact_dir.chmod(0o700)
    report_path = artifact_dir / "proof-report.json"
    original_workspace = next(
        str(item["name"]) for item in sway_json("get_workspaces") if item.get("focused")
    )
    before = leaf_windows()
    source_candidates = [
        node_id
        for node_id, node in before.items()
        if node.get("workspace") == str(args.workspace)
        and "chrom" in str(node.get("app_id", "")).casefold()
        and "chatgpt" in str(node.get("name", "")).casefold()
    ]
    if len(source_candidates) != 1:
        raise ProofError(
            f"expected one ChatGPT Chromium window on workspace {args.workspace}, "
            f"found {source_candidates}"
        )
    source_id = source_candidates[0]
    duplicate_id: int | None = None
    report: dict[str, Any] = {
        "schema": "wifi-popup.chatgpt-temporary-proof",
        "version": 1,
        "started_at": timestamp,
        "source_window_id": source_id,
        "source_workspace": str(args.workspace),
        "url": args.url,
        "checks": {},
    }
    try:
        sway(f"workspace {json.dumps(str(args.workspace))}")
        sway(f"[con_id={source_id}] focus")
        time.sleep(0.6)
        screenshot(artifact_dir / "01-live-temporary-chat-before.png")

        saved = run_json(
            [str(CLI), "save", "--only-url", args.url, "--timeout", "90"],
            timeout=120,
        )
        snapshot_id = str(saved["snapshot_id"])
        snapshot_path = Path(saved["path"])
        ciphertext = snapshot_path.read_bytes()
        payload = SnapshotStore().load(snapshot_id)
        tabs = [
            tab
            for section in payload.get("sections", [])
            for window in section.get("manifest", {}).get("windows", [])
            for tab in window.get("tabs", [])
        ]
        if len(tabs) != 1:
            raise ProofError(f"exact-URL capture returned {len(tabs)} tabs instead of one")
        tab = tabs[0]
        ephemeral = tab.get("ephemeral_state") or {}
        turns = ephemeral.get("turns") or []
        transcript = "\n".join(str(turn.get("text", "")) for turn in turns)
        artifact_name = tab.get("mhtml_artifact")
        if not artifact_name:
            raise ProofError("Temporary Chat capture did not produce MHTML")
        mhtml = base64.b64decode(payload["artifacts"][artifact_name])
        mhtml_text = decoded_mhtml_text(mhtml)

        before_duplicate = set(leaf_windows())
        duplicated = run_json(
            [str(CLI), "duplicate", snapshot_id, "--timeout", "60"], timeout=90
        )
        duplicate_id = wait_for_new_window(before_duplicate)
        sway(f"[con_id={duplicate_id}] move container to workspace {json.dumps(str(args.workspace))}")
        sway(f"workspace {json.dumps(str(args.workspace))}")
        sway("layout splith")
        time.sleep(1.5)
        comparison = artifact_dir / "02-live-vs-default-restored-archive.png"
        screenshot(comparison)

        runtime_archives = list(
            (runtime_dir() / "restored" / snapshot_id).glob("*.mhtml")
        )
        roles = {str(turn.get("role")) for turn in turns}
        expected = [str(value) for value in args.expect]
        checks = {
            "exactly_one_scoped_tab": len(tabs) == 1 and tab.get("url") == args.url,
            "structured_temporary_chat_detected": ephemeral.get("kind") == "chatgpt-temporary",
            "user_and_assistant_turns_captured": {"user", "assistant"}.issubset(roles),
            "archive_preferred_by_default": tab.get("archive_preferred") is True,
            "all_expected_fragments_in_transcript": all(
                value.casefold() in transcript.casefold() for value in expected
            ),
            "all_expected_fragments_in_mhtml": all(
                value.casefold() in mhtml_text.casefold() for value in expected
            ),
            "persistent_snapshot_mode_0600": stat.S_IMODE(snapshot_path.stat().st_mode) == 0o600,
            "ciphertext_excludes_expected_plaintext": all(
                value.encode() not in ciphertext for value in expected
            ),
            "normal_fallback_selected_ephemeral_archive": int(
                duplicated.get("ephemeral_archives", 0)
            ) == 1,
            "runtime_mhtml_mode_0600": bool(runtime_archives)
            and all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in runtime_archives),
            "source_window_survived": source_id in leaf_windows(),
        }
        report.update(
            success=all(checks.values()),
            checks=checks,
            browser_save=saved,
            browser_duplicate=duplicated,
            snapshot={
                "id": snapshot_id,
                "path": str(snapshot_path),
                "sha256": hashlib.sha256(ciphertext).hexdigest(),
                "mode": oct(stat.S_IMODE(snapshot_path.stat().st_mode)),
                "mhtml_bytes": len(mhtml),
            },
            ephemeral_state=ephemeral,
            visual_half_similarity=half_similarity(comparison),
            duplicate_window_id=duplicate_id,
            runtime_archives=[str(path) for path in runtime_archives],
        )
        if not report["success"]:
            raise ProofError(f"proof checks failed: {checks}")
        return 0
    except Exception as exc:
        report["success"] = False
        report["error"] = str(exc)
        raise
    finally:
        if duplicate_id is not None and not args.keep_duplicate:
            with contextlib.suppress(Exception):
                sway(f"[con_id={duplicate_id}] kill")
            time.sleep(0.4)
        with contextlib.suppress(Exception):
            sway(f"workspace {json.dumps(original_workspace)}")
        report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        report_path.write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        report_path.chmod(0o600)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ProofError as exc:
        print(f"chatgpt-temporary-proof: {exc}", file=sys.stderr)
        raise SystemExit(1)
