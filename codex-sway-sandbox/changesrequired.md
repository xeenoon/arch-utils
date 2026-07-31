# Changes Required — Headless Tailnet Sandbox Host

This document is the implementation plan for turning `codex-sway-sandbox` into
a service on a headless Linux desktop that can be reached by the companion app
from authorized devices on the same Tailscale network.

The central design rule is that phones and laptops connect to one trusted host
gateway. Individual sandbox SSH, VNC, and noVNC listeners remain private on the
host. A client discovers a sandbox by name and asks the gateway to attach it
through the existing host tooling.

## 1. Fixed decisions and scope

- The host is a headless Linux desktop running Tailscale, OpenSSH, rootless
  Podman, and this repository.
- The app makes one SSH connection to the host, not one connection per
  container.
- Container SSH remains published on host loopback. Do not change
  `scripts/start` to publish sandbox ports on a LAN or tailnet address.
- Any number of known sandboxes may appear in the catalog. The number that can
  run simultaneously remains limited by host CPU, memory, and storage.
- A device has one active sandbox terminal at a time.
- A sandbox accepts one attached device at a time. A second device may either
  cancel or explicitly **kick and take over** the attachment.
- A takeover detaches the old tmux client only. It must not kill tmux, the
  shell, the agent, or the sandbox container.
- General multi-client concurrency locking is out of scope. The design assumes
  lifecycle mutations are initiated serially by the owner.
- Swipe typing, notifications, and multi-pane client synchronization are not
  part of this work.

## 2. Target topology

```text
phone / tablet / laptop
        |
        | Tailscale + traditional SSH
        v
headless host: one dedicated SSH gateway
        |
        +-- catalog / state / lifecycle commands
        |
        +-- attach <name>
        |      `-- scripts/ssh <name>
        |             `-- sandbox SSH on 127.0.0.1:<allocated port>
        |                    `-- sandbox-controller / persistent tmux
        |
        `-- optional screenshot or bounded noVNC view lease
```

The existing per-instance client keys, known-host files, loopback ports, and
double-tmux/controller path remain owned by the host. Remote devices never need
the container keys or direct knowledge of the allocated ports.

## 3. Headless host prerequisites

Install and enable:

- Tailscale (`tailscaled` as a system service).
- A dedicated OpenSSH server instance for the companion gateway.
- Rootless Podman and the repository's normal build/runtime dependencies.
- `tmux`, because it provides the persistent cross-reconnect shell.
- A dedicated unprivileged account, such as `sandboxd`, that owns the checkout,
  `instances/`, rootless Podman containers, and host tmux sessions.

Configure `/etc/subuid` and `/etc/subgid` for the account and enable its user
services while logged out:

```sh
sudo loginctl enable-linger sandboxd
```

Keep the checkout and `instances/` on persistent storage. A repository update
must not replace or relocate the instance directory unexpectedly.

### 3.1 Dedicated loopback SSH server

Run a separate sshd rather than modifying an administrator's existing SSH
service. An example gateway configuration is:

```text
Port 22022
ListenAddress 127.0.0.1
PasswordAuthentication no
KbdInteractiveAuthentication no
ChallengeResponseAuthentication no
PubkeyAuthentication yes
PermitRootLogin no
AllowUsers sandboxd
```

Use a separate host key and a systemd unit dedicated to this configuration.
The listener must not bind a LAN address.

### 3.2 Publish the gateway only inside the tailnet

Expose the loopback SSH server through Tailscale's raw TCP forwarder:

```sh
sudo tailscale serve --tcp=8022 tcp://localhost:22022
```

Configure a narrow Tailscale grant for the owner's devices and this port. For
example:

```json
{
  "grants": [
    {
      "src": ["owner@example.com"],
      "dst": ["tag:sandbox-host"],
      "ip": ["tcp:8022"]
    }
  ]
}
```

Relevant Tailscale documentation:

- <https://tailscale.com/docs/reference/tailscale-cli/serve>
- <https://tailscale.com/docs/reference/syntax/grants>
- <https://tailscale.com/docs/features/tailscale-ssh>

Traditional OpenSSH over Tailscale is intentional. It preserves the app
specification's AndroidKeyStore key authentication and explicit SSH host-key
pinning instead of adopting Tailscale SSH's `none` authentication flow.

## 4. Device enrollment and SSH restrictions

Each device generates its own Ed25519 identity. Never copy one private key
between devices. Enrollment records:

- a stable human-readable device ID, such as `pixel-9` or `ipad-mini`;
- the public key;
- an optional display label;
- enrollment and revocation timestamps.

The private key remains non-exportable in the device keystore. The gateway
sshd receives only the public key.

Use a forced command for companion keys so they cannot open an unrestricted
host shell. An authorized-key entry may pass the enrolled device ID to the
dispatcher while OpenSSH provides the requested operation in
`SSH_ORIGINAL_COMMAND`:

```text
command="/srv/codex-sway-sandbox/scripts/phone-gateway --device pixel-9",no-agent-forwarding,no-X11-forwarding ssh-ed25519 AAAA...
```

The dispatcher must parse the original command as data, allowlist the verb,
validate every instance name with the repository's existing validation code,
and invoke commands without `eval` or an intermediate shell.

Keep a separate administrator key for ordinary host maintenance. Revoking a
phone removes only that phone's gateway key.

## 5. Host gateway command contract

Add `scripts/phone-gateway` as the only remote entry point. Noninteractive
operations return versioned JSON on stdout and a nonzero exit status on
failure. Interactive attach returns a PTY byte stream after ownership is
accepted.

Initial command set:

```text
phone-gateway catalog
phone-gateway state <name>
phone-gateway start <name>
phone-gateway pause <name>
phone-gateway resume <name>
phone-gateway attach <name>
phone-gateway attach --takeover <name>
phone-gateway detach <name>
phone-gateway capture <name>
phone-gateway view-lease <name>
phone-gateway view-stop <name>
```

`kill` may be added, but it must be a separate destructive operation with an
explicit confirmation value. It must never be overloaded onto terminal exit or
device takeover.

The gateway runs as the same unprivileged account as the rootless containers.
It does not receive general sudo access. Only the dedicated gateway sshd and
Tailscale listener are system services.

## 6. Stable sandbox catalog

Add a machine-readable catalog command, exposed locally as:

```sh
./sandbox catalog --json
```

It combines known instance records with the existing single-query Podman state
lookup. It must not make the app parse the human output of `sandbox list` or run
one container query per row.

Version 1 response shape:

```json
{
  "version": 1,
  "host": {
    "name": "sandbox-host",
    "capacity": {
      "memoryBytes": 34359738368,
      "cpuCount": 12
    }
  },
  "sandboxes": [
    {
      "name": "project-a",
      "state": "running",
      "variant": "baseline",
      "profile": "desktop-manager",
      "attachedDevice": null
    },
    {
      "name": "android-work",
      "state": "paused",
      "variant": "android",
      "profile": "desktop-manager",
      "attachedDevice": null
    }
  ]
}
```

The catalog should include stopped known instances as well as running and
paused containers. Unknown future fields must be safely ignored by clients.

Useful later fields include repository names, last activity, current agent,
view availability, and resource usage, but they are not required for the first
remote attachment milestone.

## 7. Single-device attachment and takeover

The app normally closes its current PTY channel before attaching another
sandbox. On the host, the existing per-sandbox host tmux session remains the
source of shell persistence.

### 7.1 Normal attach

For `attach <name>`, the gateway:

1. Validates the instance and confirms it is running.
2. Checks whether its host tmux session currently has an attached client.
3. If no client is attached, records the enrolled device ID for display in the
   catalog and executes `scripts/ssh <name>` using the requested PTY.
4. Clears the displayed ownership when the client channel disconnects. Stale
   display state must also be reconciled against actual tmux clients.

The tmux session and remote shell survive network loss. A disconnected device
may reconnect normally after its old tmux client has disappeared.

### 7.2 Busy response

If another device is attached, a normal attach does not silently join the tmux
session. It returns a structured busy response such as:

```json
{
  "version": 1,
  "error": "already_attached",
  "sandbox": "project-a",
  "attachedDevice": {
    "id": "pixel-9",
    "label": "Phone",
    "attachedAt": "2026-07-31T04:30:00Z"
  },
  "canTakeOver": true
}
```

The app shows a blocking choice:

- **Cancel** — leave the existing device connected.
- **Kick device and connect** — explicitly take ownership.

The confirmation must name both the sandbox and the device being displaced.

### 7.3 Kick and take over

For `attach --takeover <name>`, the gateway:

1. Rechecks which tmux client is attached.
2. If possible, displays a short message to that client explaining which
   enrolled device is taking over.
3. Detaches that tmux client with `tmux detach-client`; it does not send input
   to the shell and does not terminate the tmux session.
4. Attaches the requesting device to the same preserved session.
5. Updates `attachedDevice` in the catalog.

The displaced app should interpret the closed channel as
`taken_over_by_other_device` when the gateway can provide that reason, show a
clear disconnected state, and offer a reconnect action. Reconnecting may in
turn present the same kick confirmation; there is no automatic kick loop.

If the previous device vanished between the busy response and confirmation,
takeover simply becomes a normal attach. No general concurrency-locking system
is required for this owner-operated workflow.

## 8. Companion app changes

Replace the prototype's localhost-only setup with a saved host profile:

```text
Host: sandbox-host.<tailnet>.ts.net
Port: 8022
User: sandboxd
Pinned host-key fingerprint: SHA256:...
```

Required transport work:

- Generate and use an AndroidKeyStore-backed Ed25519 identity.
- Add public-key enrollment and per-device revocation instructions.
- Replace `PromiscuousVerifier` with known-host pinning and a loud host-key
  change failure.
- Add SSH keepalives, bounded reconnect backoff, and clean channel teardown.
- Keep one host SSH transport while opening short exec channels for catalog and
  lifecycle operations.
- For terminal attachment, allocate a PTY and execute
  `phone-gateway attach <name>` rather than starting a generic host login shell.
- Send SSH window-change requests when terminal dimensions change.
- Close the current terminal channel before switching sandboxes.

Required UI work:

- Replace the connection form with a sandbox dashboard after authentication.
- Render running, paused, and stopped states from `catalog`.
- Provide start, pause, resume, attach, refresh, and optional view actions.
- Show the active sandbox prominently and return to the dashboard without
  ending the host connection.
- Surface connection, reconnecting, host-key error, sandbox-stopped, and
  takeover states distinctly.
- When attach returns `already_attached`, show the named-device dialog from
  section 7.2 and call `attach --takeover` only after confirmation.

The first app release may poll the catalog on foreground/resume and after every
lifecycle action. Server-pushed catalog updates are unnecessary.

## 9. Headless boot and sandbox restoration

Add documented systemd units for:

- the dedicated loopback gateway sshd;
- the rootless `sandboxd` user environment;
- optional per-instance autostart.

An enabled `sandbox@project-a.service` may run:

```sh
/srv/codex-sway-sandbox/sandbox --no-ssh project-a
```

Do not autostart every known instance implicitly. Mark autostart explicitly so
a large catalog does not exhaust the host after reboot. Stopped instances stay
visible and can be started from the app.

The catalog and gateway must work with no graphical host login. Local
`sandbox attach`, host Wayland integration, and clipboard sharing are optional
local features and must not be prerequisites for remote terminal access.

## 10. Graphical desktop access

Terminal access requires no VNC exposure. If the app also needs to display a
sandbox desktop, keep wayVNC/noVNC inside the current nested SSH path.

The existing `sandbox view` command asks for interactive host sudo, so add a
gateway-only bounded view lease that authenticates through the enrolled device
instead:

1. `view-lease <name>` starts the existing nested SSH forwards with a short
   maximum lifetime.
2. It returns the host-loopback noVNC endpoint and expiration as JSON.
3. The app creates a local forward through its host SSH connection and opens
   the forwarded URL in a WebView.
4. `view-stop`, expiration, sandbox stop, or app disconnect tears the lease
   down.

Do not publish each sandbox's VNC/noVNC port with Tailscale Serve. The only
tailnet TCP listener remains the host gateway.

For an earlier, smaller milestone, `capture <name>` may run `grim` inside the
sandbox and stream one PNG back through an exec channel. This provides a
read-only screenshot without implementing live noVNC forwarding.

## 11. Capacity and operational limits

“Any number” means the catalog has no fixed client-side limit, not that the
machine has unlimited capacity. The current sandbox defaults permit substantial
memory and CPU use per running instance.

Add host capacity to the catalog and present a clear start failure when Podman
cannot satisfy a request. A later server profile may lower default per-instance
limits, but automatic scheduling and oversubscription are outside this change.

Keep all existing container security defaults:

- SSH stays on `127.0.0.1`.
- VNC/noVNC stays unpublished.
- Containers do not receive the host Podman socket or host SSH keys.
- The host retains per-instance container keys and known-host records.
- Lifecycle and view operations go through validated gateway verbs.

## 12. Verification required

### Host gateway

- From an authorized tailnet device, connect to the MagicDNS host and port
  `8022` while the host has no graphical login.
- Confirm the gateway port is unreachable from the public internet and LAN.
- Confirm password and keyboard-interactive authentication are rejected.
- Confirm an unenrolled tailnet device or revoked device cannot attach.
- Confirm an invalid verb and malformed instance name are rejected without
  shell execution.

### Catalog and lifecycle

- Create several known sandboxes in running, paused, and stopped states.
- Assert one `catalog` response describes all of them accurately.
- Start, pause, and resume one instance through separate SSH exec channels.
- Reboot the host and confirm only explicitly enabled instances autostart while
  all known instances remain in the catalog.

### Terminal and takeover

- Attach from device A, run a command, disconnect, and reconnect to the same
  preserved shell.
- While A is attached, attempt from B and assert B receives
  `already_attached` with A's label.
- Cancel on B and confirm A remains interactive.
- Retry on B, choose **Kick device and connect**, and confirm A is detached,
  B sees the preserved shell, and the agent/container remain running.
- Confirm a displaced device cannot automatically kick back without another
  explicit confirmation.
- Switch B to another sandbox and confirm its previous PTY channel closes.
- Rotate the phone and verify PTY dimensions and terminal reflow update.

### Graphical view, if included

- Start a bounded view lease, load noVNC through the SSH forward, and interact
  with the real sandbox desktop.
- Confirm no VNC/noVNC listener is reachable directly from another tailnet
  device.
- Confirm expiration and `view-stop` remove the forwarding process.

## 13. Recommended implementation order

1. Dedicated loopback sshd, Tailscale TCP Serve endpoint, and device enrollment.
2. Forced-command `phone-gateway` with `catalog`, `state`, and validated
   `attach`.
3. `sandbox catalog --json` and headless app dashboard.
4. Production app key storage, host-key pinning, reconnect, PTY exec, and resize.
5. Single-device busy detection plus **Kick device and connect** takeover.
6. Start, pause, resume, and explicit autostart systemd units.
7. Screenshot capture, followed by bounded noVNC view leases if live desktop
   access is required.

At the end of step 5, an authorized phone, tablet, or laptop can discover every
known sandbox on the headless host, attach exactly one device to a sandbox,
deliberately take over an occupied session, and reconnect without exposing any
container service to the tailnet.
