# Codex Sway Sandbox: Architecture and Capabilities

Codex Sway Sandbox is a disposable-but-resumable Linux desktop for coding
agents. Each instance is a rootless Podman container running its own headless
Sway/Wayland desktop, SSH service, and optional remote-view stack. It gives an
agent a real graphical desktop it can inspect and test, without making the host
desktop, host network, or host devices ambient capabilities.

## At a glance

```text
host launcher (./sandbox)
  ├─ per-instance state: instances/<name>/{home,workspace,meta}
  ├─ rootless Podman namespaces, resource limits and private NAT
  ├─ sandbox container
  │    ├─ dbus + headless Sway + Waybar + XWayland
  │    ├─ SSH, optional WayVNC/noVNC, Codex and Claude CLIs
  │    ├─ UI automation: ui, ui-vision, grim, wlpointer, wlkeyboard, wtype
  │    └─ optional, exact host channels and hardware grants
  └─ host-side brokers: authenticated Forge access, clipboard, VNC forwarding,
     native monitor attachment, and the Tailscale Cockpit
```

Instances retain only their `home` and `workspace` directories across a
container recreation. This preserves an agent's checkout, caches, and local
configuration, while replacing runtime processes and mounts after a crash or
when the selected image/security version changes.

## Core desktop and access model

The container starts a single `1600x900` headless Sway output by default.
`dbus`, Sway, Waybar, SSH, and the VNC services are orchestrated by the
container entrypoint. This is a real Wayland session, not a fake framebuffer,
so GTK, browsers, Electron applications, XWayland applications, and automation
all follow normal desktop code paths.

- **SSH is the normal entry point.** The only continuously published container
  port is the per-instance SSH port bound to host `127.0.0.1`.
- **Browser viewing is deliberately gated.** WayVNC and noVNC listen only in
  the container network. `./sandbox view <name>` first authenticates `sudo` on
  the host, then creates SSH forwards bound to host loopback for up to one hour.
  The sudo password is never given to the container.
- **Native monitor attachment avoids VNC.** `./sandbox attach --output DP-1
  <name>` asks the nested Sway session to create a temporary Wayland output on
  the host compositor. Host Sway sees this as a native `wlroots` window, fits it
  to the requested monitor, and the sandbox moves its workspaces there. Detach,
  close the window, or issue `sandbox detach` to restore the headless output.
  This is convenient local desktop integration, not an additional isolation
  boundary.
- **Clipboard sharing is opt-in.** `--clipboard` permits bidirectional plain
  text, PNG, and JPEG transfer only, with a 16 MiB maximum; arbitrary MIME data
  and file URI lists are refused.

The host-side Cockpit is a separate ASP.NET Core phone-oriented dashboard,
published privately through Tailscale Serve. It provides instance lifecycle
controls, host and sandbox terminals, screenshots, clipboard actions, and a
mobile keyboard. Terminal ownership is device-scoped: another browser must
explicitly take over, which detaches that browser but leaves the shell/tmux
session running.

## Isolation and security posture

The agent has passwordless sudo *inside* its container, so container root is
not assumed trustworthy. The protection comes from rootless Podman user,
mount, PID, and network namespaces plus a small set of explicit host brokers.
The default network is private `pasta` NAT with no host-loopback mapping; it
does not provide host networking, the Podman socket, host system D-Bus,
Bluetooth, or NetworkManager.

The launcher also drops `NET_ADMIN`, `NET_RAW`, and `MKNOD`, masks raw USB,
TTY, video, and DRM sysfs inventories, and applies memory, CPU, PID,
file-descriptor, and shared-memory limits. Old containers or containers built
for a different image variant are recreated rather than reused. Rootless
containers still share the host kernel, so deliberate hardware exposure and
agent credentials remain meaningful residual risk.

Mounted inputs are narrowly scoped: persistent instance data, instance SSH
keys, a sanitized device manifest, optional audio/battery paths, and read-only
authentication seed files. The sandbox copies agent credentials into its own
persistent home on first start; it never writes the host credential files.
For repository sandboxes, a host Unix-socket Forge broker retains the token and
permits only assigned-repository Git smart HTTP and limited PR API operations.

## Hardware and host-channel forwarding

Nothing physical is forwarded by default. Audio (`--audio`) mounts the host
PipeWire socket and, where available, Pulse compatibility socket; `--battery`
bind-mounts `/sys/class/power_supply` read-only. These are per-instance
opt-ins. Raw system D-Bus channels that would expose Bluetooth or
NetworkManager have been intentionally removed.

### Device-grant flow

Hardware access needs **both** a host allowlist decision and an instance grant:

```text
discover current hardware
  → allow stable identity in ~/.config/codex-sway-sandbox/devices.json
  → grant that identity + mode to one instance
  → re-resolve it at container start
  → generate a sanitized manifest and exact Podman mount/device arguments
```

For example:

```bash
./sandbox devices discover
./sandbox devices allow serial:usb-Espressif_USB_JTAG_serial_debug_unit-if00
./sandbox devices grant firmware serial:usb-Espressif_USB_JTAG_serial_debug_unit-if00 rw
./sandbox devices list firmware
./sandbox devices revoke firmware serial:usb-Espressif_USB_JTAG_serial_debug_unit-if00
```

Discovery uses stable identities rather than remembering an unsafe transient
path: `/dev/serial/by-id` for serial devices, `/dev/v4l/by-id` for cameras,
filesystem UUIDs for removable mounted storage, USB vendor/product/serial (or
topology when no serial exists), and output names for monitors. At every start
the launcher checks that the identity is still both allowlisted and present,
then resolves its current path. A stale grant therefore does not quietly point
at a newly reused `/dev/tty*`, video node, USB bus address, or mount.

| Device kind | What the sandbox receives | Modes and limits |
| --- | --- | --- |
| Serial | One exact by-id character device, renamed `/dev/ttySandbox-*` | `rw` only |
| Camera | One exact V4L by-id character device, renamed `/dev/videoSandbox-*` | `rw` only |
| Raw USB | One current `/dev/bus/usb/BBB/DDD` node | `rw` only |
| Removable storage | One already-mounted filesystem under `/media/*` | `ro` or `rw`, with `nodev,nosuid,noexec` |
| Monitor | Native attachment is a separate local-Wayland path, not a device-forwarding mount | `attach` metadata is not required for `./sandbox attach` |

The `device-control` helper writes the sandbox-visible manifest containing only
friendly metadata and container paths. It does not leak the host's complete
hardware inventory. Serial/camera/raw-USB grants use Podman's exact `--device`
mapping; storage uses an exact `--volume` mapping. `--group-add keep-groups`
preserves access to an explicitly granted device's host group when needed.

An important Linux/rootless-Podman limitation is made explicit in the UI and
CLI: a device cgroup cannot reliably enforce read-only I/O for character
devices, and a read-only special-file bind does not solve that. Serial, camera,
and raw USB are consequently offered as `rw` only. Treat them as authority to
operate that physical device. Storage remains capable of an enforced read-only
mount.

### Android, Wine, and iOS variants

The large toolchains are separate image variants so they do not broaden or slow
the baseline image. `--wine`, `--android`, and `--ios` are mutually exclusive.

- **Android** contains JDK 17, pinned Google command-line SDK components,
  platform/build tools, an API 36 AOSP ATD emulator image, and an `android`
  helper for AVD lifecycle, Gradle, ADB install/launch, screenshots, UI dumps,
  gestures, and logs. It is the only variant allowed to receive `/dev/kvm:rw`,
  after the launcher verifies that it is a readable/writable character device.
  KVM is intentionally outside the generic device-grant system because it is a
  substantial kernel attack surface. Emulator/ADB/console/gRPC/VNC ports are
  not published.
- **Wine** is baked at image-build time with Wine, Mono, Gecko, Winetricks, and
  supporting tools rather than installing about a gigabyte at every boot.
- **iOS** provides a pinned iPhoneOS SDK, LLVM cross-compilation support, and
  `rcodesign`, enabling Linux builds/signing of arm64 iOS artifacts. It does
  not forward an Apple device by itself.

## UI tooling: inspect, act, see, and prove

The project treats GUI work as testable engineering rather than an opaque VNC
session. Tools are layered, so the most semantically reliable route is used
first and pixel-level tools cover inaccessible/custom rendering.

| Layer | Tools | Purpose |
| --- | --- | --- |
| Semantic UI | `ui` + AT-SPI + Sway IPC | Find widgets by role/name; inspect state, focus, values, and geometry; click, type, drag, invoke actions, and wait on actual UI state |
| Visual fallback | `ui-vision` | Analyse one fresh cursor-free screenshot locally with OmniParser V2, Tesseract OCR, and Florence icon captions; identify numbered controls/text and click a verified target |
| Pixel evidence | `grim`, `ui snapshot`, `ui measure` | Capture rendered output and assert compositor-pixel bounds, gaps, overlaps, and dimensions |
| Native input | `wlpointer`, `wlkeyboard`, `wtype` | Inject pointer, full-XKB keyboard sequences, and Unicode text through Wayland virtual-input protocols |
| Regression and timing | `ui record/run`, `ui profiler` | Replay JSON flows with failure screenshots and collect bounded accessibility/frame timing evidence |

### `ui`: accessibility-first automation

`ui` merges the Sway window tree's absolute location with AT-SPI's widget
roles, names, values, state, actions, and allocated geometry. The result is a
semantic selector such as `button:Submit` or `text:Name`, rather than brittle
screen coordinates. It retries discovery, supports condition waits, can invoke
an AT-SPI action directly for menus/popups, and can measure widgets or their
relative edge/gap geometry.

```bash
ui inspect --app demo
ui click 'button:Submit'
ui type 'Ada' --clear --enter
ui wait --label 'Saved'
ui measure 'panel:Left' 'panel:Right' --expect gap_x=5
```

Use `ui wait` for a state, window, selector, focus target, or settled layout
instead of guessing with sleeps. For layer-shell surfaces, which do not appear
in Sway's normal tree, `ui click --origin X Y` can combine a known surface frame
origin with AT-SPI-relative geometry. Otherwise use an AT-SPI `invoke`,
keyboard navigation, a layout constant, or visual/raw tooling.

### `ui-vision`: local perception for inaccessible UIs

`ui-vision` exists for canvas applications, custom drawing, Wine, or incomplete
AT-SPI. On request it captures exactly one cursor-free frame, optionally crops
to a Sway app window, and runs its local detector/OCR/captioner. It outputs
compact numbered regions: `@N*` is interactable and `@N-` is text. Pixels are
not sent to a remote perception service.

```bash
ui-vision inspect --app demo --expect-text 'Saved' --annotate /tmp/scene.png
ui-vision click Submit
```

A scene ID belongs to that captured frame. Before acting, `ui-vision click`
captures again and rejects changed pixels or window geometry, preventing a
stale coordinate click. Re-inspect after any visual change. Prefer `ui` when
accessibility is healthy; `ui-vision` is the visual fallback and a useful
independent visual check.

### Raw Wayland controls and visual proof

`wlpointer` uses `zwlr_virtual_pointer_manager_v1` for move/click/double-click,
drag, and scroll. `wlkeyboard` uses
`zwp_virtual_keyboard_manager_v1` and keeps a full XKB virtual keyboard alive
through a combo sequence, which preserves modifiers, selections, arrows, Tab,
and Backspace more reliably than per-invocation keymaps. `wtype` is the simple
choice for Unicode text. `grim` records the actual rendered output.

```bash
wlpointer drag 402 450 700 500
wlkeyboard ctrl+a --text 'replacement'
wtype 'Unicode text'
grim /tmp/rendered.png
```

Use raw coordinates only when neither semantic nor visual targeting can
represent the target. They are output-relative compositor pixels.

### Replayable flows and performance profiling

`ui record start flow.json` records successful actions; `ui run flow.json`
replays a JSON flow with a PASS/FAIL transcript and a failure screenshot. Flows
can be hand-edited to combine semantic actions, `vision-click`/`vision-wait`,
pixel assertions, and execution steps. They turn an agent-discovered UI path
into a regression test.

`ui profiler` is intentionally short-lived. It records non-mouse AT-SPI events
with wall-clock and monotonic nanosecond timestamps while polling cursor-free
frames and retaining only changed images. Its artifacts include `events.jsonl`,
baseline/changed PNGs, metadata that states sampling resolution, and a worker
log. Semantic inputs automatically add dispatch/return markers, so latency is
measured from input dispatch rather than selector lookup. The configured sample
interval is a target, not a claim of sub-interval visual precision.

```bash
ui profiler on /tmp/save-profile --app demo --interval-ms 10
ui profiler mark 'before save'
ui click 'button:Save'
ui wait --label 'Saved'
ui profiler off --expect-visual 2 --expect-a11y 1
ui profiler report /tmp/save-profile
```

For runnable examples, see `examples/ui-demo/`: the GTK demo exercises
semantic automation; `vision-canvas-flow.json` covers a PNG-only inaccessible
canvas; `vision-pages-flow.json` proves dense pixel-only navigation; and
`tooling-flow.json` demonstrates measurement and profiling assertions.

## Practical operating model

Build the baseline image with `./scripts/build`, then create or resume a
sandbox with `./sandbox <name>`. Use repository mode (`./sandbox /path/to/repo`)
when the agent should clone an assigned Forge repository and work through the
injected task/branch/PR workflow. Use `./sandbox --help` inside an instance for
the in-sandbox command directory, and `./sandbox --help` on the host for
lifecycle, variants, display, view, attachment, clipboard, and device-grant
options.

The guiding rule is capability minimisation: begin with an isolated headless
desktop and loopback SSH, then grant only the viewer, clipboard, host channel,
or single physical device required for the task.
