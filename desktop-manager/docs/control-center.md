# Desktop controls

Hold the Windows (Super) key to reveal Waybar. At the left end, click **Apps**, the **star** or the **gear**. Right-click the gear to go straight to Displays. Press Escape to close the window.

| Shortcut | What it opens |
| --- | --- |
| Super + I | Settings |
| Super + Shift + G | App gallery |
| Super + Q | Quick apps |
| Super + F1 through F6 | Launch the corresponding favourite |
| Super + P | Displays |

## Make the desktop yours

**Settings** controls which bars stay visible, the space between windows and around the screen, tap to click, natural scrolling and scroll speed. Choose **Apply settings** to change the live session and save. **Undo edits** reloads the saved choices. **Defaults** previews the original values until you apply them.

**App gallery** lists installed desktop applications. Type part of a name and press Enter to open the first match. Click a star to add or remove a favourite. This gallery does not install software.

**Quick apps** starts with Chromium, Dolphin and Foot when installed. Use the arrows to change the order. The first six positions have direct keyboard shortcuts. An uninstalled app stays in its position until you remove it, so its shortcut cannot silently start a different app. An empty or unavailable shortcut opens the list.

**Displays** shows the current arrangement at logical desktop size. Choose **Arrange displays** to open nwg-displays. Drag the rectangles to match your desk, select a screen to change resolution, refresh rate, rotation or scale, then apply. Confirm the layout while the countdown runs or let the editor restore its previous file. Leave at least one output enabled. Reopen Displays to see the result. If the editor is missing, install the Arch package `nwg-displays`.

## Files and recovery

| File under your home folder | Purpose |
| --- | --- |
| `.config/desktop-manager/settings.json` | Preferences saved by Apply settings |
| `.config/desktop-manager/quick-apps.json` | Ordered desktop entry IDs |
| `.config/sway/outputs` | nwg-displays layout. On first edit the current layout seeds an empty file for rollback. |
| `.config/sway/workspaces` | Optional workspace assignments from nwg-displays |
| `.config/sway/local.conf` | Your additional shortcuts and startup commands |

These files are personal and survive a rebuild. On login or reload, Sway reads the display files and local shortcuts. The short-lived `control-center restore` command reapplies saved bar, gap and touchpad values. Those choices take precedence over matching directives in local.conf. No settings daemon stays running.

To recover from a malformed preferences file, close the window and move the affected JSON file aside. Reopen Settings, select Defaults and apply. For a bad monitor layout, move the outputs file aside and reload Sway with Super + Shift + C. The installer stores previous managed files under `~/.local/state/desktop-manager/backups/`.

## Development

Run `./control-center settings`, `gallery`, `quick` or `displays` from the desktop-manager directory. The first request opens one GTK window. Subsequent requests switch pages in the same process. Use `./control-center --slot 1` to launch the first favourite directly. A normal desktop build installs the Desktop Settings application entry and renders both sets of bindings. Review the build options in the [README](../README.md) before deploying.

## Phone access

Waybar shows **Phone** when KDE Connect is installed. Pair the phone with the desktop in KDE Connect and keep both devices on the same network. Phone actions run on demand, outside the shared popup process.

- **Click** to open the phone camera folder in Dolphin. Drag a photo or video from Dolphin into an app that accepts files. Keep the phone connected until the copy or upload finishes. If no camera folder is detected, browse from the mounted phone storage.
- **Middle-click** to send the current computer clipboard to the selected phone. The KDE Connect clipboard plugin can also send automatically. Android may require tapping **Send Clipboard** on the phone for the reverse direction.
- **Right-click** to open KDE Connect for pairing and plugin settings.

For browsing, install the optional Arch packages `kdeconnect`, `sshfs` and `dolphin`. Enable **Filesystem access** for the computer in the Android app. Some versions let you grant just the DCIM and Pictures folders, while others require broader file access. If you prefer to keep storage private, use Android's Share menu to send individual items with KDE Connect instead.

With multiple devices, put the desired device ID from `kdeconnect-cli -a` in `~/.config/desktop-manager/phone-id`. A configured phone must be paired and reachable. The shortcut never switches to a different phone if the chosen one disconnects.
