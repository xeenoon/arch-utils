# Codex Sway Sandbox

This gives you a reusable `sway` desktop sandbox inside Podman with:

- one headless `sway` output
- sudo-gated browser access through `noVNC`
- monitor-filling local Wayland attach on host outputs
- `wtype` (keyboard) and `wlpointer` (cursor/clicks) for scripting the headless seat
- SSH or local exec access to the sandbox shell
- an explicit, size-bounded text/image clipboard bridge (`--clipboard`)
- a tracked-file export of the sibling `desktop-manager` project baked into the image
- your host explicit Arch packages installed into the image at build time
- host-mounted `codex` and `claude` CLIs
- VNC/noVNC reachable only through a host-sudo-authenticated SSH forward
- a Samsung A35-sized ASP.NET Core cockpit reachable privately through Tailscale Serve

## Open an agent on a repo

```bash
./sandbox ../desktop-manager
```

When the argument is a directory, `sandbox` treats it as a git repo hosted on the
self-hosted Forgejo server (see the sibling `git-server` project) and:

1. spins up a **fresh** sandbox instance,
2. clones the repo into it, with `origin` authenticated and reachable from inside
   the container (so the agent can `git push` and open PRs),
3. injects **`AGENTS.md`** (prepended if one already exists) describing the
   required workflow — start each task with `new-task <short-description>`
   (fetches `origin` and fast-forwards local `main` before branching, so a PR
   merged on Forgejo since the sandbox was created, or since the last task in
   it, is actually picked up instead of branching off a stale `main`), work,
   commit, push, then open a PR with `open-pr`, whose description must list
   **all changes plus proof they work**. These injected docs are kept out of
   commits so they never land in the PR,
4. ssh's you into the repo directory with a **claude / codex / shell** chooser.

The agent opens a pull request against `main`; you review and merge it on the
Forgejo web UI. Adding a dedicated bot account per agent is a later step
(`../git-server/scripts/new-agent.sh`).

Inside the sandbox, run **`close`** to kill the container and remove the instance
(these `<dir>` sandboxes are throwaway, so this keeps them from piling up). It
warns first if you have uncommitted changes or unpushed commits (`close -f` to
force). The host launcher opens a local tmux session named after the container
(for example `sandbox-default`) which SSHes straight into an interactive shell
in the sandbox — no nested tmux session inside the container. Plain **`exit`**
ends that shell and closes the local tmux session while leaving the container
running; detach from the host tmux (`Ctrl-b d`) or reconnect with
`./sandbox <name>` (see `sandbox list` for the name) to get back to the same
host-side session. Clean up later with `sandbox kill <name>`. A reattached
session gets the same `new-task`/`open-pr` tooling and `close` command as the
original session.

`close` also works from any plain named sandbox (`./sandbox <name>`), not just
`<dir>` repo sandboxes — there it just warns if `/workspace` has files in it
instead of checking git state.

Run **`sandbox --help`** from inside the sandbox at any time for a directory of
the commands available in there (`sandbox-url`, `wlpointer`, `wtype`, `claude`,
`codex`, plus `new-task`/`open-pr`/`close` when the sandbox was opened on a
repo) — this is a different command from the host-side `./sandbox` launcher.

Reattaching also self-heals after an unclean shutdown (host reboot, OOM kill).
`./sandbox <name>` reuses the running container only after an exec probe
confirms it is actually alive — a container left marked "running" or "paused"
in podman's database while its process is dead is not handed back as if healthy.
Instead the leftover is cleaned up (unpaused if needed, force-removed, its stale
clipboard bridge cleared) and the container is recreated from the persistent
`instances/<name>/` home and workspace, so persisted files are kept. Live
process state inside the old container, including running shell jobs, cannot
be restored after the container is force-removed. Reconnecting always lands
in a fresh interactive shell.

## Layout

- `Containerfile`: image build
- `config/`: sandbox and fallback config
- `container/entrypoint.sh`: starts `dbus`, `sway`, `sshd`, `wayvnc`, and `noVNC`
- `scripts/`: host-side helpers
- `sandbox`: single entrypoint for create/reuse/kill flows
- `instances/<name>/`: per-sandbox persistent home and workspace
- `src/Sandbox.Cockpit/`: tailnet-only web dashboard and terminal

## Phone web cockpit over Tailscale

The former Termux SSH prototype has been replaced by a locally hosted .NET web
cockpit. It provides the catalog and lifecycle controls, selectable host Git
repositories for fresh agent sandboxes, persistent sandbox SSH/PTTY terminals,
a direct laptop terminal, explicit device-scoped detach/takeover, desktop
screenshots, and server-owned notification history. Terminals use the host Foot
font, colors, and padding plus an in-app mobile keyboard with separate word and
active-program command rows, common-English completion, mode-aware Neovim
completions, hold-to-delete, drag scrolling, and pinch font sizing, without
opening Android's IME. Terminal sessions hide cockpit chrome and detach with the
browser/Android Back action.
The rest of the cockpit uses the host's deployed Sway font, border/gap geometry,
and Catppuccin/Waybar colors over a plain black dashboard. The browser connects
only to Tailscale Serve;
container listeners remain on host loopback.

```bash
./scripts/cockpit             # local 393×851 preview on 127.0.0.1:5173
./scripts/install-cockpit     # publish and enable the unprivileged user service
./scripts/cockpit-tailnet     # expose that loopback service with Tailscale Serve
```

See [docs/TAILSCALE_COCKPIT.md](docs/TAILSCALE_COCKPIT.md) for tailnet grants,
headless boot, security boundaries, and the phone acceptance test.

For a consolidated overview of the sandbox architecture, host/device forwarding,
image variants, Cockpit, and the complete UI automation stack, see
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Usage

Build the image from your current host package set:

```bash
./scripts/build
```

The build keeps a persistent package cache under `.local/pacman/pkg`. It seeds
that cache from readable files in `/var/cache/pacman/pkg`, then stores any new
downloads there so later builds do not fetch the same packages again.
Run the build as your normal user. The script is set up for rootless Podman,
and `sudo` can switch it onto a different network backend.

Create or reuse the default sandbox and enter it:

```bash
./sandbox
```

By default the sandbox uses rootless NAT with host-loopback access disabled.
Only SSH is published, and it binds to `127.0.0.1`; VNC/noVNC stay inside the
container network until `./sandbox view` authenticates with host sudo and
creates time-limited loopback forwards. Host networking, extra network
capabilities, and `/dev/net/tun` passthrough are not available.

Create or reuse a named sandbox and enter it:

```bash
./sandbox claude-test
```

Other settings are also flags instead of env vars prefixed on the command:

```bash
./sandbox --profile=minimal --display-size=1920x1080 --ssh-port=2300 claude-test
```

Run `./sandbox --help` for the full list (profile, display size, ports,
`--no-ssh` for scripting, and explicit optional host channels).

Host audio and battery/AC info are off by default. Raw host system D-Bus
passthrough for Bluetooth and NetworkManager has been removed. Opt into the
remaining channels per sandbox:

```bash
./sandbox --audio --battery claude-test
```

- `--audio` passes through the host's PipeWire socket (and the Pulse
  compatibility socket if present).
- `--battery` bind-mounts `/sys/class/power_supply` read-only.

Each is skipped with a warning if the underlying host socket/path isn't
present, rather than failing the launch.

Windows GUI/console apps (via Wine) are also off by default, and need a
separate image build since Wine (`wine`, `wine-mono`, `wine-gecko`,
`winetricks`, `cabextract`) is baked into the image rather than installed at
boot — installing at boot would mean re-running a ~1GB pacman install on
every freshly-created container, since only `instances/<name>/home` and
`workspace` persist across container recreation, not `/usr`:

```bash
./scripts/build --wine   # one-time (or after a rebase/update): builds the
                          # codex-sway-sandbox:wine image variant
./sandbox --wine claude-test
```

Temporary Wine build artifacts may be staged under `/mnt/windows` while the
image is being built. Treat anything this project places there as disposable
and remove it once the Wine image has been rebuilt or the artifacts are no
longer needed.

`./sandbox --wine` boots that image variant instead of the default one — it
errors out up front, before touching any container, if you haven't built it
yet. Once running, `wine` and `winetricks` are just regular commands in the
sandbox — app-specific prerequisites (e.g. `winetricks vcrun2008` for an
older MFC app) are on you to install same as anything else; `--wine` only
guarantees Wine itself is there.

The iOS cross-compilation SDK and signing utility are also isolated in their
own image variant, so an iOS toolchain issue cannot block the default, Wine,
or Android images:

```bash
./scripts/build --ios              # builds codex-sway-sandbox:ios
./sandbox --ios ios-dev
```

The iOS image provides `IOS_TOOLCHAIN_DIR=/opt/ios-toolchain`, including the
checked-in iPhoneOS SDK and `rcodesign`. See `examples/ios-triangle/` for the
cross-build fixture.

Android development is another opt-in image variant. It contains JDK 17 and
Google's official command-line SDK, emulator, API 36 platform/build tools, and
the lightweight `aosp_atd;x86_64` system image under `/opt/android-sdk`:

```bash
./scripts/build --android             # builds codex-sway-sandbox:android
./sandbox --android android-dev       # persists Android selection for this instance
./sandbox --android --no-ssh android-check
./scripts/ssh android-check emulator -accel-check
```

The `--wine`, `--android`, and `--ios` variants are mutually exclusive. Only Android instances receive
`/dev/kvm`; the launcher fails before container creation unless it is a readable
and writable character device. The default resource envelope on a 16-CPU host
is 8 GiB memory, 8 CPUs, and (for a newly selected Android instance) 2 GiB of
lazily allocated `/dev/shm`. The wrapper keeps one 2048 MiB AVD running at a
time and configures Gradle for a 2048 MiB heap with two workers.

Inside the Android sandbox, the `android` helper wraps the standard tools:

```bash
android doctor
android avd-create                 # persistent ~/.android/avd/ssh-test-api36.avd
android start
android start --window             # expose the emulator to sway/ui-vision
android build                      # ./gradlew assembleDebug
android unit-test
android lint
android instrumented-test
android install [app-debug.apk]
android launch [application.id]
android screenshot [screen.png]
android dump-ui [window.xml]
android tap 540 1200
android long-press 540 1200 1000
android swipe 540 1800 540 600 300
android text 'hello world'
android keyevent KEYCODE_BACK
android soft-keyboard on
android home
android recents
android force-stop application.id
android logcat -d
android stop
android reset
```

Run `examples/android-smoke/run-smoke.sh` inside that image for the complete
build/emulator proof, or replay its checked-in `ui run` flow as documented in
the fixture README. AVD state lives in persistent `~/.android`; the read-only
system image stays in `/opt/android-sdk`. Gradle caches live in persistent
`~/.gradle`. Budget approximately 5–8 GiB for the Android image, 2–6 GiB per
AVD, 1–4 GiB per Gradle cache, plus project-dependent APK/build outputs.

The image intentionally excludes Android Studio, a host JDK, host QEMU/libvirt,
Gradle/Kotlin packages, and `android-tools`. Projects provide `./gradlew`; the
SDK's platform-tools provides `adb`; Google's emulator provides its own QEMU.
The standard AOSP image has no Google Play services. Release keys must never be put
in the image or persistent sandbox home—only debug signing is supported here.

Kill the default sandbox:

```bash
./sandbox kill
```

Kill every sandbox managed by this project:

```bash
./sandbox kill all
```

`sandbox kill <name>` (and `kill all`) removes both the container **and** the
`instances/<name>/` directory, so killed sandboxes stop showing up in
`sandbox list`. Same for `close` run from inside a sandbox — it's available in
every sandbox session now, not just `<dir>` repo sandboxes, and always fully
removes the instance rather than just stopping the container.

List known instances:

```bash
./sandbox list
```

## Browser View

VNC and noVNC are not published when a sandbox starts. Open a one-hour view
session from the trusted host after entering your regular sudo password:

```bash
./sandbox view claude-test
./sandbox view-stop claude-test
```

The password is handled by host `sudo -v`; it never enters the container. The
view command creates SSH local forwards for the instance's web and raw VNC
ports, both bound to host `127.0.0.1`. Re-running it after expiry authenticates
again. `SANDBOX_VIEW_TTL_SECONDS` can shorten the default 3600-second lease.

Clipboard bridging is also off by default. `--clipboard` enables bidirectional
host/sandbox transfer for only plain text, PNG, and JPEG payloads, bounded to
16 MiB; arbitrary MIME types and file URI lists are rejected.

## Device Grants

Device access has two layers: a host allowlist and a per-instance grant. Stable
identities are used for serial/video by-id links, filesystem UUIDs, monitor
names, and USB vendor/product/serial identities; paths are re-resolved each
time a container starts.

```bash
./sandbox devices discover
./sandbox devices allow serial:usb-Espressif_USB_JTAG_serial_debug_unit-if00
./sandbox devices grant claude-test serial:usb-Espressif_USB_JTAG_serial_debug_unit-if00 rw
./sandbox devices list claude-test
./sandbox devices revoke claude-test serial:usb-Espressif_USB_JTAG_serial_debug_unit-if00
```

Rootless device cgroups cannot enforce read-only I/O to character devices, so
serial, camera, and raw USB grants deliberately offer only `rw`. Storage offers
enforced `ro` or `rw`. Storage grants mount only the
already-mounted filesystem beneath `/media`, with `nodev,nosuid,noexec`. The
device dropdown from desktop-manager reads only the sanitized grant manifest;
raw USB, tty, video, and DRM sysfs inventories are masked.

To attach a sandbox to a host monitor, the launcher asks the sandbox's nested
Sway to create a Wayland output on the local host compositor, moves the sandbox
workspaces onto it, and fullscreens that native host window. This is local
desktop access, so it does not use the sudo-gated VNC tunnel or monitor grants:

```bash
./sandbox attach --output=DP-1 claude-test
./sandbox detach claude-test
```

## Driving the UI

Agents (and scripts) drive app windows with **`ui`**, a semantic automation
layer that merges sway's window geometry with the AT-SPI accessibility tree:
widgets are addressed by role and label instead of guessed pixel coordinates,
actions retry until the widget exists, and waits poll real UI state instead of
sleeping.

```bash
ui inspect                          # every widget: selector + on-screen center
ui click 'button:Submit'            # click a widget's center
ui click 'text:Name' --origin 10 20 # use a known layer-shell frame origin
ui type 'Sir Lancelot' --clear      # replace the focused entry's content
ui slider 'slider:Volume' 75        # set a slider to an exact value
ui drag 'drawing area:Canvas+52,52' --to 'drawing area:Canvas+345,235'
ui wait --label 'Saved:'            # wait for real state, not sleep
ui invoke 'menu item:Quit'          # AT-SPI action, for popup menus
ui measure 'panel:A' 'panel:B' --expect gap_x=5
ui profiler on /tmp/profile --app demo --interval-ms 10
ui --help                           # the full guide
```

For custom-drawn, Wine, canvas, or otherwise inaccessible interfaces,
**`ui-vision`** classifies one current cursor-free screenshot with the local
OmniParser V2 detector, local Tesseract OCR, and local Florence icon captions.
It does not run continuously or send pixels to a service. The compact output
uses numbered interactable regions (`@N*`) and plain text regions (`@N-`):

```bash
ui-vision inspect --app demo                    # classify one fresh frame
ui-vision inspect --app demo --annotate /tmp/ui.png --show
ui-vision inspect --app demo --expect-text 'Saved'
ui-vision inspect --app demo --expect-elements 50 --expect-interactive 50
ui-vision click @12                             # click from the cached scene
ui-vision click Submit                          # unique labels also work
```

`ui-vision click` re-captures the target before acting and refuses a stale
scene. Run `inspect` again after any visual change. Prefer `ui` whenever AT-SPI
is healthy because it supplies exact roles, state, values, focus, and actions;
use `ui-vision` as visual fallback or independent cross-check. A replayable flow
can use `{"do":"vision-click","target":"Submit","app":"demo"}` to refresh
the visual scene and click in one bounded step.

`examples/ui-demo/vision-canvas.py` is the inaccessible reference case: a
Tk/XWayland canvas displays `vision-canvas.png`, manually hit-tests pointer
coordinates, and exposes no AT-SPI controls. Its `vision-canvas-flow.json`
uses `vision-click` plus `vision-wait` to find a PNG-only action and verify the
status painted into the next frame.

`examples/ui-demo/vision-pages-flow.json` is the separate dense-navigation
case. Three 1320x780 pages are rendered solely as PNGs, each with 56 manually
hit-tested controls and no accessible widgets. The flow asserts at least 50
detected interactables on every page, follows `Fleet Registry` to
`Security Review`, and then finds `Rotate Vault Key` on the final page. Add
`min_elements` or `min_interactive` to a `vision-wait` flow step when scene
density is part of the requirement.

The image includes the official 40,623,819-byte OmniParser V2 detector and its
1,083,916,964-byte Florence caption checkpoint. Detector-derived code/weights
are AGPL-3.0; the caption checkpoint is MIT. Their license texts are installed
under `/usr/share/licenses/omniparser-v2/`.

`ui measure` reports and asserts exact compositor-pixel bounds, edge deltas,
gaps, and overlaps. `ui profiler` is an opt-in performance recorder: while on,
it catalogs non-mouse AT-SPI events with nanosecond timestamps and saves each
changed cursor-free frame. Use `ui profiler mark`, `status`, `off`, and `report`
to bound and interpret a capture. The configured interval is reported as
sampling resolution rather than presented as false sub-sample precision.

Every successful action can be **recorded into a re-runnable flow**:
`ui record start flow.json`, do the task, `ui record stop`, then
`ui run flow.json` replays it step by step with PASS/FAIL and a screenshot on
failure. The agent workflow injected into repo sandboxes requires agents to
hand over any UI action sequence they develop as such a flow test case —
`examples/ui-demo/` has a demo GTK app plus `demo-flow.json` as the reference
(try `ui run examples/ui-demo/demo-flow.json` from the repo root).
The `skills/ui-tooling/` skill contains the complete agent workflow;
`examples/ui-demo/tooling-flow.json` and `test-profiler-timing.py` demonstrate
pixel assertions, bounded profiling, and cross-process timing accuracy.
The image bakes that skill into
`/usr/local/share/codex-sway-sandbox/skills/ui-tooling`; container startup
seeds it into `/home/sandbox/.codex/skills/ui-tooling` so Codex advertises it
in sandbox sessions, even though `/home/sandbox` is a persistent bind mount.
The `ui` and `ui-vision` commands are symlinks to readable source under
`/usr/local/share/codex-sway-sandbox/`, so agents can inspect the implementation
as well as run the tools.

Fresh repo sandboxes also boot with the pinned Rust 1.88.0 toolchain and a
Python virtual environment that can import the image's GTK and Pillow packages.
Because `/workspace` is bind-mounted at runtime, each new checkout gets an
ignored `.venv` symlink to `/opt/sandbox-venv` when it does not already have a
`.venv`; repositories remain free to replace it with their own environment.

Underneath sit the raw injectors, also usable directly: `wlpointer` for
pointer motion/clicks/**drags**/scroll through
`zwlr_virtual_pointer_manager_v1` (clicks take sway's normal input path, so
click-to-focus works — including handing keyboard focus to layer-shell
popups), `wlkeyboard` for key combos through
`zwp_virtual_keyboard_manager_v1` with a full XKB keymap (wtype's minimal
per-invocation keymaps drop non-character keysyms like BackSpace/Tab/arrows
in sway; wlkeyboard also keeps one virtual keyboard alive across a whole
combo sequence so selections survive between keystrokes), and `wtype` for
unicode text.

```bash
wlpointer move-click 402 450        # move to 402,450 and left-click
wlpointer drag 402 450 700 500      # press, move in steps, release
wlpointer scroll 0 3                # scroll down 3 steps
wlkeyboard ctrl+a --text 'replaced' # select-all then type, one keyboard
wlpointer --help                    # full command lists
```

Coordinates are absolute pixels on the output (default `1600x900`). Layer-shell
popups do not appear in `swaymsg -t get_tree` (and popup surfaces have no
reliable on-screen coordinates for `ui` either). When a popup's layout supplies
its frame origin, `ui click 'selector' --origin X Y` combines that origin with
AT-SPI's widget-relative geometry. Otherwise use `ui invoke`, keyboard
navigation, layout constants, or a screenshot.

## Notes

- The default profile deploys a tracked-file export of the sibling `desktop-manager`
  baked at image build time; ignored files such as `.env` are excluded.
- `Mod4` bindings come from `desktop-manager/config/sway/config`.
- `codex` and `claude` run from your host-installed Node module trees mounted read-only into the container.
- Rebuild the image after changing host packages with `./scripts/build`.
- `instances/<name>/home` persists container-side home state for that sandbox.
- `instances/<name>/workspace` is the working directory you can share across agents.
