# Clipboard popup

A small Wayland-first clipboard history popup. Its main entry points are:

- [clipboard_popup.py](clipboard_popup.py) — CLI entry point, daemon plumbing, history store. Deliberately GTK-free so the `toggle` keybinding starts in ~15 ms instead of paying the ~120 ms GTK import.
- [clipboard_gui.py](clipboard_gui.py) — all GTK code; imported only by the long-running daemon.

What it does:

- keeps clipboard history for the current login session
- watches both text and `image/png` clipboard content
- shows a popup with scrollable boxes, previews, timestamps, and a per-entry delete button
- caps the list at 50 entries per page; a Prev/Page/Next bar sits at the bottom of the scroll list and the popup always reopens on page 1
- supports search from a box anchored at the bottom (search results are paged the same way)
- restores the chosen item to the clipboard on click
- pastes immediately on click if `wtype` or `ydotool` is installed
- targets a 50 ms open time from the keybind. The toggle client is a pure socket send, the daemon pre-builds the widget tree, and the overlay surface stays mapped (inert: no input region, no keyboard grab) so a show never pays a compositor map/configure round trip

## Capture and privacy

The native [clipboard watcher](offer_watch.c) uses Wayland’s `ext-data-control-v1` protocol on Sway. It ignores primary selections and offers marked sensitive before requesting any data. Each transfer uses a private pipe bound to that exact selection, so copying a [phone code](../docs/phone-messages.md) cannot replace the contents of a pending history entry. Win+V cannot identify passwords copied as ordinary text.

When an app offers multiple formats, the watcher requests PNG first, then plain text. It never treats an arbitrary binary format as text. History accepts UTF-8 text up to 4 MiB and PNG images up to 64 MiB. It skips empty, oversized or stalled transfers after at most five seconds of reading. The watcher exits with the clipboard daemon or compositor.

The Sway binding uses [toggle](toggle), a short Unix socket client. With OpenBSD netcat installed it sends the command directly. It falls back to the Python CLI if netcat or the daemon is missing.

## Why this shape

On Linux Wayland, the Windows behavior you described is not available through one generic API. The difficult parts are compositor-controlled:

- global `Super+V` hotkeys
- reading the current pointer position across apps
- synthetic paste into arbitrary apps

The simplest workable approach is:

1. run a daemon that watches the clipboard
2. bind `Super+V` in the compositor to the `clipboard/toggle` client
3. on click, restore the clipboard and optionally inject `Ctrl+V` if an injector exists

## Run

Run these commands from `desktop-manager/clipboard` in the arch-utils checkout.

The desktop build installs the watcher in `$XDG_DATA_HOME/desktop-manager/clipboard/` (normally `~/.local/share/desktop-manager/clipboard/`). It can build from a read-only checkout.

Reloading Sway can replace an older clipboard daemon on the same display when its script resolves to the same path. Existing history is retained. Migration between different checkouts is unverified. A daemon whose script resolves to a different path is left running.

For a standalone build, install `gcc`, `make`, `pkgconf`, `wayland` and `wayland-protocols` first. Then build the watcher and start the daemon.

```bash
make
python3 clipboard_popup.py daemon
```

Toggle the popup:

```bash
python3 clipboard_popup.py toggle
```

Check daemon state:

```bash
python3 clipboard_popup.py status
```

## Sway binding

Add this to your Sway config:

```conf
set $clipboard_popup /absolute/path/to/arch-utils/desktop-manager/clipboard/clipboard_popup.py
bindsym --no-repeat $mod+v exec /absolute/path/to/clipboard/toggle
exec_always python3 $clipboard_popup daemon >/dev/null 2>&1
```

In the current Sway config, `$mod+v` now opens the clipboard popup and vertical split moved to `$mod+Shift+v`.

Reload Sway after editing:

```bash
swaymsg reload
```

## Notes

- The popup is a transparent full-output layer surface; the compositor's pointer-enter event supplies the cursor position, and the visible frame is placed with a corner at the cursor.
- Default placement is down-left. If there is not enough room on the left, it flips to down-right. If there is not enough room below, it flips upward.
- If no pointer event arrives within 300 ms (cursor on another output), the frame falls back to the output center.
- Pressing `Esc` or clicking anywhere outside the frame closes the popup.
- The focused window is recorded before the popup opens and explicitly refocused (`swaymsg [con_id=…] focus`) before the paste keystroke is injected, so the paste always lands in the window that was active.
- Terminals (foot, kitty, alacritty, wezterm, ghostty, …) receive `Ctrl+Shift+V` for text entries, since `Ctrl+V` is a literal control byte there and TUIs like Codex bind it to image-attach. Image entries still get `Ctrl+V` so Codex's image paste works.
- If paste injection tools are missing, selection still restores the clipboard immediately, but you will need to press `Ctrl+V` manually. Install `wtype` to make click-to-paste work:

```bash
sudo pacman -S --needed wtype
```

- State is stored under `~/.local/state/clipboard-popup`.
- Runtime logs are written to `~/.local/state/clipboard-popup/clipboard-popup.log`.

## Links: other devices' clipboards and galleries

[clipboard_links.py](clipboard_links.py) adds tabs for other devices. Nothing
device-specific is in code; links are declared in
`~/.config/clipboard-popup/links.json`:

```json
{
  "links": [
    {
      "name": "Phone",
      "type": "adb",
      "serials": ["PHONE_USB_SERIAL"],
      "wireless": true,
      "clipboard": true,
      "gallery": {"limit": 60}
    },
    {
      "name": "Tablet",
      "type": "adb",
      "serials": ["TABLET_USB_SERIAL"],
      "wireless": true,
      "clipboard": true,
      "gallery": {"limit": 60}
    }
  ]
}
```

1. Install `android-tools` and `scrcpy`. On each device, enable USB debugging and approve only a trusted computer. Replace the example serials with the USB entries from `adb devices -l`. Leave out any device you do not use. Restart the clipboard daemon or log in again after editing the file.
2. For cable-free access, enable **Wireless debugging** on a trusted Wi-Fi network. If required, use Android’s **Pair device with pairing code** and `adb pair HOST:PORT`. With `"wireless": true`, a disconnected link looks for the configured USB serial in Android’s TLS debug services and verifies the hardware serial before use. No fixed IP or legacy TCP port is required. If Android switches off wireless debugging after a reboot or network change, [Desktop Reconnect](../android/reconnect/README.md) can request it again after unlock. Android still controls network approval.
3. Open **Win+V**. The first row contains Computer, Phone and Tablet histories. The second has each device’s gallery. **Ctrl+Tab** and **Ctrl+Shift+Tab** cycle through them. Clicking an item pastes into the previously focused app.

The scrcpy control channel requests text once a second while connected. Android can restrict access while locked. The gallery checks MediaStore every minute, caches recent thumbnails and fetches the original on demand for PNG paste.

### Drag photos into a chat

Focus the message box first. Press **Win+V**, choose **Phone Gallery** or **Tablet Gallery**, then drag a thumbnail into the message box. Dragging shares the original file and leaves your clipboard unchanged. Clicking a thumbnail pastes a PNG instead.

- In the XWayland versions of ChatGPT, Codex and supported Chromium browsers, you can release while the photo loads. Stay in the same window until the attachment appears. Win+V checks the destination again and cancels if the window changed.
- If the preview says **Hold to load…**, keep holding until it says **Ready**. Some native Wayland browsers decide whether to accept the file before you release. If you release early, a notification lets you know when you can drag the same photo again without downloading it twice.

Win+V downloads only the selected original and keeps a private temporary copy for ten minutes. For videos, other folders or larger transfers, use the [Waybar buttons](../docs/control-center.md#phone-and-tablet-access).

Each link stores history and thumbnails under `~/.local/state/clipboard-popup/links/<name>/`. These can contain sensitive data and remain available offline. Keep unique names and serials for each device. Remove the corresponding cache before reusing a name for different hardware. Keep the link configuration and caches out of Git.

## Perf test

`tests/perf_boot.py` proves the ≤50 ms boot budget. It spawns the exact
command the Sway binding executes (`sh -c "…/clipboard/toggle"`), and measures
until the daemon logs `popup frame-visible` — the frame painted at its final
on-screen position. Each iteration first injects a real key event (like the
physical mod+v press) because this machine powers the panel off after 10 s
idle; panel resume is not popup boot time.

```bash
python3 tests/perf_boot.py                 # against the live daemon
python3 tests/perf_boot.py --isolated      # throwaway daemon, 200 seeded entries
```

Fails (exit 1) if any run exceeds the budget (default 50 ms, `--budget-ms`).
