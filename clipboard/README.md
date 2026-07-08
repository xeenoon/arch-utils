# Clipboard popup

A small Wayland-first clipboard history popup in two files:

- [clipboard_popup.py](/home/ccw100/Downloads/clipboard/clipboard_popup.py) — CLI entry point, daemon plumbing, history store. Deliberately GTK-free so the `toggle` keybinding and the per-copy `capture-hook` start in ~15 ms instead of paying the ~120 ms GTK import.
- [clipboard_gui.py](/home/ccw100/Downloads/clipboard/clipboard_gui.py) — all GTK code; imported only by the long-running daemon.

What it does:

- keeps clipboard history for the current login session
- watches both text and `image/png` clipboard content
- shows a popup with scrollable boxes, previews, and timestamps
- supports search from a box anchored at the bottom
- restores the chosen item to the clipboard on click
- pastes immediately on click if `wtype` or `ydotool` is installed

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
python3 /home/ccw100/Downloads/clipboard/clipboard_popup.py daemon
```

Toggle the popup:

```bash
python3 /home/ccw100/Downloads/clipboard/clipboard_popup.py toggle
```

Check daemon state:

```bash
python3 /home/ccw100/Downloads/clipboard/clipboard_popup.py status
```

## Sway binding

Add this to your Sway config:

```conf
bindsym $mod+v exec python3 /home/ccw100/Downloads/clipboard/clipboard_popup.py toggle
exec_always python3 /home/ccw100/Downloads/clipboard/clipboard_popup.py daemon >/dev/null 2>&1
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
