# Android smoke fixture

This Kotlin/Gradle project proves API 36 debug APK, JVM unit-test, lint, and
instrumented-test builds without Android Studio. Inside an `--android` sandbox:

```bash
cd examples/android-smoke
./run-smoke.sh
```

The script also installs and launches the APK, captures screenshots and UI XML,
taps the rendered LatinIME keyboard, exercises a swipe surface, opens the
notification shade, visits Home and Recents, force-stops and relaunches the app,
and saves logcat under `proof/` (ignored build/test output). The replayable
desktop automation handoff is:

```bash
ui run examples/android-smoke/android-smoke-flow.json \
  --transcript /tmp/android-smoke-flow.txt
```

Only Gradle's generated debug key is used. Do not add release keys or signing
properties to this fixture, the image, or persistent sandbox home.

Run `android start --window` when visual inspection or `ui-vision` interaction
with the emulator itself is needed. The helper exports the sandbox Xwayland
display for the emulator; headless mode remains the default for automation.
