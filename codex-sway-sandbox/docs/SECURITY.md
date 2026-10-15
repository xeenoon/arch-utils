# Security Model

## Threat model

The sandboxed agent is untrusted and has passwordless sudo inside its
container. Container root is therefore not treated as a security boundary.
The boundary is rootless Podman user/network/PID/mount namespaces plus the
small set of host-side brokers and explicit bind/device grants.

The host user account, host sudo credential, host files outside the instance,
other host devices, the host compositor, system D-Bus, Podman control socket,
and repositories not assigned to the instance are outside the sandbox trust
boundary.

## Enforced defaults

- Rootless NAT is used with host-loopback access disabled. Only SSH is
  published, on host `127.0.0.1`.
- VNC and noVNC remain inside the container network. `./sandbox view` performs
  `sudo -k; sudo -v` on the host, then creates one-hour SSH local forwards.
  The host password never enters the container.
- `./sandbox attach` is local compositor integration: the host Wayland socket
  is mounted into the container and the sandbox's nested Sway creates a
  temporary Wayland output, which appears as a native host window. This path is
  not treated as a security boundary.
- The host system D-Bus and Podman socket are never mounted. Raw Bluetooth and
  NetworkManager passthrough has been removed.
- Only the instance home/workspace, exact authentication seed files, SSH
  material, sanitized device manifest, and optional exact channels are
  mounted. The desktop-manager source is exported from tracked files and baked
  into the image, excluding ignored `.env` files and repository metadata.
- Instance configuration is validated JSON written atomically with mode 0600;
  legacy shell state is parsed as data and never sourced.
- Old containers lack the current security-version label and are recreated.
  HTTP(S) credentials embedded in persistent Git remote URLs are removed at
  each start.
- `NET_ADMIN`, `NET_RAW`, and `MKNOD` are dropped. Memory, CPU, process-count,
  file-descriptor, and shared-memory limits bound common denial-of-service
  paths.
- Clipboard bridging is opt-in and accepts only bounded plain text, PNG, and
  JPEG payloads. File URI lists and arbitrary MIME data are rejected.

## Android/KVM opt-in

`--android` selects a separate image and passes exactly `/dev/kvm` read-write
with Podman's `--group-add keep-groups`. KVM is not part of the generic device
allowlist and is never present in baseline or Wine containers. Container reuse
also compares the `io.ccw100.sway-sandbox.variant` label, so changing the
requested variant recreates an otherwise healthy container rather than reusing
one with the wrong device/image boundary.

KVM exposes a substantial host-kernel virtualization interface to untrusted
container code. Hardware acceleration makes the Android emulator practical,
but a KVM or kernel vulnerability could cross the container boundary; this is
why exposure is explicit and mutually exclusive with Wine. The emulator, ADB,
console, gRPC, VNC, and noVNC ports are not published by the Android feature.
The launcher's only steady publication remains SSH on host `127.0.0.1`; VNC
still uses the existing authenticated loopback forwarding workflow.

## Device grants

Device access requires both a host allowlist entry and an instance grant.
Stable identities are re-resolved at every start; a saved host device path is
not trusted. Serial and camera grants expose exact character devices under
dedicated names, storage exposes one already-mounted filesystem with
`nodev,nosuid,noexec`, and raw USB exposes one bus node. Local Wayland monitor
attach is outside the device-grant security model. Raw USB/tty/video/DRM sysfs
inventories are masked, and the desktop-manager dropdown reads only a
sanitized manifest.

Rootless device cgroups cannot enforce read-only character-device I/O, so
serial, camera, and raw USB grants offer only `rw`; storage retains enforced
`ro` and `rw` modes. `rw` grants are intentionally destructive within that
device. Grant them only when programming an ESP32, changing camera controls,
or modifying a specific removable filesystem is required.

## Forge access

Repo sandboxes do not receive the host Forge token. The token is stored in a
0600 `meta/host-private/forge.json` file that is not mounted. A host Unix-socket
broker injects authentication only for smart-HTTP upload/fetch endpoints, the
pull-request-create endpoint, and direct pull-request update (`PATCH
/api/v1/repos/<owner>/<repo>/pulls/<number>`) for the repositories assigned to
that instance. Other methods, paths, encoded paths, repositories, and API
endpoints receive HTTP 403.

## Residual risk

- Rootless containers share the host kernel; a kernel or Podman vulnerability
  can cross this boundary.
- Codex/Claude login material is deliberately seeded into the persistent
  sandbox home. A compromised agent can use or exfiltrate those cloud
  credentials. Dedicated low-privilege agent accounts remain preferable.
- Explicit `--audio`, `--battery`, raw USB, camera, serial, and writable
  storage grants expose the corresponding host service, kernel driver, or
  physical device.
- `--android` exposes `/dev/kvm` read-write and therefore the host KVM kernel
  attack surface to the container.
- The Forge token may retain broader server privileges, but the broker limits
  what the sandbox can ask it to do. A dedicated Forge bot token with only
  repository write/PR permissions would reduce host-side secret impact.
- The Arch base image and noVNC sources are pinned, but Arch package upgrades
  are rolling and are not a byte-for-byte reproducible dependency lock.

Instances created by the prototype retain their old home/workspace by design.
Automatic recreation removes old runtime mounts and strips Git URL credentials,
but it cannot distinguish user data from secrets an earlier agent may have
copied manually. Kill/recreate old instances or audit their persistent contents
before treating them as hardened.
