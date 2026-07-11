#!/usr/bin/env python3
"""End-to-end regular + Incognito Chromium close/restore/duplicate proof.

The test uses a unique Chromium profile, private broker socket/state, and local
HTTP server.  It never sends control commands to the user's normal Chromium
instance.  Results and screenshots are retained below ``proof/artifacts``.
"""

from __future__ import annotations

import base64
import contextlib
import email
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from PIL import Image, ImageChops
import websocket


ROOT = Path(__file__).resolve().parents[1]
PROOF_ROOT = ROOT / "proof"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
EXTENSION_ID = "bekknddonhemchgllnjmdfablealambk"
EXTENSION_DIR = ROOT / "chromium_session" / "extension"
BROWSER_WRAPPER = ROOT / "chromium_session" / "bin" / "chromium-with-session"
CLI = ROOT / "chromium_session" / "bin" / "chromium-session"
FORM = PROOF_ROOT / "session_form.html"
WORKSPACE = "wifi-popup-session-proof"
APP_WORKSPACE = "wifi-popup-browser-app-proof"


class ProofError(RuntimeError):
    pass


def wait_for(fn: Callable[[], Any], timeout: float, description: str, interval: float = 0.1) -> Any:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            value = fn()
            if value:
                return value
        except Exception as exc:  # the condition may legitimately not exist yet
            last_error = exc
        time.sleep(interval)
    detail = f": {last_error}" if last_error else ""
    raise ProofError(f"timed out waiting for {description}{detail}")


def json_url(url: str, method: str = "GET") -> Any:
    request = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(request, timeout=3) as response:
        return json.load(response)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def run_json(argv: list[str], env: dict[str, str], timeout: float = 180) -> dict[str, Any]:
    result = subprocess.run(
        argv,
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    value: dict[str, Any] | None = None
    for line in reversed(result.stdout.splitlines()):
        try:
            candidate = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(candidate, dict):
            value = candidate
            break
    if result.returncode != 0 or not value or not value.get("ok"):
        raise ProofError(
            f"command failed ({result.returncode}): {shlex.join(argv)}\n"
            f"stdout={result.stdout[-4000:]}\nstderr={result.stderr[-4000:]}"
        )
    return value


def cdp_call(websocket_url: str, method: str, params: dict[str, Any] | None = None) -> Any:
    ws = websocket.create_connection(
        websocket_url,
        timeout=10,
        origin="http://127.0.0.1",
    )
    try:
        ws.send(json.dumps({"id": 1, "method": method, "params": params or {}}))
        while True:
            message = json.loads(ws.recv())
            if message.get("id") != 1:
                continue
            if "error" in message:
                raise ProofError(f"CDP {method}: {message['error']}")
            return message.get("result", {})
    finally:
        ws.close()


def evaluate(target: dict[str, Any], expression: str, *, await_promise: bool = False) -> Any:
    result = cdp_call(
        target["webSocketDebuggerUrl"],
        "Runtime.evaluate",
        {
            "expression": expression,
            "awaitPromise": await_promise,
            "returnByValue": True,
            "userGesture": True,
        },
    )
    remote = result.get("result", {})
    if remote.get("subtype") == "error":
        raise ProofError(f"JavaScript evaluation failed: {remote.get('description')}")
    return remote.get("value")


def targets(port: int) -> list[dict[str, Any]]:
    return json_url(f"http://127.0.0.1:{port}/json/list")


def proof_targets(port: int) -> list[dict[str, Any]]:
    return [
        target
        for target in targets(port)
        if target.get("type") == "page" and "/session_form.html?mode=" in target.get("url", "")
    ]


def browser_app_targets(port: int) -> list[dict[str, Any]]:
    return [
        target
        for target in targets(port)
        if target.get("type") == "page"
        and "/browser_app_surface.html" in target.get("url", "")
    ]


def offline_mhtml_targets(port: int) -> list[dict[str, Any]]:
    return [
        target
        for target in targets(port)
        if target.get("type") == "page"
        and target.get("url", "").startswith("file://")
        and ".mhtml" in target.get("url", "")
    ]


def browser_close(port: int) -> None:
    version = json_url(f"http://127.0.0.1:{port}/json/version")
    try:
        cdp_call(version["webSocketDebuggerUrl"], "Browser.close")
    except Exception:
        pass
    wait_for(
        lambda: _port_closed(port),
        15,
        "isolated Chromium to close",
    )


def _port_closed(port: int) -> bool:
    try:
        json_url(f"http://127.0.0.1:{port}/json/version")
        return False
    except (OSError, urllib.error.URLError):
        return True


def open_internal_target(port: int, url: str) -> dict[str, Any]:
    encoded = urllib.parse.quote(url, safe="")
    return json_url(f"http://127.0.0.1:{port}/json/new?{encoded}", method="PUT")


def enable_incognito(port: int) -> None:
    page = open_internal_target(port, f"chrome://extensions/?id={EXTENSION_ID}")
    target = wait_for(
        lambda: next(
            (item for item in targets(port) if item.get("id") == page.get("id") and item.get("title")),
            None,
        ),
        10,
        "chrome://extensions detail page",
    )
    expression = (
        "new Promise(resolve => chrome.developerPrivate.updateExtensionConfiguration("
        f"{{extensionId:{json.dumps(EXTENSION_ID)},incognitoAccess:true}},"
        "() => resolve(chrome.runtime.lastError ? chrome.runtime.lastError.message : 'ok')))"
    )
    result = evaluate(target, expression, await_promise=True)
    if result != "ok":
        raise ProofError(f"could not enable isolated Incognito extension access: {result}")
    check = evaluate(
        target,
        "new Promise(resolve => chrome.developerPrivate.getExtensionInfo("
        f"{json.dumps(EXTENSION_ID)}, info => resolve(info.incognitoAccess)))",
        await_promise=True,
    )
    if not check or not check.get("isActive"):
        raise ProofError(f"Incognito access did not become active: {check}")


def install_native_manifest(profile: Path) -> Path:
    from chromium_session.install import manifest

    directory = profile / "NativeMessagingHosts"
    directory.mkdir(parents=True, mode=0o700)
    directory.chmod(0o700)
    target = directory / "com.wifi_popup.session.json"
    target.write_text(json.dumps(manifest(), indent=2) + "\n", encoding="utf-8")
    target.chmod(0o600)
    return target


def broker_contexts(env: dict[str, str]) -> set[str]:
    status = run_json([str(CLI), "status"], env, timeout=20)
    return {str(item.get("context")) for item in status.get("extensions", [])}


def sway_json(message_type: str) -> Any:
    result = subprocess.run(
        ["swaymsg", "-t", message_type, "-r"], text=True, capture_output=True, check=False
    )
    if result.returncode != 0:
        raise ProofError(result.stderr.strip() or f"swaymsg {message_type} failed")
    return json.loads(result.stdout)


def sway_command(command: str) -> None:
    result = subprocess.run(
        ["swaymsg", "-t", "command", command], text=True, capture_output=True, check=False
    )
    if result.returncode != 0:
        raise ProofError(result.stderr.strip() or f"Sway command failed: {command}")


def focused_workspace() -> str:
    return next(str(item["name"]) for item in sway_json("get_workspaces") if item.get("focused"))


def iter_nodes(node: dict[str, Any]):
    yield node
    for child in (node.get("nodes") or []) + (node.get("floating_nodes") or []):
        yield from iter_nodes(child)


def move_proof_windows() -> int:
    moved = 0
    for node in iter_nodes(sway_json("get_tree")):
        if str(node.get("name", "")).startswith("Session Proof ") and node.get("id"):
            sway_command(f"[con_id={node['id']}] move container to workspace {json.dumps(WORKSPACE)}")
            moved += 1
    sway_command(f"workspace {json.dumps(WORKSPACE)}")
    sway_command("layout splith")
    return moved


def move_browser_app_windows() -> int:
    """Keep the standalone popup out of the two-column form screenshots."""
    moved = 0
    for node in iter_nodes(sway_json("get_tree")):
        if str(node.get("name", "")).startswith("Browser App Surface Proof") and node.get("id"):
            sway_command(
                f"[con_id={node['id']}] move container to workspace {json.dumps(APP_WORKSPACE)}"
            )
            moved += 1
    return moved


def repaint_proof_windows() -> None:
    """Focus every proof surface once so Chromium commits its Wayland buffer."""
    nodes = [
        node
        for node in iter_nodes(sway_json("get_tree"))
        if str(node.get("name", "")).startswith("Session Proof ") and node.get("id")
    ]
    for node in nodes:
        sway_command(f"[con_id={node['id']}] focus")
        time.sleep(0.35)


def repaint_browser_app_windows() -> None:
    nodes = [
        node
        for node in iter_nodes(sway_json("get_tree"))
        if str(node.get("name", "")).startswith("Browser App Surface Proof")
        and node.get("id")
    ]
    for node in nodes:
        sway_command(f"[con_id={node['id']}] focus")
        time.sleep(0.45)


def fill_page(target: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    expression = f"""
    (() => {{
      const values = {json.dumps(values)};
      const set = (selector, value) => {{
        const element = document.querySelector(selector);
        const prototype = element instanceof HTMLTextAreaElement
          ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        const descriptor = Object.getOwnPropertyDescriptor(prototype, 'value');
        descriptor.set.call(element, value);
        element.dispatchEvent(new Event('input', {{bubbles:true}}));
        element.dispatchEvent(new Event('change', {{bubbles:true}}));
      }};
      set('#full-name', values.name);
      set('#email', values.email);
      set('#draft', values.draft);
      document.querySelector('#priority').value = values.priority;
      document.querySelector('#priority').dispatchEvent(new Event('change', {{bubbles:true}}));
      document.querySelector('#approved').checked = values.approved;
      document.querySelector('#approved').dispatchEvent(new Event('change', {{bubbles:true}}));
      document.querySelector('#rich-note').innerHTML = values.rich_html;
      document.querySelector('#rich-note').dispatchEvent(new Event('input', {{bubbles:true}}));
      window.proofSetStorage(values.local_storage, values.session_storage);
      document.cookie = `proof_cookie=${{encodeURIComponent(values.cookie)}}; Path=/; SameSite=Lax`;
      // A fixed reachable offset proves exact restoration independently of
      // minor compositor viewport changes while popup windows are created.
      window.scrollTo(0, 500);
      render();
      return new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(window.proofState()))));
    }})()
    """
    return evaluate(target, expression, await_promise=True)


def page_state(target: dict[str, Any]) -> dict[str, Any]:
    value = evaluate(target, "window.proofState && window.proofState()")
    if not isinstance(value, dict):
        raise ProofError(f"page did not expose proof state: {target.get('url')}")
    return value


def decoded_mhtml_contains(data: bytes, marker: str) -> bool:
    message = email.message_from_bytes(data)
    needle = marker.encode()
    for part in message.walk():
        payload = part.get_payload(decode=True)
        if payload and needle in payload:
            return True
    return False


def states_by_mode(port: int, expected_each: int = 1) -> dict[str, list[dict[str, Any]]]:
    pages = proof_targets(port)
    result = {"regular": [], "incognito": []}
    for page in pages:
        mode = "incognito" if "mode=incognito" in page["url"] else "regular"
        result[mode].append({"target_id": page["id"], "state": page_state(page)})
    if any(len(result[mode]) < expected_each for mode in result):
        raise ProofError(f"expected {expected_each} page(s) per mode, saw {result}")
    return result


def screenshot(path: Path) -> None:
    result = subprocess.run(["grim", str(path)], text=True, capture_output=True, check=False)
    if result.returncode != 0:
        raise ProofError(result.stderr.strip() or "grim failed")


def pixel_similarity(first: Path, second: Path) -> float:
    a = Image.open(first).convert("RGB")
    b = Image.open(second).convert("RGB")
    if a.size != b.size:
        return 0.0
    difference = ImageChops.difference(a, b)
    histogram = difference.histogram()
    total = sum(value * (index % 256) for index, value in enumerate(histogram))
    maximum = a.width * a.height * 3 * 255
    return 1.0 - total / maximum


def process_uses_profile(profile: Path) -> bool:
    needle = str(profile).encode()
    for proc in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            if needle in proc.read_bytes():
                return True
        except OSError:
            pass
    return False


def main() -> int:
    if not FORM.is_file():
        raise ProofError(f"missing form fixture: {FORM}")
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    artifact_dir = PROOF_ROOT / "artifacts" / f"browser-{timestamp}"
    artifact_dir.mkdir(parents=True, mode=0o700)
    work = Path(tempfile.mkdtemp(prefix="wifi-popup-browser-proof-"))
    profile = work / "profile"
    runtime = work / "runtime"
    state = work / "state"
    profile.mkdir(mode=0o700)
    runtime.mkdir(mode=0o700)
    state.mkdir(mode=0o700)
    install_native_manifest(profile)
    port = free_port()
    original_workspace = focused_workspace()
    default_browser_pid = subprocess.run(
        ["pgrep", "-xo", "chromium"], text=True, capture_output=True, check=False
    ).stdout.strip()

    class QuietHandler(SimpleHTTPRequestHandler):
        def log_message(self, _format, *_args):
            pass

    server = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        lambda *args, **kwargs: QuietHandler(*args, directory=str(PROOF_ROOT), **kwargs),
    )
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    server_running = True
    web_port = int(server.server_address[1])
    regular_url = f"http://127.0.0.1:{web_port}/session_form.html?mode=regular"
    incognito_url = f"http://127.0.0.1:{web_port}/session_form.html?mode=incognito"
    browser_app_url = f"http://127.0.0.1:{web_port}/browser_app_surface.html"
    browser_app_note = "BROWSER-APP unsubmitted popup state survives process death."

    base_browser = [
        str(BROWSER_WRAPPER),
        f"--user-data-dir={profile}",
        f"--remote-debugging-port={port}",
        "--remote-allow-origins=*",
        "--no-first-run",
        "--disable-default-apps",
        "--disable-background-networking",
    ]
    env = os.environ.copy()
    env.update(
        {
            "XDG_STATE_HOME": str(state),
            "WIFI_POPUP_CHROMIUM_SOCKET": str(runtime / "broker.sock"),
            "WIFI_POPUP_CHROMIUM_RUNTIME_DIR": str(runtime / "artifacts"),
            "WIFI_POPUP_DISABLE_SECRET_SERVICE": "1",
            "WIFI_POPUP_BROWSER_INSTANCE": "gui-proof",
            "WIFI_POPUP_CHROMIUM_COMMAND": shlex.join(base_browser),
            "PYTHONPATH": str(ROOT),
        }
    )
    broker_log = (artifact_dir / "broker.log").open("w", encoding="utf-8")
    browser_log = (artifact_dir / "browser.log").open("w", encoding="utf-8")
    broker = subprocess.Popen(
        [sys.executable, "-m", "chromium_session.daemon"],
        cwd=ROOT,
        env=env,
        stdout=broker_log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    browser: subprocess.Popen[str] | None = None
    report: dict[str, Any] = {
        "schema": "wifi-popup.browser-proof",
        "version": 1,
        "started_at": timestamp,
        "artifact_dir": str(artifact_dir),
        "isolated_profile": str(profile),
        "personal_chromium_root_pid": default_browser_pid or None,
        "checks": {},
    }
    try:
        wait_for(lambda: (runtime / "broker.sock").exists(), 10, "broker")

        # One bootstrap launch grants Incognito access in this disposable
        # profile. The browser is then closed and reopened so both split
        # extension contexts start cleanly.
        browser = subprocess.Popen(
            [*base_browser, "about:blank"], cwd=ROOT, env=env, text=True,
            stdout=browser_log, stderr=subprocess.STDOUT,
        )
        wait_for(lambda: not _port_closed(port), 15, "Chromium DevTools")
        wait_for(lambda: "regular" in broker_contexts(env), 15, "regular extension native host")
        enable_incognito(port)
        browser_close(port)
        browser.wait(timeout=15)

        sway_command(f"workspace {json.dumps(WORKSPACE)}")
        browser = subprocess.Popen(
            [*base_browser, regular_url], cwd=ROOT, env=env, text=True,
            stdout=browser_log, stderr=subprocess.STDOUT,
        )
        wait_for(lambda: not _port_closed(port), 15, "proof Chromium")
        wait_for(lambda: "regular" in broker_contexts(env), 15, "regular extension context")
        subprocess.run(
            [*base_browser, "--incognito", "--new-window", incognito_url],
            cwd=ROOT,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
        wait_for(
            lambda: broker_contexts(env) >= {"regular", "incognito"},
            20,
            "regular and Incognito extension contexts",
        )
        pages = wait_for(lambda: proof_targets(port) if len(proof_targets(port)) >= 2 else None, 20, "proof pages")
        values = {
            "regular": {
                "name": "Regular Ada Lovelace",
                "email": "regular@example.test",
                "draft": "REGULAR unsubmitted draft survives a complete Chromium close.",
                "priority": "critical",
                "approved": True,
                "rich_html": "<strong>REGULAR saved editable HTML</strong>",
                "local_storage": "regular-local-storage-token",
                "session_storage": "regular-session-storage-token",
                "cookie": "regular-cookie-token",
            },
            "incognito": {
                "name": "Incognito Grace Hopper",
                "email": "private@example.test",
                "draft": "INCOGNITO unsubmitted draft survives a complete Chromium close.",
                "priority": "medium",
                "approved": True,
                "rich_html": "<strong>INCOGNITO saved editable HTML</strong>",
                "local_storage": "incognito-local-storage-token",
                "session_storage": "incognito-session-storage-token",
                "cookie": "incognito-cookie-token",
            },
        }
        for page in pages:
            mode = "incognito" if "mode=incognito" in page["url"] else "regular"
            fill_page(page, values[mode])
        regular_page = next(page for page in pages if "mode=regular" in page["url"])
        opened = evaluate(
            regular_page,
            "Boolean(window.open("
            f"{json.dumps(browser_app_url)}, 'wifi_popup_app_proof', "
            "'popup=yes,width=680,height=620,left=60,top=80'))",
        )
        if not opened:
            raise ProofError("Chromium blocked the browser-app popup proof window")
        browser_app_page = wait_for(
            lambda: browser_app_targets(port)[0] if browser_app_targets(port) else None,
            15,
            "standalone browser-app popup",
        )
        browser_app_original = evaluate(
            browser_app_page,
            f"window.fillBrowserAppProof({json.dumps(browser_app_note)})",
        )
        move_browser_app_windows()
        move_proof_windows()
        time.sleep(0.8)
        # Opening/moving a popup changes the tiled viewport. Establish the
        # deterministic scroll payload only after that layout has settled.
        for page in proof_targets(port):
            evaluate(page, "window.scrollTo(0, 500); render(); window.proofState()")
        time.sleep(0.3)
        original_states = states_by_mode(port)
        before = artifact_dir / "01-before-close-regular-and-incognito.png"
        screenshot(before)
        sway_command(f"workspace {json.dumps(APP_WORKSPACE)}")
        repaint_browser_app_windows()
        time.sleep(0.4)
        screenshot(artifact_dir / "01c-browser-app-popup-filled.png")
        sway_command(f"workspace {json.dumps(WORKSPACE)}")

        # Save application state first, then capture the compositor last so the
        # instant-resume overlay represents the exact final desktop appearance.
        saved = run_json([str(CLI), "save", "--timeout", "120"], env, 180)
        overlay_save = run_json([sys.executable, str(ROOT / "session_overlay.py"), "save"], env, 30)
        overlay_source = artifact_dir / "01b-overlay-source-after-save.png"
        screenshot(overlay_source)
        snapshot_id = str(saved["snapshot_id"])
        snapshot_path = Path(saved["path"])
        snapshot_bytes = snapshot_path.read_bytes()
        report.update(
            {
                "original_states": original_states,
                "browser_app_original": browser_app_original,
                "browser_save": saved,
                "overlay_save": overlay_save,
                "encrypted_snapshot": {
                    "sha256": hashlib.sha256(snapshot_bytes).hexdigest(),
                    "mode": oct(snapshot_path.stat().st_mode & 0o777),
                    "plaintext_markers_absent": all(
                        marker not in snapshot_bytes
                        for marker in (
                            b"Regular Ada Lovelace",
                            b"Incognito Grace Hopper",
                            browser_app_note.encode(),
                        )
                    ),
                },
            }
        )

        from chromium_session.storage import SnapshotStore

        payload = SnapshotStore(state / "wifi-popup" / "chromium").load(snapshot_id)
        decoded_artifacts = {
            name: base64.b64decode(data) for name, data in payload.get("artifacts", {}).items()
        }
        mhtml = [data for name, data in decoded_artifacts.items() if name.endswith(".mhtml")]
        saved_windows = [
            window
            for section in payload.get("sections", [])
            for window in section.get("manifest", {}).get("windows", [])
        ]
        browser_app_windows = [
            window
            for window in saved_windows
            if any(tab.get("url") == browser_app_url for tab in window.get("tabs", []))
        ]
        report["mhtml_proof"] = {
            "count": len(mhtml),
            "regular_form_materialized": any(
                decoded_mhtml_contains(data, "Regular Ada Lovelace") for data in mhtml
            ),
            "incognito_form_materialized": any(
                decoded_mhtml_contains(data, "Incognito Grace Hopper") for data in mhtml
            ),
            "browser_app_materialized": any(
                decoded_mhtml_contains(data, browser_app_note) for data in mhtml
            ),
        }
        report["browser_app_capture"] = {
            "window_count": len(browser_app_windows),
            "window_types": [window.get("type") for window in browser_app_windows],
        }

        browser_close(port)
        browser.wait(timeout=15)
        report["checks"]["isolated_browser_fully_closed"] = not process_uses_profile(profile)
        report["checks"]["personal_chromium_untouched_after_close"] = (
            not default_browser_pid or Path(f"/proc/{default_browser_pid}").exists()
        )

        # Prove the instant visual layer while no test Chromium process exists.
        overlay_restore = run_json(
            [sys.executable, str(ROOT / "session_overlay.py"), "restore", "--timeout", "8", "--minimum", "8"],
            env,
            20,
        )
        time.sleep(0.8)
        overlay_image = artifact_dir / "02-after-close-instant-encrypted-overlay.png"
        screenshot(overlay_image)
        report["overlay_restore"] = overlay_restore
        report["overlay_pixel_similarity"] = pixel_similarity(overlay_source, overlay_image)
        report["checks"]["overlay_similarity_above_99_percent"] = (
            report["overlay_pixel_similarity"] > 0.99
        )
        run_json([sys.executable, str(ROOT / "session_overlay.py"), "dismiss"], env, 20)
        time.sleep(0.5)

        restored = run_json(
            [str(CLI), "restore", snapshot_id, "--timeout", "120", "--launch-timeout", "30"],
            env,
            180,
        )
        wait_for(lambda: not _port_closed(port), 20, "restored Chromium DevTools")
        wait_for(lambda: len(proof_targets(port)) >= 2, 30, "restored regular and Incognito pages")
        restored_browser_app_page = wait_for(
            lambda: browser_app_targets(port)[0] if browser_app_targets(port) else None,
            30,
            "restored standalone browser-app popup",
        )
        browser_app_restored = evaluate(
            restored_browser_app_page, "window.browserAppProofState()"
        )
        move_browser_app_windows()
        move_proof_windows()
        time.sleep(2.4)
        restored_states = states_by_mode(port)
        after_restore = artifact_dir / "03-after-full-close-and-restore.png"
        screenshot(after_restore)
        report["browser_restore"] = restored
        report["restored_states"] = restored_states
        report["browser_app_restored"] = browser_app_restored

        before_duplicate_ids = {target["id"] for target in proof_targets(port)}
        before_duplicate_app_ids = {target["id"] for target in browser_app_targets(port)}
        duplicated = run_json(
            [str(CLI), "duplicate", snapshot_id, "--timeout", "120"], env, 180
        )
        wait_for(lambda: len(proof_targets(port)) >= 4, 30, "duplicated regular and Incognito pages")
        wait_for(lambda: len(browser_app_targets(port)) >= 2, 30, "duplicated browser-app popup")
        all_after_duplicate = proof_targets(port)
        new_ids = {target["id"] for target in all_after_duplicate} - before_duplicate_ids
        duplicate_states = {
            "regular": [],
            "incognito": [],
        }
        for target in all_after_duplicate:
            if target["id"] not in new_ids:
                continue
            mode = "incognito" if "mode=incognito" in target["url"] else "regular"
            duplicate_states[mode].append({"target_id": target["id"], "state": page_state(target)})
        if not all(duplicate_states.values()):
            raise ProofError(f"duplicate did not create both contexts: {duplicate_states}")
        new_browser_app_pages = [
            target
            for target in browser_app_targets(port)
            if target["id"] not in before_duplicate_app_ids
        ]
        if len(new_browser_app_pages) != 1:
            raise ProofError(f"duplicate did not create one browser-app popup: {new_browser_app_pages}")
        browser_app_duplicate = evaluate(
            new_browser_app_pages[0], "window.browserAppProofState()"
        )

        # Close the first restored pair, leaving only the newly created pair
        # for an unambiguous screenshot of the duplicate windows.
        version = json_url(f"http://127.0.0.1:{port}/json/version")
        for target_id in before_duplicate_ids:
            cdp_call(version["webSocketDebuggerUrl"], "Target.closeTarget", {"targetId": target_id})
        for target_id in before_duplicate_app_ids:
            cdp_call(version["webSocketDebuggerUrl"], "Target.closeTarget", {"targetId": target_id})
        wait_for(lambda: len(proof_targets(port)) == 2, 20, "only duplicate proof pages to remain")
        wait_for(lambda: len(browser_app_targets(port)) == 1, 20, "only duplicate popup to remain")
        move_browser_app_windows()
        move_proof_windows()
        repaint_proof_windows()
        time.sleep(2.0)
        after_duplicate = artifact_dir / "04-new-duplicate-windows.png"
        screenshot(after_duplicate)
        sway_command(f"workspace {json.dumps(APP_WORKSPACE)}")
        repaint_browser_app_windows()
        time.sleep(0.4)
        screenshot(artifact_dir / "04b-browser-app-popup-duplicate.png")
        sway_command(f"workspace {json.dumps(WORKSPACE)}")
        report["browser_duplicate"] = duplicated
        report["duplicate_states"] = duplicate_states
        report["browser_app_duplicate"] = browser_app_duplicate

        # Stop the origin completely, then force a second restore from the
        # encrypted MHTML artifacts. This proves the saved HTML itself renders
        # the unsubmitted values rather than relying on a responsive server.
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=5)
        server_running = False
        offline_restored = run_json(
            [
                str(CLI),
                "restore",
                snapshot_id,
                "--offline",
                "always",
                "--timeout",
                "120",
                "--launch-timeout",
                "30",
            ],
            env,
            180,
        )
        offline_pages = wait_for(
            lambda: offline_mhtml_targets(port)
            if len(offline_mhtml_targets(port)) >= 3
            else None,
            30,
            "regular, Incognito and browser-app offline MHTML pages",
        )
        # Remove the still-open live duplicates; the screenshot now contains
        # only pages whose loopback origin is offline.
        version = json_url(f"http://127.0.0.1:{port}/json/version")
        for target in list(proof_targets(port)):
            cdp_call(
                version["webSocketDebuggerUrl"],
                "Target.closeTarget",
                {"targetId": target["id"]},
            )
        for target in list(browser_app_targets(port)):
            cdp_call(
                version["webSocketDebuggerUrl"],
                "Target.closeTarget",
                {"targetId": target["id"]},
            )
        wait_for(lambda: not proof_targets(port), 20, "live origin tabs to close")
        wait_for(lambda: not browser_app_targets(port), 20, "live popup origin tabs to close")
        move_browser_app_windows()
        move_proof_windows()
        time.sleep(1.2)
        offline_states: list[dict[str, Any]] = []
        runtime_modes: list[str] = []
        for target in offline_pages:
            state_value = evaluate(
                target,
                """(() => ({
                  name: document.querySelector('#full-name')?.value || '',
                  email: document.querySelector('#email')?.value || '',
                  draft: document.querySelector('#draft')?.value || '',
                  priority: document.querySelector('#priority')?.value || '',
                  approved: Boolean(document.querySelector('#approved')?.checked),
                  richText: document.querySelector('#rich-note')?.textContent?.trim() || '',
                  bodyText: document.body?.innerText || ''
                }))()""",
            )
            offline_states.append({"target_id": target["id"], "url": target["url"], "state": state_value})
            archive_path = Path(urllib.parse.unquote(urllib.parse.urlparse(target["url"]).path))
            runtime_modes.append(oct(archive_path.stat().st_mode & 0o777))
        offline_image = artifact_dir / "05-origin-stopped-offline-mhtml-archives.png"
        screenshot(offline_image)
        sway_command(f"workspace {json.dumps(APP_WORKSPACE)}")
        repaint_browser_app_windows()
        time.sleep(0.4)
        screenshot(artifact_dir / "05b-browser-app-offline-mhtml.png")
        sway_command(f"workspace {json.dumps(WORKSPACE)}")
        report["browser_offline_restore"] = offline_restored
        report["offline_archive_states"] = offline_states
        report["offline_runtime_modes"] = runtime_modes
        offline_names = {str(item["state"].get("name")) for item in offline_states}
        offline_drafts = {str(item["state"].get("draft")) for item in offline_states}
        report["checks"].update(
            {
                "regular_state_equal_after_restore": restored_states["regular"][0]["state"]
                == original_states["regular"][0]["state"],
                "incognito_state_equal_after_restore": restored_states["incognito"][0]["state"]
                == original_states["incognito"][0]["state"],
                "regular_duplicate_equal": duplicate_states["regular"][0]["state"]
                == original_states["regular"][0]["state"],
                "incognito_duplicate_equal": duplicate_states["incognito"][0]["state"]
                == original_states["incognito"][0]["state"],
                "browser_app_window_type_captured": len(browser_app_windows) == 1
                and browser_app_windows[0].get("type") == "popup",
                "browser_app_state_equal_after_restore": browser_app_restored
                == browser_app_original,
                "browser_app_duplicate_equal": browser_app_duplicate
                == browser_app_original,
                "mhtml_contains_regular_form": report["mhtml_proof"]["regular_form_materialized"],
                "mhtml_contains_incognito_form": report["mhtml_proof"]["incognito_form_materialized"],
                "mhtml_contains_browser_app_state": report["mhtml_proof"]["browser_app_materialized"],
                "encrypted_snapshot_mode_0600": report["encrypted_snapshot"]["mode"] == "0o600",
                "encrypted_snapshot_has_no_plaintext_markers": report["encrypted_snapshot"]["plaintext_markers_absent"],
                "offline_mhtml_regular_visible_without_server": (
                    "Regular Ada Lovelace" in offline_names
                    and values["regular"]["draft"] in offline_drafts
                ),
                "offline_mhtml_incognito_visible_without_server": (
                    "Incognito Grace Hopper" in offline_names
                    and values["incognito"]["draft"] in offline_drafts
                ),
                "offline_mhtml_browser_app_visible_without_server": any(
                    browser_app_note in str(item["state"].get("bodyText", ""))
                    for item in offline_states
                ),
                "offline_mhtml_runtime_files_mode_0600": bool(runtime_modes)
                and all(mode == "0o600" for mode in runtime_modes),
            }
        )
        report["success"] = all(report["checks"].values())
        if not report["success"]:
            raise ProofError(f"one or more proof assertions failed: {report['checks']}")
        return 0
    except Exception as exc:
        report["success"] = False
        report["error"] = str(exc)
        raise
    finally:
        try:
            if not _port_closed(port):
                browser_close(port)
        except Exception:
            pass
        if browser and browser.poll() is None:
            browser.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                browser.wait(timeout=5)
        with contextlib.suppress(Exception):
            run_json([str(CLI), "shutdown"], env, 10)
        if broker.poll() is None:
            os.killpg(broker.pid, signal.SIGTERM)
            with contextlib.suppress(subprocess.TimeoutExpired):
                broker.wait(timeout=5)
        broker_log.close()
        browser_log.close()
        if server_running:
            server.shutdown()
            server.server_close()
        with contextlib.suppress(Exception):
            sway_command(f"workspace {json.dumps(original_workspace)}")
        shutil.rmtree(work, ignore_errors=True)
        report.setdefault("checks", {})["isolated_profile_removed_after_proof"] = not work.exists()
        if report.get("success") is True:
            report["success"] = all(report["checks"].values())
        report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        (artifact_dir / "proof-report.json").write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ProofError as exc:
        print(f"browser-proof: {exc}", file=sys.stderr)
        raise SystemExit(1)
