# Codex Sway Sandbox

This gives you a reusable `sway` desktop sandbox inside Podman with:

- one headless `sway` output
- browser access through `noVNC`
- native monitor-filling attach of the desktop (`./sandbox attach`)
- `wtype` (keyboard) and `wlpointer` (cursor/clicks) for scripting the headless seat
- SSH or local exec access to the sandbox shell
- MIME-aware clipboard export, switching to two-way sharing while attached
- your `~/desktop-manager` deployed into each instance by default
- your host explicit Arch packages installed into the image at build time
- host-mounted `codex` and `claude` CLIs
- VNC on port `5900`
- browser access through `noVNC` on port `6080`

## Open an agent on a repo

```bash
./sandbox ~/repos/desktop-manager
```

When the argument is a directory, `sandbox` treats it as a git repo hosted on the
self-hosted Forgejo server (see `~/repos/git-server`) and:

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
(`~/repos/git-server/scripts/new-agent.sh`).

Inside the sandbox, run **`close`** to kill the container and remove the instance
(these `<dir>` sandboxes are throwaway, so this keeps them from piling up). It
warns first if you have uncommitted changes or unpushed commits (`close -f` to
force). The host launcher opens a local tmux session named after the container
(for example `sandbox-default`) and SSH attaches to a tmux session named
`controller` inside the sandbox. Plain **`exit`** ends the controller shell and
closes the local tmux session while leaving the container running; detach from
tmux or reconnect with `./sandbox <name>` (see `sandbox list` for the name) to
return to the same in-sandbox controller session. Clean up later with
`sandbox kill <name>`. A reattached session gets the same `new-task`/`open-pr`
tooling and `close` command as the original session.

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
`instances/<name>/` home and workspace, so no data is lost.

## Layout

- `Containerfile`: image build
- `config/`: sandbox and fallback config
- `container/entrypoint.sh`: starts `dbus`, `sway`, `sshd`, `wayvnc`, and `noVNC`
- `scripts/`: host-side helpers
- `sandbox`: single entrypoint for create/reuse/kill flows
- `instances/<name>/`: per-sandbox persistent home and workspace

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

By default the sandbox gets full host network access (host network namespace,
`NET_RAW`/`NET_ADMIN`, `/dev/net/tun`) — it shares the host's wifi/ethernet
namespace while still listening on the per-instance ports printed by the
launcher. Opt out to isolate it on Podman's NAT bridge instead:

```bash
./sandbox --no-host-network
```

Create or reuse a named sandbox and enter it:

```bash
./sandbox claude-test
```

Other settings are also flags instead of env vars prefixed on the command:

```bash
./sandbox --profile=minimal --display-size=1920x1080 --ssh-port=2300 claude-test
```

Run `./sandbox --help` for the full list (profile, display size, ports,
host network toggle, podman userns/user, `--no-ssh` for scripting).

Host audio, bluetooth, and battery/AC info are off by default (unlike
networking, none are needed for the core agent workflow, and bluetooth in
particular hands the sandbox the whole host system D-Bus, not just bluez).
Opt in per sandbox:

```bash
./sandbox --audio --bluetooth --battery claude-test
```

- `--audio` passes through the host's PipeWire socket (and the Pulse
  compatibility socket if present).
- `--bluetooth` passes through `/run/dbus/system_bus_socket` so `bluetoothctl`
  and other bluez clients work against the host's `bluetoothd`.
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

After `./sandbox` or `./scripts/start <name>`, open the `browser=` URL printed by
the launcher. From inside the sandbox (ssh or the agent shell), run
`sandbox-url` to print the same `browser=`/`vnc=`/`ssh=` info without needing
to go back to the host terminal.

When a sandbox starts, the host launches a clipboard bridge for that instance.
While detached, it mirrors text, images, and file URI lists copied inside the
sandbox out to your host clipboard, but never imports the host clipboard. Native
attach switches the bridge to bidirectional sharing and seeds the sandbox with
the current host clipboard; detach restores one-way export.

## Monitor View (attach / detach)

The browser view is not the only way in: the whole sandbox desktop can fill a
real host monitor as a **borderless native window — no VNC in the loop** — and
be released again without stopping anything.

```bash
./sandbox attach                 # put the default sandbox on the focused output
./sandbox attach --output=DP-1 claude-test
./sandbox detach claude-test     # release from the host
```

From inside the sandbox (ssh or the agent shell):

```bash
sandbox detach                   # release the monitor; the sandbox keeps running
```

How it works: every new container gets the host compositor's wayland socket
mounted in (`--no-host-display` to opt out), and sway inside boots with a
second, initially windowless wayland backend against it next to the headless
one. `attach` asks that sway for a new output (`swaymsg create_output`), which
materializes as a native window on the host compositor; the host sway then
makes it a borderless floating window covering the chosen output, and the
sandbox's headless output is disabled so all workspaces land on the monitor.
Unlike compositor fullscreen, this keeps normal TOP popups above the sandbox
and waybar's OVERLAY layer above the popups. Frames are handed
over as wayland buffers and input goes in directly — none of the
encode/stream/decode latency of the VNC path.

The host output's mode and scale are never changed. The sandbox image includes
a narrowly patched wlroots Wayland backend which presents the nested desktop as
a proper integer-HiDPI client: its render buffer is twice the host output's
logical size and is declared with Wayland buffer scale `2`. This keeps sandbox
text at the same apparent size as host text while avoiding fractional
interpolation blur, without rearranging or rescaling host windows.

While attached, the http://noVNC browser view (and raw VNC) is **off**: the
`sandbox-view` controller inside the container stops wayvnc+noVNC on attach
and restarts them on detach, so there's exactly one way in at a time.
`sandbox-url` says so while it's off.

`--wifi` mounts the host system D-Bus into a newly created sandbox so its
NetworkManager-backed Wi-Fi popup and `nmcli` can view and change the host's
networks. This intentionally grants access to the whole system bus, like
`--bluetooth`. `--battery` exposes host battery data and enables the sandbox's
battery Waybar module; without it the module is omitted. The KeePass module is
always omitted from the sandbox Waybar.

`detach` (from either side), closing the window, or killing the sandbox all
end the session the same way: workspaces move back to the headless output at
its configured `--display-size`, and the browser view comes back. The
in-sandbox `sandbox detach` works by touching `~/.sandbox/detach-request` in
the bind-mounted home; a host-side watcher started by `attach` (same pattern
as the clipboard bridge) picks it up, so the sandbox never gets any direct
control over the host.

Caveats: the wayland backend must exist from sway's start, so containers
created before this feature (or with `--no-host-display`) can't attach —
recreate them after rebuilding the image (`./scripts/build`). The socket
mount means the sandbox holds a client connection to your compositor for its
whole life: it can open windows on your desktop, but sees only its own
surfaces and input, like any wayland client. If the host compositor restarts,
that connection (and with it the sandbox's sway) dies — treat sandboxes as
per-login-session when using attach. As with the browser view, the host WM
still grabs Super/Mod4, so use the Ctrl+Alt alias bindings inside.
Holding Ctrl+Alt keeps both bars visible until either modifier is released.
The bars remain pointer-interactive; clicking a popup button keeps the bar and
popup open after release, matching the host desktop's popup behavior.

## Driving the UI

Agents (and scripts) drive app windows with **`ui`**, a semantic automation
layer that merges sway's window geometry with the AT-SPI accessibility tree:
widgets are addressed by role and label instead of guessed pixel coordinates,
actions retry until the widget exists, and waits poll real UI state instead of
sleeping.

```bash
ui inspect                          # every widget: selector + on-screen center
ui click 'button:Submit'            # click a widget's center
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
reliable on-screen coordinates for `ui` either) — use `ui invoke`, keyboard
navigation, layout constants, or a screenshot for those.

## Notes

- The default profile deploys your live `~/desktop-manager` repo inside the sandbox.
- `Mod4` bindings come from `desktop-manager/config/sway/config`.
- `codex` and `claude` run from your host-installed Node module trees mounted read-only into the container.
- Rebuild the image after changing host packages with `./scripts/build`.
- `instances/<name>/home` persists container-side home state for that sandbox.
- `instances/<name>/workspace` is the working directory you can share across agents.
- If rootless Podman user namespace setup is constrained, override it per launch with `./sandbox --podman-userns=host`.
