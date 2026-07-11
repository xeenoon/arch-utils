# Session preservation verification

Verification completed on 2026-07-11 AEST in the user's running Sway session.
The exercised versions were Sway 1.12, Chromium 149.0.7827.196, tmux 3.6b and
Python 3.14.6.
No reboot, power-off, suspend or hibernate command was issued. Destructive
browser and tmux tests used disposable profiles/servers. The only test against
personal browser state was the explicitly requested exact-URL capture of the
single ChatGPT Temporary Chat on workspace 8; that source window was never
reloaded or closed.

## Automated regression suite

Command:

```sh
python3 -m pytest -q
```

Result:

```text
................................................                         [100%]
50 passed, 1 warning in 3.46s
```

The warning is PyGObject's upstream `GLib.unix_signal_add_full` deprecation;
there were no test failures.

The suite includes:

- authenticated broker/native-message behavior, encryption, key migration and
  fail-closed recovery;
- concurrent/singleton broker behavior and stale-socket ownership;
- rolling and full browser capture, offline materialization and duplicate
  semantics;
- transactional Sway capture/restore, immutable adapter bindings, interrupted
  retry behavior and Sway 1.12 layout fallback;
- guarded hibernation readiness and power-menu refusal paths;
- encrypted startup overlay behavior; and
- a destructive isolated tmux-resurrect save/server-kill/restore test.

The terminal test creates one session, two windows and four panes, records exact
split geometry, working directories, active window/pane, scrollback through
line 180 and four `tail -f /dev/null` processes. It makes multiple immutable
generations, kills the complete tmux server, starts an unrelated session,
restores the bound earlier generation, verifies the unrelated session survived,
verifies all four process argument lists and proves a second restore is
idempotent.

## Regular, Incognito and standalone Chromium proof

Command:

```sh
python3 proof/run_browser_proof.py
```

Evidence directory:
[`artifacts/browser-20260711-013333`](artifacts/browser-20260711-013333)

Machine-readable result:
[`proof-report.json`](artifacts/browser-20260711-013333/proof-report.json)

Result: all 20 checks are `true`.

- A disposable Chromium profile opened a regular window, an Incognito window
  and a standalone Chrome `popup`/app-style surface.
- Both received distinct name/email/draft/select/checkbox/contenteditable
  values, cookie, localStorage, sessionStorage and scroll position.
- The standalone surface received a separate unsubmitted note. Its saved window
  type was `popup`, the adapter's per-PID ownership count was three, and its
  state matched after both destructive restore and duplicate.
- The snapshot was AES-GCM encrypted, mode `0600`, and contained none of the
  plaintext markers.
- The complete disposable Chromium process exited before restore.
- Its disposable profile and decrypted test state were removed during cleanup;
  the final evidence report records that removal as a passing check.
- Restore and a second explicit duplicate reproduced both contexts and all
  programmatically measured state.
- The loopback origin server was then stopped. All three mode-`0600` MHTML
  files still rendered their current filled state, including the standalone
  app surface.
- The user's pre-existing Chromium PID set, including PID 1311, was unchanged.
- The encrypted overlay pixel similarity was `0.9929550897558097`.

Screenshots:

- [`01-before-close-regular-and-incognito.png`](artifacts/browser-20260711-013333/01-before-close-regular-and-incognito.png)
- [`01c-browser-app-popup-filled.png`](artifacts/browser-20260711-013333/01c-browser-app-popup-filled.png)
- [`02-after-close-instant-encrypted-overlay.png`](artifacts/browser-20260711-013333/02-after-close-instant-encrypted-overlay.png)
- [`03-after-full-close-and-restore.png`](artifacts/browser-20260711-013333/03-after-full-close-and-restore.png)
- [`04-new-duplicate-windows.png`](artifacts/browser-20260711-013333/04-new-duplicate-windows.png)
- [`04b-browser-app-popup-duplicate.png`](artifacts/browser-20260711-013333/04b-browser-app-popup-duplicate.png)
- [`05-origin-stopped-offline-mhtml-archives.png`](artifacts/browser-20260711-013333/05-origin-stopped-offline-mhtml-archives.png)
- [`05b-browser-app-offline-mhtml.png`](artifacts/browser-20260711-013333/05b-browser-app-offline-mhtml.png)

Hashes:

```text
abb1b50bccd53ba983c97044a2eb0f63466b83030ba0196689fb9b47f928aca8  encrypted disposable snapshot
5e6eb0c483b247da2f21340943b8543e9a7dcc0d23955fe06daebf0170c849bb  proof-report.json
92ddcbcc12762493a226d7810be0156f5e49ccd974a348d102630c8020ef9d97  04-new-duplicate-windows.png
d0e70083c7ef0a0718ef355bb14487ebfec8267b0d9a3ea3e14feb64fcf90fff  04b-browser-app-popup-duplicate.png
e1de306692a92cf9b6b8a4178308ffb372bae67c28c1491e85d8405bdb70b328  05-origin-stopped-offline-mhtml-archives.png
333456ad5e04bd659c9f0cc1f36bfe7441f8783fdc08bc751fd5209b60887d39  05b-browser-app-offline-mhtml.png
```

## Real ChatGPT Temporary Chat proof

Command shape:

```sh
python3 proof/run_chatgpt_temporary_proof.py \
  --workspace 8 \
  --expect 'Whats the capital of france' \
  --expect 'Paris'
```

Evidence directory (private `0700`):
[`artifacts/chatgpt-temporary-20260711-004546`](artifacts/chatgpt-temporary-20260711-004546)

Machine-readable result (private `0600`):
[`proof-report.json`](artifacts/chatgpt-temporary-20260711-004546/proof-report.json)

Result: all 11 checks are `true`.

- Exact URL scope selected one tab and no others.
- A user turn and assistant turn, including their live renderer message IDs,
  were present in the structured record and MHTML.
- No conversation ID candidate was exposed; a separate profile-data search
  also found neither the prompt nor the message IDs on disk. The renderer was
  the only recoverable source.
- The encrypted snapshot was mode `0600`, 5,299,468 bytes of MHTML were
  captured, and neither expected text marker appeared in the ciphertext.
- Default `offline=fallback` chose one ephemeral archive rather than reloading
  the blank temporary-chat URL.
- The restored runtime archive was mode `0600`.
- The original Sway container 154 / Chromium PID 1311 remained alive.
- Live-left versus restored-archive-right visual similarity was
  `0.9326019505718954`.
- The harness closed only the duplicate and returned to the original workspace.

Screenshots (private `0600` because they contain the Temporary Chat):

- [`01-live-temporary-chat-before.png`](artifacts/chatgpt-temporary-20260711-004546/01-live-temporary-chat-before.png)
- [`02-live-vs-default-restored-archive.png`](artifacts/chatgpt-temporary-20260711-004546/02-live-vs-default-restored-archive.png)

Hashes:

```text
55119d20d8a9849c4907049d3b326336fa75db98930b826083ea975bbf79a601  encrypted Temporary Chat snapshot
bcfb644ec284d7d04c8cc89304f9a25c85b2d96b44d08fced84a645de00ac205  proof-report.json
95dbd9212a8e00a8b9d41c9f9ea834df9693aa4bef160a6e5769a2bf2dd17dd3  live-vs-archive screenshot
```

The right half is a faithful static MHTML archive. The proof does not claim it
is the original interactive server conversation; no durable server identifier
was available to make that claim.

## tmux screenshots

- [`terminal-tmux-live-before.png`](terminal-tmux-live-before.png) shows the
  original live session, working directory and partially typed command.
- [`terminal-tmux-live-after-duplicate.png`](terminal-tmux-live-after-duplicate.png)
  shows a second Foot view attached to the same live tmux pane.
- [`terminal-tmux-resurrect-after-server-kill.png`](terminal-tmux-resurrect-after-server-kill.png)
  shows restored historical scrollback and the restored `tail -f /dev/null`
  foreground process after the tmux server was killed.

```text
7b2ba6eccee411124e69571dff4ea04b5fc19717a936e0c3f544c95c4b7f1c34  terminal-tmux-live-before.png
6073be93c485ec9479eae538c9092e56a56c622d6b28780a6de0afbafa90a9c1  terminal-tmux-live-after-duplicate.png
79191d6c3c3746a97d5f964af32e355f9aee79eb64f8ce94aa526e7b12db172e  terminal-tmux-resurrect-after-server-kill.png
```

An isolated load of the installed `~/.tmux.conf` also returned the expected
prefix-table bindings and hook:

```text
bind-key -T prefix C-s run-shell -b "python3 .../terminal_session.py save"
bind-key -T prefix C-r run-shell -b "python3 .../terminal_session.py restore"
client-detached[100] run-shell -b "python3 .../terminal_session.py save >/dev/null 2>&1"
```

## Power menu and hibernation

[`power-menu-session-actions.png`](power-menu-session-actions.png) shows all
seven explicit actions, including the clean/reconstruct distinction and the
exact-resume entries. SHA-256:

```text
f135a970b2272e340bd2bd6423325475331f0aabbfdc0c043589597cd0d92b9e  power-menu-session-actions.png
```

Read-only command:

```sh
python3 hibernate_setup.py check --json
```

The command correctly exited 1 (`NOT READY`). The captured report is
[`hibernate-readiness.json`](hibernate-readiness.json), SHA-256
`236d629abb492ce36d50c9117c544d2e815798b0e580867c74a5c6715f397408`.
It proves the current machine has only zram, resume device `0:0`, an unencrypted
ext4 root and no logind hibernate authorization. Unit tests prove the power menu
does not call systemd when this preflight fails.

## Final live desktop transaction

The exact save path used by the reconstructing power actions was exercised once
against the running desktop, without a `--then` command:

```sh
python3 sway_session.py save --reason final-live-proof
```

The final run committed successfully in **18.535 seconds** and left the current session
armed for startup restore:

```text
Sway snapshot       aacbc32d-9f3f-403f-9f53-66239fc02ddc
desktop             12 launchable windows, 8 workspaces, 1 output
browser             4 windows, 10 tabs, 10 artifacts, encrypted
browser snapshot    20260710t152653561368z-d7f15d7d
Temporary Chats     1; two structured turns; MHTML present; archive preferred
terminal adapter    safe no-op: the pre-existing terminals are not on a tmux server
overlay             1 encrypted output image; 12-window dismissal target
```

The existing non-tmux terminals were deliberately not replaced or killed; the
new `$mod+Return` launcher makes subsequent terminals durable. The live browser
reported expected nonfatal warnings for one `chrome://` page, which extension
APIs cannot inspect, plus best-effort screenshot permission/deadline failures
from the already-loaded worker. Those bounded eight-second screenshot waits
explain this run's latency; all accessible DOM/MHTML capture and the Temporary
Chat archive succeeded. The extension code on disk now limits screenshots to
the focused window on the next Chromium start.

The running browser also has one installed PWA sharing PID 1311. The loaded
pre-upgrade worker reported four captured windows while Sway had five. The new
ownership quota correctly left only that PWA unmanaged and recorded this exact
fallback command instead of dropping it or duplicating the other windows:

```text
chromium-with-session --profile-directory=Default --app-id=cinhimbnkkaeohfgghhklpknlkffjgod
```

The isolated 20-check proof above uses the current worker and demonstrates the
preferred future path: app/popup windows are captured directly, counted per PID
and restored with their unsubmitted state.

All three live files are mode `0600`:

```text
bc26da4a06a35b59a881bae6e6aaa920ea7f64c806b94080fc088859fe6021c3  ~/.local/state/wifi-popup/sway-session-report.json
183e696f770b56cd391b144067e8b12d31f2b2fc228ab95ec65413107c684e96  ~/.local/state/wifi-popup/sway-session.json
be08f8b19a0f1f78f6300753e01d1dffd9277dc72f1c804378e3430ce410b5ea  ~/.local/state/wifi-popup/chromium/20260710t152653561368z-d7f15d7d.wsnap
```

No restore was run over the still-live desktop; the isolated browser and tmux
tests above cover process destruction and reconstruction without duplicating or
replacing the user's current applications.

## Static and live integration validation

All of these completed with exit status 0:

```sh
python3 -m compileall -q . -x '(^|/)(node_modules|\.git|proof/artifacts)/'
node --check chromium_session/extension/service_worker.js
node --check chromium_session/extension/content_checkpoint.js
bash -n build.sh terminal-launch chromium_session/bin/* *.sh popupctl
python3 -m json.tool chromium_session/extension/manifest.json
sway --validate --config staging/sway-config
sway --validate --config staging/live-sway-config
sway --validate --config ~/.config/sway/config
chromium_session/bin/install --browser chromium
./build.sh
swaymsg reload
```

The native manifest was installed at
`~/.config/chromium/NativeMessagingHosts/com.wifi_popup.session.json`, mode
`0600`. After the build and Sway reload, `chromium-session status` reported one
connected regular extension context, one rolling context and the private broker
socket. Exactly one broker process was running. A final Sway-tree check found
the original ChatGPT window still at container 154 with PID 1311.

The resident popup host was then started through Sway, reported its live PID,
accepted `popupctl open power`, published `active=power`, accepted the matching
close command and remained running. This verifies the rebuilt hosted power menu
is active in the current desktop, not just valid on disk.

One live-profile step remains intentionally manual: Chromium's extension
Details page must have **Allow in Incognito** enabled once. The isolated GUI
proof demonstrates that the implementation works when that browser-controlled
permission is granted.
