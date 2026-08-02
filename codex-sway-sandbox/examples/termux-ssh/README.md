# Sandbox Cockpit: Termux SSH prototype

This example implements phase 1 of `implementationplan.md`: one SSH connection,
a real xterm-compatible emulator, plain PTY attach, and a terminal-oriented key
bar. SSHJ owns the transport; Termux's `terminal-emulator` parses the remote byte
stream and `terminal-view` supplies the renderer.

The default `127.0.0.1:8022` endpoint is intended for an Android emulator bridged
back to this sandbox's SSH server. It does not expose SSH beyond localhost.

## Run against this sandbox

```sh
android start --window
adb reverse tcp:8022 tcp:2222
./gradlew -p examples/termux-ssh installDebug

# The prototype deliberately does not bundle a private key. Install a disposable
# key already authorized by this sandbox, then fix its app-private permissions.
adb push /path/to/id_ed25519 /data/local/tmp/id_ed25519
adb shell run-as io.ccw100.sandbox.cockpit cp /data/local/tmp/id_ed25519 files/id_ed25519
adb shell run-as io.ccw100.sandbox.cockpit chmod 600 files/id_ed25519

adb shell am force-stop io.ccw100.sandbox.cockpit
adb shell monkey -p io.ccw100.sandbox.cockpit 1
```

Tap **CONNECT** to open the remote PTY. For a production app, replace the
loopback-demo identity import with AndroidKeyStore enrollment and replace the
loopback-only permissive verifier with known-host key pinning, as required by the
implementation plan.

The replayable proof flow dynamically resolves Android widget bounds from the
guest accessibility tree (the emulator window does not bridge those nodes into
the host AT-SPI tree), then uses `ui-vision` to verify the custom-rendered terminal:

```sh
ui run examples/termux-ssh/termux-ssh-flow.json --transcript /tmp/termux-ssh-flow.txt
```
