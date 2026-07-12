# Codex Sway Sandbox

This gives you a reusable `sway` desktop sandbox inside Podman with:

- one headless `sway` output
- browser access through `noVNC`
- `wtype` (keyboard) and `wlpointer` (cursor/clicks) for scripting the headless seat
- SSH or local exec access to the sandbox shell
- one-way clipboard export from sandbox to host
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
   required workflow — work on a `wip/*` branch, commit, push, then open a PR with
   `open-pr`, whose description must list **all changes plus proof they work**.
   These injected docs are kept out of commits so they never land in the PR,
4. ssh's you into the repo directory with a **claude / codex / shell** chooser.

The agent opens a pull request against `main`; you review and merge it on the
Forgejo web UI. Adding a dedicated bot account per agent is a later step
(`~/repos/git-server/scripts/new-agent.sh`).

Inside the sandbox, run **`close`** to kill the container and remove the instance
(these `<dir>` sandboxes are throwaway, so this keeps them from piling up). It
warns first if you have uncommitted changes or unpushed commits (`close -f` to
force). Plain **`exit`** just detaches and leaves the sandbox running — reattach
or clean up later with `sandbox list` / `sandbox kill <name>`.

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

To put the sandbox directly on the host network stack instead of Podman NAT:

```bash
SANDBOX_NETWORK=host ./sandbox
```

In `host` mode the sandbox shares the host's wifi/ethernet namespace, while
still listening on the per-instance ports printed by the launcher.

Create or reuse a named sandbox and enter it:

```bash
./sandbox claude-test
```

Kill the default sandbox:

```bash
./sandbox kill
```

Kill every sandbox container managed by this project:

```bash
./sandbox kill all
```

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
It mirrors text copied inside the sandbox out to your host clipboard, but never
imports your host clipboard into the sandbox.

## Driving the UI (clicks)

Both injection tools are bundled in the image. `wtype` types into whatever
surface holds keyboard focus, but the headless seat has no real input devices,
so it cannot move the cursor or click. `wlpointer` fills that gap: it injects
real pointer motion, clicks and scroll through the
`zwlr_virtual_pointer_manager_v1` protocol the compositor already exposes, so
scripts and agents can drive the desktop the same way a VNC viewer would. A
click issued this way goes through sway's normal input path, so click-to-focus
works — including handing keyboard focus to layer-shell popups.

```bash
wlpointer move-click 402 450        # move to 402,450 and left-click
wlpointer move-click 800 120 right  # right-click at 800,120
wlpointer move 200 200              # just move the cursor
wlpointer scroll 0 3                # scroll down 3 steps
wlpointer --help                    # full command list
```

Coordinates are absolute pixels on the output (default `1600x900`). Layer-shell
popups do not appear in `swaymsg -t get_tree`, so their click targets come from
their own layout constants or a screenshot, not from the tree.

## Notes

- The default profile deploys your live `~/desktop-manager` repo inside the sandbox.
- `Mod4` bindings come from `desktop-manager/config/sway/config`.
- `codex` and `claude` run from your host-installed Node module trees mounted read-only into the container.
- Rebuild the image after changing host packages with `./scripts/build`.
- `instances/<name>/home` persists container-side home state for that sandbox.
- `instances/<name>/workspace` is the working directory you can share across agents.
- If rootless Podman user namespace setup is constrained, override it per launch with `SANDBOX_PODMAN_USERNS=host ./sandbox`.
