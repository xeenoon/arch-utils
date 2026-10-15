# Tailscale web cockpit

The cockpit replaces the Android/Termux SSH prototype with a host-local ASP.NET
Core website. A phone connects to Kestrel through Tailscale Serve HTTPS. Kestrel
binds only `127.0.0.1`; the browser has no SSH key and never connects to a
container port. Terminal sessions are host-side PTYs which invoke the existing
`scripts/ssh <name>` loopback path and persistent tmux session.

```text
Samsung A35 browser
        |
        | tailnet-only HTTPS / WSS
        v
Tailscale Serve :443
        |
        `-- 127.0.0.1:5173 ASP.NET Core
                |-- catalog / lifecycle / notifications
                |-- host PTY -> persistent host tmux shell
                `-- sandbox PTY -> scripts/ssh -> 127.0.0.1:<instance SSH>
                                                `-> sandbox-controller / tmux shell
```

Tailscale **Serve** is required. Do not use Funnel: Funnel intentionally makes a
service public. Container SSH, VNC, and noVNC ports remain bound or forwarded to
host loopback exactly as before.

## Run a local preview

Prerequisites are .NET SDK/runtime 10, Node/npm, a C compiler, Podman, tmux, SSH,
and Tailscale. From the repository:

```bash
./scripts/cockpit
```

Open `http://127.0.0.1:5173`. Desktop browsers are deliberately constrained to
the Samsung Galaxy A35 CSS viewport, 393×851. On the phone it fills the available
`100dvh` without rendering a tablet/desktop layout.

## Install and publish inside the tailnet

Log Tailscale into the host, enable MagicDNS, and apply a grant narrowed to the
owner's identity or device group and `tag:sandbox-host` TCP port 443. The example
in `deploy/tailscale-grants.example.json` uses all tailnet members and should be
narrowed when the tailnet has other users.

```bash
sudo tailscale set --operator="$USER"  # one-time permission to manage Serve
./scripts/install-cockpit
./scripts/cockpit-tailnet
```

The second command prints the exact `https://HOST.TAILNET.ts.net/` URL. Keep the
system-wide `tailscaled` service enabled and enable lingering for a dedicated
headless account if it must run without a login:

```bash
sudo loginctl enable-linger sandboxd
```

The installed user service is restart-on-failure and runs as the unprivileged
repository owner. It cannot use systemd mount-namespace hardening such as
`ProtectSystem`, `ProtectHome`, `PrivateTmp`, or `NoNewPrivileges`: rootless Podman
needs to create a user/mount namespace, execute `newuidmap`, and access its state
under the user's home and runtime directory. The application boundary instead
comes from the dedicated unprivileged account, Kestrel's loopback-only listener,
Tailscale grants, allowlisted operations, and rootless container isolation.
Sandbox create/start operations move into independent user scopes, so restarting
or upgrading the cockpit does not kill the containers it launched.
Inspect the service with:

```bash
systemctl --user status codex-sandbox-cockpit
journalctl --user -u codex-sandbox-cockpit -f
tailscale serve status
```

## Phone acceptance test before installing anything

1. Run `./scripts/test-cockpit`; it builds, starts an isolated test server,
   validates API/security headers and renders the 393×851 viewport in headless
   Chromium.
2. Run the service and `./scripts/cockpit-tailnet`.
3. From a second tailnet device, open the printed HTTPS URL. Confirm the status
   says `Tailscale HTTPS connected`; an `http://127.0.0.1` preview intentionally
   says `Local preview connected`.
4. Open **New**, verify **Cancel** closes the dialog with an empty required name,
   then select a Git repository. A unique sandbox name is generated and the
   selected repository is cloned through the existing Forgejo workflow. Only
   repositories registered on Forgejo can complete that workflow.
5. Start a known stopped sandbox, open **SSH Terminal**, run
   `printf 'COCKPIT_TAILSCALE_OK\\n'`, rotate the device, and reconnect. The text
   and shell survive because tmux remains on the host.
6. Attach from browser A, then browser B. B must name A and require **Kick device
   and connect**. Taking over detaches A without killing tmux or the container.
7. Open **Laptop SSH**, run `printf 'HOST_TAILSCALE_OK\n'`, then use the Back
   button. Confirm the browser ownership marker clears while the host tmux shell
   survives for the next connection.
8. Open Screenshot, pause/resume the instance, and enable browser alerts. Agent
   exit events remain in server history and can optionally be mirrored to a
   self-hosted ntfy topic with `Cockpit__NtfyUrl`.

The local preview validates application behavior but is not evidence of a
tailnet route. The last acceptance test must use the printed `https://*.ts.net`
URL from another tailnet node (or a phone on mobile data with Tailscale enabled).
For a reusable host-side browser check against the real route, run:

```bash
node tests/cockpit-browser-test.mjs https://HOST.TAILNET.ts.net/ \
  /tmp/cockpit-tailnet-a35.png --live
```

## Operational notes

- Web mutations require a non-simple same-origin header; WebSockets require a
  matching `Origin`. Security headers deny framing, plugins, camera, microphone,
  USB, cross-origin scripts, and cross-origin connections.
- **Laptop SSH is a shell as the unprivileged cockpit service account.** Anyone
  allowed to open the cockpit can operate that account, so the Tailscale grant
  for TCP 443 must be scoped to the owner's identity/devices rather than a broad
  tailnet group.
- Process arguments are passed without `eval` or interpolation and sandbox names
  use the same 64-character allowlist as `instance-state`.
- Repository choices are server-discovered immediate children of the configured
  repository root. The browser receives opaque directory names, and the server
  resolves selections back through that allowlist instead of accepting paths.
- Screenshot transport is a raw non-PTY SSH exec channel so PNG bytes are not
  modified. Live noVNC is intentionally not republished; that would widen the
  tailnet surface beyond this single HTTPS service.
- Terminals open as immersive Foot-style surfaces: cockpit headers and controls
  disappear, and Android/browser Back performs the explicit detach. The app sets
  xterm's hidden input to `inputmode=none` and handles touch input with its own
  five-row keyboard, so
  Android's IME does not cover the terminal. Separate word and command rows keep
  contextual and common English words apart from actions. Shell commands appear only at a shell
  prompt; full-screen programs suppress them; Neovim commands appear only while
  Neovim is active, and Ex commands such as `:w` require Normal/command mode.
  Backspace repeats when held. The measured Samsung reference geometry uses
  10/10/9/9/5 rows, 32×38 px letter keys, 6 px horizontal gaps, larger modifiers,
  and a 186 px spacebar at the A35 viewport. One-finger dragging scrolls terminal
  history; a two-finger pinch resizes and persists the Foot font. The swipe lab is
  sandbox-independent and stores labelled personal samples in browser local
  storage.
- Host Fontconfig supplies the actual Foot and Sway fonts to the browser.
  Cockpit panels, borders, gaps, and colors mirror Sway, Waybar, Wofi, and Dunst,
  while the dashboard background stays intentionally plain black.
- Successful and failed agent exits are emitted by a supervising wrapper. The
  clarification event remains best-effort by design because autonomous Codex and
  Claude runs do not expose a stable clarification API.
