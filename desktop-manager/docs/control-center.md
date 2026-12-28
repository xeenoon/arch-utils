# Desktop controls

Press **Super + I** to open Settings and Escape to close it. To add shortcuts to Waybar, choose **UI/UX**, enable the buttons you want and click **Apply settings**. Hold the Windows (Super) key to reveal a hidden bar. The optional **Apps**, **star** and **gear** buttons open App gallery, Quick apps and Settings. Right-click the gear for Displays.

| Default shortcut | What it opens |
| --- | --- |
| Super + I | Settings |
| Super + Shift + G | App gallery |
| Super + Q | Quick apps |
| Super + F1 through F6 | Launch the corresponding favourite |
| Super + P | Displays |

## Make the desktop yours

**Settings** controls which bars stay visible, the space between windows and around the screen, tap to click, natural scrolling and scroll speed. Choose **Apply settings** to change the live session and save. **Undo edits** reloads the saved choices. **Defaults** previews the original values until you apply them.

### UI/UX

Press **Super + I**, then choose **UI/UX**. All eight visibility switches start off. Saved choices take precedence after an update.

- **Overview** controls the close button on the hovered or selected window, the menu button for workspace and desktop actions, and navigation hints. Hints also explain right-click removal in the desktop picker.
- **Top bar** controls App gallery, Quick apps, the Settings gear, Phone and Tablet individually. A device button still needs the usual software and device configuration. Hiding a button keeps its shortcuts and settings intact.
- **Defaults** turns all eight switches off. **Show all** turns them on. **Undo edits** brings back the saved switches. Choose **Apply settings** to save. The bar updates immediately and the overview and picker read the choices when opened. Bar pinning, spacing, input, display layout, favourites, device links and session restore are unchanged.

If you hide the gear, **Super + I** still opens Settings. **Super + Shift + G** still opens the gallery. In the overview, **Delete**, **F10** and right-click still work with the buttons hidden.

### Shortcuts

Press **Super + I** or click the optional gear, then choose **Shortcuts**. Search for an action or its current key combination. Press Enter to edit the first match. For example, to change **Close window** from **Super + Shift + Q** to the back button on your mouse, turn off **Super** and **Shift**, select **Mouse back**, choose **Use shortcut**, then **Apply shortcuts**.

- Select modifiers on screen. For a keyboard shortcut, choose a key from the list or focus the list and type just the key. Pressing a full shortcut while editing can still trigger it in Sway.
- **Mouse back** and **Mouse forward** can work alone or with modifiers. **Middle click** needs Super, Ctrl or Alt. Mouse actions target the window under the pointer. Assigning a side button alone replaces its usual action across apps.
- **Use shortcut** stages the change. Escape cancels the current edit. **Custom only** shows remaps. **Reset to default** resets one action, **Defaults** resets editable shortcuts, and **Undo edits** restores saved choices. Apply before closing the window.
- The editor checks for duplicate shortcuts and ordinary personal `bindsym` entries, including directly included files. If a shortcut is taken, change the other action first. Personal bindings take priority on login and reload. Keep device-specific rules, keycodes, custom commands and complex Sway includes in `local.conf`. Runtime-only rules and app-specific shortcuts may also use a combination.

Applying shortcuts changes only the affected bindings. After an update, the editor can apply changes before the next Sway reload if the installed and running shortcut definitions match. If a custom configuration prevents verification, reload the current configuration first.

The editor covers the desktop's standard window, app, workspace, media and system actions. The **Ctrl + Super** desktop picker, resize-mode controls, drag gestures and bar reveal keep their existing behaviour. The examples in this guide use the default shortcuts.

### Windows, workspaces and desktops

Click the title in the middle of the top bar, right-click **+** or press **Super + Tab**. A tile is one **window**. A card is a **workspace** of windows. A row is a **desktop** of workspaces. Use **← / →** for cards, **↑ / ↓** for rows and **Shift + ← / →** for windows. Click a window or press **Enter** to focus it.

- Select a window and press **Delete**, or hover and click **×** if enabled. Check the window title before confirming. Outside the overview, **Super + Shift + Q** still sends the usual direct close request to the focused window.
- Press **F10** or open **⋮** if enabled to remove the selected workspace or its entire desktop. You can also right-click a card. In the **Ctrl + Super** picker, right-click a desktop number or a workspace chip to go straight to review. Release the keys while reviewing.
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
| `.config/desktop-manager/shortcuts.conf` | Generated remaps, read by Sway before system and personal overrides |
| `.config/sway/outputs` | Confirmed display settings. Managed overrides follow existing directives and preserve hand-written blocks. |
| `.config/sway/workspaces` | Optional workspace assignments, left untouched by the display editor |
| `.config/sway/local.conf` | Your additional shortcuts and startup commands |

These files are personal and survive a rebuild. On login or reload, Sway reads the display files and local shortcuts. The short-lived `control-center restore` command refreshes Waybar buttons and reapplies saved bar, gap and touchpad values. Those choices take precedence over matching directives in local.conf. No settings daemon stays running.

To recover from a malformed preferences file, close the window and move the affected JSON file aside. Reopen Settings, select Defaults and apply. For a bad monitor layout, move the outputs file aside and reload Sway with Super + Shift + C. To recover the default shortcuts, move `~/.config/desktop-manager/shortcuts.conf` aside and run `swaymsg reload`. The installer stores previous managed files under `~/.local/state/desktop-manager/backups/`.

## Development

Run `./control-center settings`, `ui`, `shortcuts`, `gallery`, `quick` or `displays` from the desktop-manager directory. The first request opens one GTK window. Subsequent requests switch pages in the same process. Use `./control-center --slot 1` to launch the first favourite directly. A normal desktop build installs the Desktop Settings application entry and renders both sets of bindings. Review the build options in the [README](../README.md) before deploying.

## Phone and tablet access

Install the optional Arch packages `kdeconnect`, `sshfs` and `dolphin`. Pair each Android device with the computer in KDE Connect on the same Wi-Fi. Enable **Filesystem access** for this computer in the Android app. Some versions let you grant just DCIM or Pictures. Others require broad file access.

Enable **Phone** or **Tablet** in **Settings → UI/UX** and apply the change. Both buttons require KDE Connect. For two devices, put each ID from `kdeconnect-cli -a` on its own in `~/.config/desktop-manager/phone-id` or `~/.config/desktop-manager/tablet-id`. Reload Waybar after adding the tablet file to reveal **Tablet**. A pinned device must be paired and reachable. If one disconnects, its button never switches to the other.

- **Click** for recent photos and messages. Drag a thumbnail into another app to attach the original without replacing the clipboard. Click to paste into the previously focused app. If the drag says **Hold to load…**, wait for **Ready** before releasing. Press Escape or click outside to close.
- **Browse files** opens the camera folder in Dolphin for videos and other files. If there is no camera folder, Dolphin opens the mounted storage. Keep the device connected until transfers finish. The direct commands are `./control-center phone-files` and `./control-center tablet-files`.
- **Middle-click** to send the computer clipboard to that device. KDE Connect can also send copied text automatically to each paired device with clipboard sharing enabled. Turn off automatic sharing in the device’s clipboard plugin settings if you prefer manual transfers.
- **Right-click** to open KDE Connect for pairing and plugin settings.

The panel uses the existing [Win+V device links](../clipboard/README.md#links-other-devices-clipboards-and-galleries). Name each ADB gallery **Phone** or **Tablet** to match its button. A separate link name never falls back to another device. After installing this update or changing links, restart the clipboard daemon or sign in again. Saved thumbnails are available offline. Pasting and dragging originals require a connection. **Browse files** works through KDE Connect independently of ADB.

[Recent SMS previews and verification codes](phone-messages.md) use the selected device’s KDE Connect SMS permission. Opening the panel starts the preview and closing it clears the message list. Choose **Copy code** on an eligible incoming message to copy just its code.

## Dolphin file manager

For a dark file browser, run `./scripts/dolphin_appearance.py --preview` and then `./scripts/dolphin_appearance.py --apply`. This opt-in setup uses Dolphin 26 and KDE 6's `kreadconfig6` and `kwriteconfig6`. Open a new Dolphin window from Quick apps or run `dolphin --new-window`. Existing windows stay open with their current colours.

**Desktop Ink** uses a charcoal sidebar and subtle alternating rows. The default Details view shows names, sizes and modification dates. Use **Ctrl + 1** for icons, **Ctrl + 3** for details and **Ctrl + L** to type a path. The setup leaves explicit preferences, customised folder views, saved places, file associations and thumbnail limits alone. It runs once and adds no background process.

Run `./scripts/dolphin_appearance.py --undo` to remove the unchanged defaults. The installer backs up `~/.config/dolphinrc` under `~/.local/state/desktop-manager/backups/dolphin-appearance/` and keeps a dated copy after undo. It only creates missing files under `~/.local/share/color-schemes/` and `~/.local/share/dolphin/view_properties/global/`. These paths honour XDG overrides. Normal desktop builds leave the setup alone.
