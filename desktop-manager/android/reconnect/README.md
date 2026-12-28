# Desktop Reconnect

An optional Android 14+ companion for [Win+V device links](../../clipboard/README.md#links-other-devices-clipboards-and-galleries). KDE Connect file browsing and its Send Clipboard tile work independently.

After the first unlock following a reboot, a visible service listens for Wi-Fi connections. It waits three seconds for Android to settle, then checks Developer options and wireless debugging. If debugging is off, it asks Android to enable the standard wireless debugging switch once. If the device is locked, the request waits for unlock. Android handles network trust, pairing, key expiry and the encrypted transport.

- Only select **Always allow on this network** for a network you trust. Android may ask again on a new access point, even when the Wi-Fi name is familiar. Networks with client isolation can prevent devices from finding each other.
- Tap the notification or open **Desktop Reconnect** to pause or resume. Pausing leaves your current debugging session alone. To disconnect, pause and turn off **Wireless debugging** in Developer options.
- The service uses Android callbacks, with no polling, wake locks, internet permission, location access, boot-time login or pairing overrides. It does not read clips, photos, Wi-Fi names or passwords. It cannot run after a force-stop until you open the app again.
- **WRITE_SECURE_SETTINGS** is a broad permission. Review the source before granting it. The only write is setting `adb_wifi_enabled` to 1. The app never turns on Developer options, opens the old TCP debugging port or confirms prompts on your behalf.

## Build and install

Use JDK 17, Android SDK Platform 36 and Build Tools 36.0.0. From this directory run the following commands, setting `ANDROID_HOME` if needed. Use a personal signing key outside the checkout. Preserve it for future upgrades.

```sh
./tests/check.sh
./build.sh
"$ANDROID_HOME/build-tools/36.0.0/apksigner" sign --ks "$KEYSTORE" \
  --out build/reconnect.apk build/reconnect-unsigned.apk
"$ANDROID_HOME/build-tools/36.0.0/apksigner" verify build/reconnect.apk
```

Connect an authorized USB device. Set `SERIAL` to its USB serial from `adb devices -l`. Enable and authorize Android wireless debugging on a trusted network first. Repeat for each device.

```sh
app=io.github.archutils.reconnect
adb -s "$SERIAL" install --no-incremental -r build/reconnect.apk
adb -s "$SERIAL" shell pm grant "$app" android.permission.WRITE_SECURE_SETTINGS
adb -s "$SERIAL" shell pm grant "$app" android.permission.POST_NOTIFICATIONS
adb -s "$SERIAL" shell am start -n "$app/.MainActivity"
```

Open the app once after installing or updating it. Confirm **Automatic reconnect is on**. Run `adb mdns services` on the desktop after reconnecting and check the appropriate device in Win+V. An active USB connection takes precedence. Leave **Wireless debugging** enabled and the app running for cable-free use. Android 17 also includes [automatic handling of allowed wireless networks](https://developer.android.com/blog/posts/introducing-fast-and-reliable-wireless-debugging-with-android-debug-bridge-adb-wi-fi-2-0).

Uninstall **Desktop Reconnect** to remove the service and its permissions. Turn off Wireless debugging or forget the workstation in Android Settings separately if desired.
