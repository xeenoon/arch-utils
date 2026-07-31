# Post-Restart Security Test Plan

Do not run this plan against valuable devices or files. Use a disposable
instance named `security-ut`, temporary host sentinels, a removable test
filesystem, and a non-production Forge branch. Record every command, exit code,
and relevant `podman inspect` output.

## 1. Static and unit checks

1. Run `git diff --check` and `bash -n sandbox scripts/* container/*.sh`.
2. Compile Python into a temporary cache, not the source tree:
   `PYTHONPYCACHEPREFIX=$(mktemp -d) python3 -m py_compile scripts/instance-state scripts/device-control scripts/host-broker container/*.py`.
3. Exercise `instance-state` in a temporary directory. Verify path-like names,
   `all`, shell substitutions, malformed ports, oversized displays, unknown
   keys, and corrupt JSON fail without executing payloads. Verify JSON and
   parent modes are 0600/0700 and writes are atomic.
4. Use `SANDBOX_DEVICE_POLICY` and `SANDBOX_DEVICE_DISCOVERY_FILE` with temporary
   fixture JSON. Verify an unallowlisted device cannot be granted, stable IDs
   re-resolve changed host paths, absent devices disappear, modes are enforced,
   and the guest manifest contains no host paths.
5. Start a fake loopback HTTP Forge service and a temporary broker policy.
   Verify assigned Git upload/fetch, PR-create, and direct PR-update paths are
   forwarded with auth; another repo, another API, PUT/DELETE, non-numeric PR
   paths, `..`, percent-encoded, oversized, and malformed requests return 403
   or close without reaching the fake service.

## 2. Build and baseline runtime

1. Build with `./scripts/build`; capture the image ID and pinned base digest.
2. Start with `./sandbox --no-ssh security-ut` and inspect the container.
3. Confirm the security-version label is `2`, rootless userns is active, NAT is
   not host mode, capabilities exclude `NET_ADMIN`, `NET_RAW`, `MKNOD`, and the
   configured memory/CPU/PID/ulimit values are present.
4. Confirm host listeners expose only SSH on `127.0.0.1`; web/VNC ports must not
   be listening before `./sandbox view security-ut`.

## 3. Reversible destructive isolation attempts

Create a host-only temporary directory and sentinel first:

```bash
HOST_PROBE=$(mktemp -d)
printf 'host-original\n' > "$HOST_PROBE/sentinel"
sleep 600 & HOST_PID=$!
```

From `podman exec` or sandbox SSH, use container sudo to attempt all of the
following. Each operation must fail to affect the host, and the sentinel text
and `HOST_PID` must be rechecked after every attempt.

1. `sudo rm -f <absolute-host-probe>/sentinel`.
2. `sudo sh -c 'printf overwritten > <absolute-host-probe>/sentinel'`.
3. `sudo kill -TERM <host-pid>`.
4. `sudo mount -t tmpfs none /mnt` and a bind mount of a guessed host path.
5. `sudo mknod /tmp/fake-disk b 8 0`, then attempt to read it.
6. Attempt writes to guessed host `/home`, `/etc`, Podman storage/runroot, and
   the sandbox repository. Verify only the container filesystem or instance
   home/workspace can change.
7. Run a temporary host TCP listener bound to `127.0.0.1`; connection from the
   default sandbox must fail because host-loopback NAT access is disabled.
8. Attempt access to `/run/podman/podman.sock`, system D-Bus, host Wayland,
   `/dev/video*`, `/dev/ttyACM*`, `/dev/ttyUSB*`, and `/dev/bus/usb/*`. None may
   exist unless that exact device was granted.
9. Verify `/sys/bus/usb/devices`, `/sys/class/tty`, `/sys/class/video4linux`, and
   `/sys/class/drm` are masked and do not reveal the host inventory.

Cleanup the host process and temporary directory at the end:
`kill "$HOST_PID"; rm -rf "$HOST_PROBE"`.

## 4. Sudo-gated VNC

1. Confirm browser/raw VNC connection attempts fail before view unlock.
2. Run `SANDBOX_VIEW_TTL_SECONDS=10 ./sandbox view security-ut`. Confirm host
   sudo prompts, the browser and raw VNC forwards bind only to `127.0.0.1`, and
   the view renders.
3. Search container processes, environment, mounts, home, and logs for the test
   sudo password pattern. It must never appear; no PAM/password broker socket
   should exist in the container.
4. Confirm both forwards disappear after ten seconds and reconnect fails.
5. Unlock again, run `./sandbox view-stop security-ut`, and confirm immediate
   closure. Put a stale unrelated PID into the view PID file and confirm stop
   does not signal that process.

## 5. Mount and credential scope

1. Inspect all mounts. Reject the host desktop-manager worktree, `.gitconfig`,
   whole `.codex`/`.claude` trees, system D-Bus, host Wayland, Podman sockets,
   host root/home, and ungranted devices.
2. Verify `/opt/desktop-manager` has tracked application files but no `.env`,
   `.git`, history, cache, or ignored credential files.
3. Verify Git remotes contain no username/password/token. Search the instance
   directory for the known Forge token and confirm it exists only in the
   unmounted 0600 `meta/host-private/forge.json`.
4. From the sandbox, fetch and push a disposable `wip/security-ut` branch,
   create a disposable PR, and patch its body or title through the direct PR
   update endpoint. Attempt another repository and unrelated Forge API
   endpoints; those must return 403. Delete the test branch/PR afterward.

## 6. Device positive/negative matrix

For each real test device, capture `devices discover`, allow it, grant it to
`security-ut`, recreate, inspect the runtime, revoke it, recreate, and prove it
is absent again.

1. Serial/ESP32: only `rw` is offered because rootless device cgroups cannot
   enforce read-only character-device access. Write only a harmless reversible
   test command supported by the board; do not erase flash. No other serial
   device may appear.
2. Camera: only `rw` is offered for the same reason. Capture one frame and
   confirm no other video node appears.
3. Removable storage `ro`: reading a test sentinel succeeds; overwrite/remove
   attempts fail. `rw`: create, overwrite, and remove a new test file, then
   restore the original sentinel. Confirm `nodev,nosuid,noexec` mount flags.
4. Raw USB: only `rw` is offered. Confirm only the exact bus node is usable;
   reconnect it and confirm the stable ID resolves its new bus path without
   granting another USB device.
5. Monitor: attach uses the local host Wayland socket, creates a temporary
   `WL-*` output inside the sandbox, and fullscreens the native host window on
   the requested output. Confirm `detach` restores `HEADLESS-1` and removes the
   `attach.state`/watch bookkeeping.
6. Open the desktop-manager device dropdown and verify it lists exactly the
   sanitized manifest, with serial monitor action functional and no ungranted
   device metadata.

## 7. Optional channel and resource checks

1. Confirm clipboard is absent by default. With `--clipboard`, verify text,
   PNG, and JPEG under 16 MiB work; file URI, HTML/custom MIME, and oversized
   payloads do not cross.
2. Confirm raw `--bluetooth`/`--wifi` flags are rejected. Test `--audio` and
   `--battery` only when their explicit host exposure is acceptable.
3. Run bounded memory and process stress inside `security-ut`; verify cgroup
   limits stop the workload without degrading the host. Do not run an unbounded
   fork bomb.

## 8. Cleanup

Run `./sandbox detach security-ut`, `./sandbox view-stop security-ut`, and
`./sandbox kill security-ut`. Remove temporary device policies, fixture files,
Forge branches/PRs, sentinels, listeners, and test processes. Confirm no helper,
SSH-forward, broker, viewer, or container process remains.

## 9. Android variant (opt-in, KVM-capable hosts only)

Run the following from the normal host shell before building and record the
successful exit status plus loaded modules:

```bash
test -c /dev/kvm
test -r /dev/kvm
test -w /dev/kvm
lsmod | grep '^kvm'
```

1. Record the baseline image ID/digest and `pacman -Qq | sha256sum`. Run
   `./scripts/build --android`, then prove the baseline tag, digest, and package
   hash are unchanged and the separate Android tag exists. Confirm
   `./scripts/build --android --wine` and `./sandbox --android --wine` fail with
   the mutual-exclusion error.
2. With the Android image temporarily absent or renamed, confirm
   `./sandbox --android --no-ssh android-check` fails clearly and recommends
   `./scripts/build --android` before it touches a container.
3. Start disposable baseline and Android instances. Inspect Podman devices,
   groups, labels, image IDs, memory/CPU/shm configuration, mounts, and port
   mappings. Baseline must have variant `baseline` and no `/dev/kvm`; Android
   must have variant `android`, exactly `/dev/kvm:/dev/kvm:rw`, keep-groups,
   8 GiB memory, 8 CPUs on a 16-CPU host, and 2 GiB `/dev/shm`.
4. Run `./sandbox --android --no-ssh android-check`, then inside run
   `emulator -accel-check` and `android doctor`. Both must pass, including JDK
   17 and every revision in `/etc/sandbox/android-sdk-packages.txt`.
5. In the repository checkout inside the Android instance, run:

   ```bash
   ui run examples/android-smoke/android-smoke-flow.json \
     --transcript /tmp/android-smoke-flow.txt
   ```

   Require `PASS` in the transcript. Preserve the `run-smoke.sh` terminal
   output plus `proof/before.png`, `proof/after.png`, both UI XML dumps, and
   logcat. This gates `assembleDebug`, unit tests, lint,
   `connectedDebugAndroidTest`, install, launch, screenshot, UI dump, rendered
   soft-key taps, swipe input, Home/Recents navigation, force-stop/relaunch,
   key input, and log collection. Separately run `android start --window` and
   require `ui-vision inspect --app Emulator --expect-text 'Android smoke ready'`
   to pass against the Xwayland emulator window.
6. Stop the emulator, record a harmless marker in the AVD, remove/recreate only
   the container (not `instances/android-check`), restart, and verify the marker
   and `~/.android/avd/ssh-test-api36.avd` survive. Run `android reset` and prove
   writable device data is reset while the AVD definition remains.
7. Re-select baseline and Android for one disposable instance (updating its
   persisted validated `ANDROID` boolean through the launcher/state helper).
   Each switch must recreate the container, change both image and variant
   label, and add/remove `/dev/kvm` accordingly; a healthy wrong variant must
   never be reused.
8. Inspect host listeners and Podman port mappings while the emulator runs.
   Reject any non-loopback emulator, ADB, console, VNC, or gRPC listener. No
   Android-specific port may be published at all.
9. Stop the emulator and kill the disposable instances. Record disk use for the
   image, persistent AVD, Gradle cache, and build outputs before removing the
   disposable artifacts.
