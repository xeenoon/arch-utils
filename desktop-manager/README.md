# desktop-manager

One repo for the full Sway desktop stack: the popup/waybar runtime, clipboard
popup, Chromium/tmux session restore, and the live configs that glue them
together.

## Desktop controls

Hold **Super** to reveal Waybar. Use **Apps** for the gallery, **★** for quick apps and the **gear** for settings. Right-click the gear to arrange monitors. **Super + I** opens settings directly. See [shortcuts, customisation and recovery](docs/control-center.md).

## What lives here

- `control-center` and `control_center/`: independent GTK settings, app gallery, favourites and display controls.
- `config/`: sway, waybar, dunst, swaylock, wofi, foot, tmux, battery-saver, and helper scripts.
- `clipboard/`: the standalone clipboard popup daemon used by the sway bindings.
- repo root: popup runtime, session restore code, Chromium native-host tooling, tests, and vendored `tmux-resurrect`.
- `assets/`: wallpaper assets referenced by the installed config.
- `docs/`: detailed subsystem documentation, including [session restoration](docs/session-restore.md).

## Build

```bash
./build.sh
```

To also install the Arch packages this setup expects:

```bash
./build.sh --install-packages
```

`build.sh` validates the repo, renders repo-path placeholders into the installed configs, backs up
any replaced files under `~/.local/state/desktop-manager/backups/`, and
validates the generated sway/waybar configs when those tools are available. It
also refreshes the live popup daemon and Waybar.

### Session restore is opt-in

The experimental Chromium/tmux/Sway session-restore stack is **off by default**.
A plain `./build.sh` gives a clean desktop: `$mod+Return` opens a plain Foot
terminal, `$browser` is plain Chromium, nothing is relaunched at Sway start, and
the power menu still shows the "reconstruct"/hibernate actions but they error out
instead of running.

To develop against the full stack, opt in:

```bash
./build.sh --session-restore
```

That wires up the tmux terminal launcher, the Chromium checkpoint extension +
native host, the one-shot restorer at Sway start, and makes the power-menu
restore actions functional. The flag writes a sentinel at
`~/.local/state/desktop-manager/session-restore.enabled`; rerunning without the
flag removes it and returns to the clean desktop. Restore only ever replays the
immediately previous session — stale rolling caches from an earlier boot are
discarded, not resurrected.

It also refreshes the stable symlink at
`~/.local/share/desktop-manager/current` and renders the live configs against
that path instead of the raw checkout location. If this repo moves, rerun
`./build.sh` once to refresh the symlink.

## Waybar appearance

Waybar uses the [Catppuccin Mocha palette](https://github.com/catppuccin/waybar)
with a mauve focused workspace, a continuous dark toolbar, and inset popup
selection indicators. Colors and spacing live in `config/waybar/style.css`;
the module layout and clock format live in `config/waybar/config`. The top bar
stays at 30 logical pixels to match the popup attachment position. The existing
hold-to-reveal behavior and popup actions are preserved.

## Python YouTube Music

The optional Python `ytmcli` player uses a dedicated workspace named
`0:__ytmcli`. Waybar only shows numbered slots for the current desktop.
The volume popup reads now-playing information from the `ytmcli` MPRIS player.

With the player installed, run `swaymsg 'workspace 0:__ytmcli'` to select
its workspace. The Sway listener launches or focuses the player. Closing
the window removes the empty workspace once you leave it. The launcher
looks for `~/repos/yt_music/bootstrap-yt-app` by default. Set `YTMCLI_DIR`
in the Sway environment if your checkout lives elsewhere.

## Workspace overview ($mod+Tab)

`$mod+Tab` zooms the desktop out onto a sphere. Workspaces run left and right
around the equator; **desktops** — a second axis this repo adds over sway's flat
workspace list — run up and down the meridian. Both wrap. Each card is one
workspace drawn as its real tiling grid, every window a tile in its actual split
geometry, and the workspace you are on starts filling the screen 1:1 before
scaling down into the facing position, so it reads as pulling back from your
desktop rather than cutting to a switcher.

It is a real sphere, not a cylinder: cards sit on a unit sphere projected
through a perspective camera, so a card off the equator is pulled inward toward
the vertical axis as well as up (~18% per row), and each card is foreshortened
along both of its own axes — narrowed as it turns away, flattened as it tips
over the top.

- `↹` / `←` `→` workspaces, `↑` `↓` desktops, `⇧`+`←` `→` windows on the facing card.
- Trackpad scrolls both axes; a mouse wheel does desktops, `⇧`+wheel workspaces.
- `1`-`9` spin straight to a workspace wherever it lives; same digit again (or `⏎`) focuses it.
- Select the **New desktop** card to open a new desktop, or press `n` to add one while browsing.
- Click a neighbour to bring it round, a window to focus it, the backdrop to dismiss.

Click the window title in Waybar or right-click **+** to open the same overview.
Hover over a window for **×** or press **Delete** to review closing it.
**Super + Shift + Q** keeps its direct close behaviour. Open **⋮** or press
**F10** to remove a workspace or desktop. The review offers to move windows
on each screen and asks separately before closing them. Desktop 1 is protected.

In **Settings → UI/UX**, hide overview buttons, navigation hints or individual
Waybar shortcuts including App gallery. **Minimal** only changes these switches.
See the [controls guide](docs/control-center.md#uiux) for shortcuts and recovery.

### Desktops

Sway has one flat list of workspaces and every name in it must be unique, so
two desktops cannot both own a workspace called "1". What they can own is a
**band** of sway's numbering:

    desktop 1  ->  sway 1..10    shown as 1..10
    desktop 2  ->  sway 11..20   shown as 1..10
    desktop 3  ->  sway 21..30   shown as 1..10

Everything follows from that arithmetic, in `desktops.py`. Which desktop you
are on is not tracked state that can drift — it is `desktop_of(focused
workspace)`. `$mod+3` means "local 3 of wherever I am", resolved by
`desktop_workspace.py`, which is what `$mod+1..0` and `$mod+Shift+1..0` are
bound to. Existing workspaces 1..10 are desktop 1 untouched, so switching this
on migrates nothing.

Hold `Ctrl`+`Mod` to open the desktop picker: a bar popup with one row per
desktop and that desktop's tabs beside it. Keep the chord held and press
`Ctrl`+`Mod`+a number to light up a desktop, then a second `Ctrl`+`Mod`+number
to land on one of its tabs; releasing either modifier closes the picker and
goes wherever you got to — the desktop alone if you only pressed one number,
nowhere if you pressed none. Right-click a desktop number or workspace chip
to review removal in the overview. Releasing the chord then has no effect.

The picker is deliberately not a sway mode. A mode would take every other
binding out of service for as long as it was up, and leave the session with no
way to open a terminal if its exit was ever missed. These are plain bindings in
the default mode and the popup takes no keyboard focus, so `$mod+Return` and
the rest keep working while it is on screen, and a missed release only costs
the popup a few seconds on screen before its own timeout takes it away.

Two consequences worth knowing:

- **The bar is fed by popupd, not by `sway/workspaces`.** waybar's own module
  cannot be filtered to one band, nor relabel sway's 11 as 1, so `custom/ws1`
  ..`custom/ws10` are published from `popupd.refresh_workspaces()` and hidden
  when the current desktop does not have that slot.
- **`workspace_compactor.py` compacts inside a band, never across one.**
  Compacting globally would rename desktop 2's first workspace (11) down to 6
  when an unrelated workspace closed on desktop 1, silently moving it between
  desktops.

The only thing persisted is `~/.config/desktop-manager/desktops.json`, a list of
desktops that should keep a row while holding nothing — sway destroys a
workspace the moment its last window closes, so a freshly made desktop would
otherwise evaporate before you could put anything in it.

Sway only renders the workspace it is currently showing, so there are no pixels
to screenshot for the workspaces you are not looking at. `workspace_shots.py`
runs a watcher inside popupd that re-captures the visible workspace 600ms after
anything moves, cacheing one small JPEG per workspace under
`~/.cache/popupd/workspaces/`. A settled screen therefore has a preview that
matches it exactly however old the file is, and the overview only stops to
re-capture when the watcher reports the screen has moved since — which is what
makes the first frame line up with the live desktop.

Any window with no cached pixels — a workspace not visited this session, a first
run, or no `grim` installed — draws as its app icon over its title instead. That
is a designed state, not a placeholder, and it is decided per window rather than
per workspace.

## Notes

- The KeePass popup (leftmost tray icon) reads `~/.config/keepass-popup.json`
  for which `.kdbx` to open, which tag marks "quick access" entries, how many
  to show, and the clipboard-clear timeout. `build.sh` points it at a bundled
  demo vault (`assets/keepass/dummy.kdbx`, master password `demo1234`) the
  first time it runs — edit the config to point at your real database. The
  popup only ever reads the vault (via `keepassxc-cli export`/`clip`); it has
  no code path that writes to it, so "quick access" tagging has to be done
  from inside KeePassXC itself.
- Runtime state intentionally still uses the existing `wifi-popup` names under
  `~/.local/state` so current session snapshots and encrypted browser captures
  keep working.
- Chromium custom `--user-data-dir` profiles need an extra
  `chromium_session/bin/install --user-data-dir ...` invocation if you use them.

## Attached USB and serial devices

The USB icon in the top tray opens a live inventory of serial ports, removable
storage, connected DRM displays, and other USB peripherals. Storage volumes
with a recognized filesystem have `Mount`/`Unmount` controls backed by
`udisksctl`; authentication and mount policy remain with udisks.

Serial adapters are identified from their USB vendor/product data, including
common ESP32/ESP8266 bridges, Arduino/RP2040 boards, J-Link, ST-Link, CMSIS-DAP,
FTDI, and CH34x/CP210x adapters. Each row reports the active baud, framing,
flow-control settings, and received throughput. `Monitor` opens or reattaches a
named tmux session in Foot. The monitor opens the device with `O_RDONLY`, ignores
terminal input, and copies received bytes unchanged to one persistent stream;
it cannot transmit to the target.

## Reserved core and memory headroom

The last physical core (both SMT siblings — `7,15` on this machine) is held
clear for the desktop. sway, waybar and `popupd` run unconfined, so they can
always schedule there. Everything launched from a terminal is confined to the
main pool by `term.slice`, and a render inherits the cgroup of the shell that
started it, so no amount of `-j16` can reach the reserve.

Opening a *new* terminal is the exception. `cpu_reserve.py` samples `/proc/stat`
at launch; if every pool CPU is above 85% busy it hands that terminal the
reserve as well, then arms a transient systemd timer to take it back after 90
seconds. The reserve is a lifeboat for getting a shell on a wedged machine, not
a second pool to sit in. When the pool is not saturated, terminals go straight
into it and the reserve is never touched.

`build.sh` derives the CPU split and the memory budget from the live machine —
there is nothing host-specific in the units. Only tasks assigned to
`background.slice` receive the smaller background memory budget and CPU pool.
Browsers, Flatpaks and other interactive applications can run in `app.slice`,
so the installer leaves that shared group uncapped.

On a normal install, the installer backs up and retires the previous
`app.slice.d/10-cpu-reserve.conf` only if its contents exactly match the
old template rendered for the current CPU and memory budget. It leaves
customized files, symlinks and unmatched configurations for manual review.
`--check-only` makes no changes. Inspect any remaining limits with
`systemctl --user cat app.slice`.

To opt a background service into this budget, add `Slice=background.slice`
under `[Service]` in its systemd user drop-in and restart that service when
convenient. Existing services are not moved automatically. A service that
starts containers in separate scopes can require separate container limits.

The memory caps matter more than the CPU split. Exceeding a cgroup `MemoryMax`
triggers an OOM kill *scoped to that cgroup*, so a runaway build dies on its
own; the kernel never reaches the global OOM path that on 2026-09-14 killed
`systemd --user`, the session D-Bus, chromium and two nvim instances.

Two steps need root and are not run by `build.sh`: delegating the `cpuset`
controller to the user manager (without it `AllowedCPUs=` is parsed and then
silently ignored), and provisioning disk swap. One script does both, and
locates the repo from its own path so it can be run from anywhere:

```sh
scripts/setup-reserved-core.sh
```

It re-runs itself under `sudo`, so call it as your normal user — invoking it
as root directly would configure root's user manager instead of yours.

Delegation only takes hold when the user manager restarts, so by default it
applies at your next login. To have it take effect immediately:

```sh
scripts/setup-reserved-core.sh --restart-manager
```

That restarts `user@<uid>.service`, which kills background user services
(podman containers, forgejo, the sandbox cockpit) but **not** sway — the
compositor runs in a login session scope, outside the user manager. Pass
`--no-swap` to skip the swapfile. The script reports whether delegation is
actually live when it finishes; check the split at any time with:

```sh
python3 cpu_reserve.py show
```
