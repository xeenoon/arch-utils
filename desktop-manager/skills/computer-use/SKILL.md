# Computer Use

Use this guide when interacting with the custom Sway and Waybar setup in this sandbox.

## Environment facts

1. Sway is running headless on `HEADLESS-1`.
2. The top Waybar uses `mainbar`.
3. Popup buttons are wired through `popupctl`.
4. The Forge proof screenshots do not need to be committed to git.

## Revealing the top Waybar

The setup includes a custom reveal script bound to the logo key behavior. Simulating the modifier key is enough to show the top bar.

Command that worked:

```bash
wtype -M logo -m logo
```

You can verify the bar is revealed with:

```bash
swaymsg -t get_bar_config mainbar -r | rg 'hidden_state'
```

Expected visible state:

```text
"hidden_state": "show",
```

## Opening custom Waybar popups

The Waybar module clicks ultimately call `popupctl`. For popup verification in this sandbox, it is acceptable to trigger the same action directly.

Examples:

```bash
./popupctl open brightness
./popupctl open volume
./popupctl toggle wifi
```

For the resident popup daemon:

```bash
./popupctl daemon start
printf 'status\n' > "$XDG_RUNTIME_DIR/popupd.fifo"
tail -n 5 "$XDG_RUNTIME_DIR/popupd.log"
```

## Understanding the custom top bar layout

The module order in `config/waybar/config` is:

1. Workspaces
2. `+` workspace button
3. Focused window title
4. Tray group containing launcher, bluetooth, wifi, volume, brightness, battery, power

That means the brightness button lives in the tray group near the right side of the centered top bar, between volume and battery.

## Screenshot workflow

For full-screen compositor captures:

```bash
grim /tmp/screenshot.png
```

For this headless sandbox, popup layer surfaces were not reliably visible in `grim` even when popupd reported them as visible. The reliable approach was:

1. Generate the popup comparison image into `/tmp`.
2. Upload that image to Forgejo as a PR attachment.
3. Reference the uploaded attachment from the PR body.

## Rendering popup comparison images

For before/after popup comparisons:

1. Save the pre-change module version with `git show main:<file> > /tmp/...`.
2. Instantiate both GTK popup variants with a fixed value.
3. Draw the widget tree to a Cairo image surface.
4. Combine the two PNGs into one comparison image.

This avoids the compositor visibility issue and still produces an exact UI comparison of the popup content.

## Practical notes

1. Keep proof output in `/tmp/<task-name>/` so it stays out of git.
2. If a PR already exists, upload the new screenshot and PATCH the PR body instead of reopening the PR.
3. Check `popupd.log` when a popup is not visible; popup state and command history are logged there.
