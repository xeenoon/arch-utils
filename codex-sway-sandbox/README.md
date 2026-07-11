# Codex Sway Sandbox

This gives you a reusable `sway` desktop sandbox inside Podman with:

- one headless `sway` output
- browser access through `noVNC`
- SSH or local exec access to the sandbox shell
- your `~/desktop-manager` deployed into each instance by default
- your host explicit Arch packages installed into the image at build time
- host-mounted `codex` and `claude` CLIs
- VNC on port `5900`
- browser access through `noVNC` on port `6080`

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

Create or reuse the default sandbox and enter it:

```bash
./sandbox
```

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
the launcher.

## Notes

- The default profile deploys your live `~/desktop-manager` repo inside the sandbox.
- `Mod4` bindings come from `desktop-manager/config/sway/config`.
- `codex` and `claude` run from your host-installed Node module trees mounted read-only into the container.
- Rebuild the image after changing host packages with `./scripts/build`.
- `instances/<name>/home` persists container-side home state for that sandbox.
- `instances/<name>/workspace` is the working directory you can share across agents.
- If rootless Podman user namespace setup is constrained, override it per launch with `SANDBOX_PODMAN_USERNS=host ./sandbox`.
