# Clipboard popup

A small Wayland-first clipboard history popup in two files:

- [clipboard_popup.py](clipboard_popup.py) — CLI entry point, daemon plumbing, history store. Deliberately GTK-free so the `toggle` keybinding and the per-copy `capture-hook` start in ~15 ms instead of paying the ~120 ms GTK import.
- [clipboard_gui.py](clipboard_gui.py) — all GTK code; imported only by the long-running daemon.

What it does:

- keeps clipboard history for the current login session
- watches both text and `image/png` clipboard content
- shows a popup with scrollable boxes, previews, timestamps, and a per-entry delete button
- caps the list at 50 entries per page; a Prev/Page/Next bar sits at the bottom of the scroll list and the popup always reopens on page 1
- supports search from a box anchored at the bottom (search results are paged the same way)
- restores the chosen item to the clipboard on click
- pastes immediately on click if `wtype` or `ydotool` is installed
- opens in under 50 ms from the keybind: the toggle client is a pure socket send, the daemon pre-builds the widget tree, and the overlay surface stays mapped (inert: no input region, no keyboard grab) so a show never pays a compositor map/configure round trip

## Why this shape

On Linux Wayland, the Windows behavior you described is not available through one generic API. The difficult parts are compositor-controlled:

- global `Super+V` hotkeys
- reading the current pointer position across apps
- synthetic paste into arbitrary apps

The simplest workable approach is:

1. run a daemon that watches the clipboard
2. bind `Super+V` in the compositor to `python3 ... toggle`
3. on click, restore the clipboard and optionally inject `Ctrl+V` if an injector exists

## Run

Start the daemon:

```bash
cd clipboard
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
set $clipboard_popup /absolute/path/to/arch-utils/clipboard/clipboard_popup.py
bindsym $mod+v exec python3 $clipboard_popup toggle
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

## Perf test

`tests/perf_boot.py` proves the ≤50 ms boot budget. It spawns the exact
command the sway binding executes (`sh -c "python3 … toggle"`), and measures
until the daemon logs `popup frame-visible` — the frame painted at its final
on-screen position. Each iteration first injects a real key event (like the
physical mod+v press) because this machine powers the panel off after 10 s
idle; panel resume is not popup boot time.

```bash
python3 tests/perf_boot.py                 # against the live daemon
python3 tests/perf_boot.py --isolated      # throwaway daemon, 200 seeded entries
```

Fails (exit 1) if any run exceeds the budget (default 50 ms, `--budget-ms`).
