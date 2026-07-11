# Full session preservation

wifi-popup now has two deliberately separate ways to leave the machine:

- **Suspend / Hibernate** preserves the running kernel and application memory.
  This is the only byte-exact continuation path.
- **Restart / Power off — reconstruct session** commits an encrypted,
  transactional reconstruction snapshot before asking systemd to restart or
  power off. On the next Sway start it recreates browser pages, terminal
  workspaces, application windows, workspaces, geometry and focus.

The reconstruction path is designed to get as close as practical to an
already-running desktop while still surviving a real process exit or reboot.
It does not describe a restarted JavaScript process as the same process.

## What changed

### Power menu

`power_popup.py` distinguishes direct, exact-memory and reconstructing actions:

- **Suspend (RAM; instant wake)** calls `systemctl suspend`.
- **Hybrid sleep — exact + fallback** and **Hibernate — resume exactly** run a
  fresh safety preflight immediately before systemd. They refuse to proceed if
  the kernel, logind, persistent swap, resume target or encryption checks fail.
- **Restart (clean)** and **Power off (clean)** do no session capture.
- **Restart — reconstruct session** and **Power off — reconstruct session**
  hide the popup, synchronously commit every required adapter and the Sway
  snapshot, and call systemd only after success. A failed adapter keeps the
  machine running and puts the actionable error back in the menu.

This removes the old ambiguous “save session” behavior: the destructive action
and its persistence guarantee are now one transaction.

### Chromium, including Incognito

`chromium_session/` adds a Manifest V3 extension, a native-messaging bridge and
a per-user broker. The extension records regular and split-Incognito contexts
separately. A full checkpoint includes:

- normal, popup, panel and app-style windows, plus tab order,
  active/pinned/muted state, zoom, groups and bounds;
- URLs, titles, history state and the correct regular/Incognito cookie store;
- input, textarea and select values, selections and checked state;
- contenteditable HTML, scroll positions, focused elements and accessible
  frames;
- localStorage, sessionStorage and media positions;
- an MHTML page archive with current form properties materialized into its
  HTML; and
- an active-tab PNG as a last-ditch visual reference.

During restore the extension creates the destination cookie store first,
replays cookies and storage, then applies DOM state and events. If the original
page is unavailable or cannot be scripted, it opens the saved MHTML. Runtime
MHTML is `0600` and is deleted on the next broker start.

Password values are omitted by default. `save --include-passwords` is an
explicit opt-in. Ordinary form content, cookies and Incognito content are still
sensitive and are encrypted at rest.

Navigation, tab deactivation, input, change and scroll events maintain a
rolling encrypted checkpoint. `save --fast` can promote that cache for an
emergency low-latency exit, but the power menu intentionally uses the slower
full capture so it can refresh cookies, MHTML and screenshots.

The broker is single-instance locked, authenticates socket clients with
`SO_PEERCRED`, serializes captures, places strict deadlines around extension
and MHTML work, and atomically writes and fsyncs every durable file and parent
directory. A stale broker cannot remove a newer broker's socket.

Browser ownership is counted per browser PID. This matters for installed PWAs:
an app-style `chrome-<id>-<profile>` Sway window shares Chromium's PID, but an
older extension may not have captured it. Sway assigns only the number of
windows the adapter actually reported; an unmatched PWA is relaunched through
`chromium-with-session --app-id=...` instead of being silently dropped. The
current extension captures those popup/app surfaces directly and restores their
form/MHTML state as popup-shaped windows.

Chromium requires one manual security gesture for a real profile: open the
extension's Details page and enable **Allow in Incognito**. The disposable proof
profile enables this during setup; Chromium does not allow an extension to
grant itself this permission in a user's profile.

### ChatGPT Temporary Chats

A URL such as `https://chatgpt.com/?temporary-chat=true` cannot be recovered by
reloading it: there is no durable conversation URL. For these tabs the
extension now does two additional things before the renderer disappears:

1. It extracts a small structured record of user/assistant turns and message
   identifiers from the live page.
2. It marks the materialized MHTML as `archive_preferred`, so an ordinary
   `restore` or `duplicate` selects the archive even while chatgpt.com is
   online, instead of navigating to a fresh blank Temporary Chat.

The scoped command below captures only that exact URL and does not reload or
close its source tab:

```sh
chromium_session/bin/chromium-session save \
  --only-url 'https://chatgpt.com/?temporary-chat=true'
```

The live test found the requested prompt and response in the renderer and in
MHTML, but found no conversation identifier in the page or Chromium profile
that could reopen the conversation on OpenAI's server. The restored result is
therefore a visually faithful, searchable, read-only archive. Its text can be
copied into a new chat, but the old server conversation cannot honestly be made
interactive. Keeping that exact JavaScript and server-connection state requires
suspend or working hibernation.

### Terminals

`terminal-launch` makes every new Foot terminal attach to a named tmux session.
`terminal_session.py` wraps the vendored, pinned tmux-resurrect plugin and saves:

- sessions, window names and active window;
- pane split geometry and active pane;
- pane working directories;
- visible and historical pane content; and
- safely restorable foreground programs with their arguments.

Each save is an immutable numbered generation. The Sway snapshot binds itself
to that exact generation, so a later detach hook cannot silently change what a
pending desktop restore means. Restore composes with existing tmux sessions,
does not kill an unrelated server or session, verifies the reconstructed model,
and is idempotent.

The live and staging tmux configurations add:

- prefix + `Ctrl-s`: explicit terminal checkpoint;
- prefix + `Ctrl-r`: explicit terminal restore; and
- an idempotent `client-detached[100]` hook for incremental saves.

tmux can reproduce a recorded program such as `tail -f /dev/null`, editor
session or shell command, but it cannot serialize arbitrary process memory. A
program without its own restore mechanism restarts from its recorded command.
Shells that were already running before the Sway launcher change cannot be
transplanted into tmux without replacing those shells; they are left untouched
and receive the generic Sway relaunch fallback. Every terminal opened through
`$mod+Return` from now on uses the durable wrapper.

### Sway and other applications

`sway_session.py` writes schema-v2 transactional snapshots. It records the raw
Sway tree, outputs, workspaces, tiling paths, split/layout modes, percentages,
floating/fullscreen/scratchpad state, geometry, focus, process argv, executable
and working directory.

Save adapter order is browser, terminal, then overlay. Restore order starts the
overlay first, installs workspace/output layout, then restores browser and
terminal adapters and launches remaining applications. Adapter ownership keeps
Sway from launching a second Chromium or Foot for windows already recreated by
those adapters.

The local Sway 1.12 build does not implement i3's `append_layout`. The restorer
detects that response and reconstructs workspace placement, split direction,
layout mode, floating position/size and deferred tiling percentages through
normal Sway IPC. The report records that fallback rather than silently claiming
placeholder support.

Snapshots and adapter bindings are immutable and fsynced. A retry journal is
scoped to the boot ID and exact `SWAYSOCK`; if restore is interrupted, completed
adapters are skipped on retry in that compositor instance. The pending snapshot
is archived only when all required adapters and windows succeed.

The live Sway configuration now uses `terminal-launch` for terminal bindings,
`chromium-with-session` for Chromium bindings, and runs the one-shot restorer
at Sway startup.

### Instant visual continuity

`session_overlay.py` captures every active output after the power popup hides,
encrypts the images before they leave `$XDG_RUNTIME_DIR`, and restores them as
a layer-shell veil as soon as Sway starts. The veil fades when the saved window
count returns or after a bounded timeout. It makes startup appear immediate;
the actual applications become interactive underneath as their adapters finish.

This overlay is a visual bridge, not a fake claim that the applications are
already running.

### Exact hibernation guard

`hibernate_setup.py check` examines kernel sleep support, logind capability,
RAM/image sizing, disk-backed swap, resume device/offset and the encryption
stack below `/`.

The guarded installer will only create a root swapfile when the root filesystem
is already encrypted. It has no plaintext override because persisting RAM would
also persist Incognito and key material. It backs up boot configuration,
updates resume arguments and the initramfs hook, and rolls the boot files back
if initramfs generation fails.

On this machine exact hibernation is currently and intentionally **not ready**:
the only swap is zram, `/sys/power/resume` is `0:0`, `/` is plain ext4 on
`/dev/nvme0n1p5`, and logind reports `CanHibernate=na`. The exact actions now
fail closed. No hibernate or reboot was triggered during testing.

## Storage and security

Default private state locations are:

```text
~/.local/state/wifi-popup/chromium/       encrypted browser snapshots
~/.local/state/wifi-popup/terminal/       tmux generations and private scrollback
~/.local/state/wifi-popup/sway-session*   pending/archived desktop transaction
~/.local/state/wifi-popup/adapter-generations/
$XDG_RUNTIME_DIR/wifi-popup-chromium/     private socket and temporary MHTML
```

Browser snapshots are gzip-compressed JSON/artifacts encrypted with AES-256-GCM.
The broker prefers an unlocked Secret Service collection. If none exists on
first use, it creates a private `0600` fallback key and reports the weaker
`private-key-file-access-control-only` trust level. If encrypted snapshots
already exist and neither that exact key nor Secret Service is available, it
fails closed instead of inventing a key and orphaning the data. A later Secret
Service migration verifies the same key before deleting the fallback.

All state directories are `0700`; keys, snapshots, metadata, captured
scrollback and plaintext runtime archives are `0600`. Atomic replacements are
fsynced along with their containing directories.

Runtime prerequisites exercised by the implementation are Chromium, tmux,
Foot, Sway/swaymsg, grim, GTK3 + gtk-layer-shell, Python's `cryptography` and
Pillow packages, and the standard Arch hibernation tools (`findmnt`, `lsblk`,
`filefrag`, `mkswap`, `swapon`, `mkinitcpio`). Secret Service/`secret-tool` is
preferred but optional; the fallback key mode is reported explicitly.

## Operation and recovery

Useful read-only status commands:

```sh
chromium_session/bin/chromium-session status
chromium_session/bin/chromium-session list
python3 terminal_session.py status
python3 sway_session.py status
python3 session_overlay.py status
python3 hibernate_setup.py check
```

Manual saves/restores and browser duplication:

```sh
chromium_session/bin/chromium-session save
chromium_session/bin/chromium-session duplicate
python3 terminal_session.py save
python3 terminal_session.py restore
python3 sway_session.py save --reason manual
python3 sway_session.py restore
```

`restore` is safe to rerun: browser duplication is only requested by the
explicit `duplicate` command, terminal restore checks its model before invoking
the plugin again, and Sway records completed adapter phases. A missing snapshot
is a successful no-op. A failed transactional Sway restore retains its pending
snapshot and detailed report for diagnosis.

## Verification

The reproducible commands, measured results, evidence hashes and screenshots
are recorded in [`proof/VERIFICATION.md`](proof/VERIFICATION.md). The key
automated result is **50 passed**. GUI proofs use isolated Chromium/tmux state
except for the explicitly requested, non-destructive scoped capture of the live
Temporary Chat on workspace 8.
