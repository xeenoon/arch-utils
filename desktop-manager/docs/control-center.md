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

### UI/UX

Press **Super + I**, then choose **UI/UX**. These switches change visibility only.

- **Overview** controls the close button on the hovered or selected window, the menu button for workspace and desktop actions, and navigation hints. Hints also explain right-click removal in the desktop picker.
- **Top bar** controls App gallery, Quick apps, the Settings gear, Phone and Tablet individually. A device button still needs the usual software and device configuration. Hiding a button keeps its shortcuts and settings intact.
- **Minimal** previews turning off all eight switches. **Defaults** turns them back on. **Undo edits** brings back the saved switches. Choose **Apply settings** to save. The bar updates immediately and the overview and picker read the choices when opened. Bar pinning, spacing, input, display layout, favourites, device links and session restore are unchanged.

If you hide the gear, **Super + I** still opens Settings. **Super + Shift + G** still opens the gallery. In the overview, **Delete**, **F10** and right-click still work with the buttons hidden.

### Windows, workspaces and desktops

Click the title in the middle of the top bar, right-click **+** or press **Super + Tab**. A tile is one **window**. A card is a **workspace** of windows. A row is a **desktop** of workspaces. Use **← / →** for cards, **↑ / ↓** for rows and **Shift + ← / →** for windows. Click a window or press **Enter** to focus it.

- Hover over a window and click **×**, or select it and press **Delete**. Check the window title before confirming. Outside the overview, **Super + Shift + Q** still sends the usual direct close request to the focused window.
- Open **⋮** or press **F10** to remove the selected workspace or its entire desktop. You can also right-click a card. In the **Ctrl + Super** picker, right-click a desktop number or a workspace chip to go straight to review. Release the keys while reviewing.
- The review shows how many windows are affected and where they will go. **Move and remove** keeps them open. **Close … instead** leads to a separate confirmation. Apps may ask to save. If a window remains open, check the app before trying again. Windows that already closed stay closed.
- **Cancel** has initial focus. Move with **Tab**, **Shift + Tab** or the arrow keys, then press **Enter** or **Space**. **Escape** cancels the review. Press it again to leave the overview.

Each screen keeps its own windows. The destination is normally another workspace on the same desktop or a workspace on Desktop 1. Check the proposed destinations before accepting. Sway can renumber workspaces after gaps close. If no safe destination is available, open another workspace on that screen first. Custom named workspaces are left alone.

Removing an empty workspace switches away so Sway can release it. A reserved desktop with no live workspace just loses its reservation. To remove the whole row, choose **Remove desktop**. **Desktop 1** always remains available.

### Apps and displays

**App gallery** lists installed desktop applications. Type part of a name and press Enter to open the first match. Click a star to add or remove a favourite. The gallery and launcher use the same installed desktop entries, including Flatpak exports and browser shortcuts. For example, a Flatpak client called Notion also matches “Notion Desktop”. A separate Notion Calendar shortcut keeps its own desktop ID. The gallery does not install software.

**Quick apps** starts with Chromium, Dolphin and Foot when installed. Use the arrows to change the order. The first six positions have direct keyboard shortcuts. An uninstalled app stays in its position until you remove it, so its shortcut cannot silently start a different app. An empty or unavailable shortcut opens the list.

**Displays** shows the current arrangement and a row of scale choices for each active screen. Choose a percentage to preview it. Higher values make text and apps larger. Choose **Keep changes** within 15 seconds to save, or **Revert** to undo. Closing Settings or leaving the page also cancels the preview. Scaling keeps adjacent screens touching. If several screens would need to move, use **Arrange displays** instead.

Choose **Arrange displays** to edit the layout in the same window. Drag a numbered screen to snap it to a nearby edge, or select a connector and enter exact X and Y coordinates in logical pixels. The editor offers the resolutions and refresh rates reported by each screen, orientation including flips, and scale from 50% to 400%. The last active screen must stay enabled.

**Preview changes** tries the whole layout for 15 seconds. Choose **Keep changes** to save, or **Revert** to undo. Closing the window or leaving the page during preview also cancels it. **Reset** reloads the current layout before preview. Switching a screen off can move its windows to another workspace. Restoring the monitor configuration does not restore individual window positions.

## Files and recovery

| File under your home folder | Purpose |
| --- | --- |
| `.config/desktop-manager/settings.json` | Preferences saved by Apply settings |
| `.config/desktop-manager/interface.json` | UI/UX switches, stored separately from general settings |
| `.config/desktop-manager/desktops.json` | Reserved desktop numbers |
| `.config/desktop-manager/quick-apps.json` | Ordered desktop entry IDs |
| `.config/sway/outputs` | Confirmed display settings. Managed overrides follow existing directives and preserve hand-written blocks. |
| `.config/sway/workspaces` | Optional workspace assignments, left untouched by the display editor |
| `.config/sway/local.conf` | Your additional shortcuts and startup commands |

These files are personal and survive a rebuild. On login or reload, Sway reads the display files and local shortcuts. The short-lived `control-center restore` command refreshes Waybar buttons and reapplies saved bar, gap and touchpad values. Those choices take precedence over matching directives in local.conf. No settings daemon stays running.

To recover from a malformed preferences file, close the window and move the affected JSON file aside. Reopen Settings, select Defaults and apply. For a bad monitor layout, move the outputs file aside and reload Sway with Super + Shift + C. The installer stores previous managed files under `~/.local/state/desktop-manager/backups/`.

## Development

Run `./control-center settings`, `ui`, `gallery`, `quick` or `displays` from the desktop-manager directory. The first request opens one GTK window. Subsequent requests switch pages in the same process. Use `./control-center --slot 1` to launch the first favourite directly. A normal desktop build installs the Desktop Settings application entry and renders both sets of bindings. Review the build options in the [README](../README.md) before deploying.

## Phone and tablet access

Install the optional Arch packages `kdeconnect`, `sshfs` and `dolphin`. Pair each Android device with the computer in KDE Connect on the same Wi-Fi. Enable **Filesystem access** for this computer in the Android app. Some versions let you grant just DCIM or Pictures. Others require broad file access.

Waybar shows **Phone** when KDE Connect is installed. For two devices, put each ID from `kdeconnect-cli -a` on its own in `~/.config/desktop-manager/phone-id` or `~/.config/desktop-manager/tablet-id`. Reload Waybar after adding the tablet file to reveal **Tablet**. A pinned device must be paired and reachable. If one disconnects, its button never switches to the other.

- **Click** to open that device’s camera folder in Dolphin. Drag a photo or video into an app that accepts files. Keep the device connected until the transfer finishes. If there is no camera folder, browse from the mounted storage.
- **Middle-click** to send the computer clipboard to that device. KDE Connect can also send copied text automatically to each paired device with clipboard sharing enabled. Turn off automatic sharing in the device’s clipboard plugin settings if you prefer manual transfers.
- **Right-click** to open KDE Connect for pairing and plugin settings.

For recent images and separate Android clipboard histories, use [Win+V device links](../clipboard/README.md#links-other-devices-clipboards-and-galleries). Click a thumbnail to paste or drag it to drop the original photo. These tabs use ADB independently of KDE Connect. Without ADB, use Android’s **Send Clipboard** action to send copied text to the computer.
