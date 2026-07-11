# wifi-popup

Custom GTK Wi-Fi popup for Waybar on Sway.

Current goals:

- open near the click position
- show current connection
- show nearby networks in a scrollable panel
- keep the visible list to roughly 5 rows
- provide per-network connect actions
- start with dummy data, then bind to `nmcli`

## Temporary popup test button

Run the plain-text GTK test control to open the popup without relying on the
Waybar Wi-Fi icon or its click target:

```sh
./temporary_button.py
```

Each click explicitly opens (or restarts) the popup through the same launcher
used by Waybar. This file is temporary and can be removed once Waybar clicks
are reliable.
