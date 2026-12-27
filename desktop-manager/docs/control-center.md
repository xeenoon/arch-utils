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

## Phone and tablet access

Install the optional Arch packages `kdeconnect`, `sshfs` and `dolphin`. Pair each Android device with the computer in KDE Connect on the same Wi-Fi. Enable **Filesystem access** for this computer in the Android app. Some versions let you grant just DCIM or Pictures. Others require broad file access.

Waybar shows **Phone** when KDE Connect is installed. For two devices, put each ID from `kdeconnect-cli -a` on its own in `~/.config/desktop-manager/phone-id` or `~/.config/desktop-manager/tablet-id`. Reload Waybar after adding the tablet file to reveal **Tablet**. A pinned device must be paired and reachable. If one disconnects, its button never switches to the other.

- **Click** to open that device’s camera folder in Dolphin. Drag a photo or video into an app that accepts files. Keep the device connected until the transfer finishes. If there is no camera folder, browse from the mounted storage.
- **Middle-click** to send the computer clipboard to that device. KDE Connect can also send copied text automatically to each paired device with clipboard sharing enabled. Turn off automatic sharing in the device’s clipboard plugin settings if you prefer manual transfers.
- **Right-click** to open KDE Connect for pairing and plugin settings.

For recent images and separate Android clipboard histories, use [Win+V device links](../clipboard/README.md#links-other-devices-clipboards-and-galleries). Click a thumbnail to paste or drag it to drop the original photo. These tabs use ADB independently of KDE Connect. Without ADB, use Android’s **Send Clipboard** action to send copied text to the computer.
