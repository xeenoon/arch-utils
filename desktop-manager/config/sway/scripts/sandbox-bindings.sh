#!/usr/bin/env bash
set -euo pipefail

# Rebind the desktop for life inside the sandbox (its user is literally
# "sandbox"); a no-op everywhere else. Run from sway's exec_always.
#
# When the sandbox desktop is attached to a real monitor as a native window
# (`./sandbox attach` on the host), the HOST compositor sees every Mod4 chord
# first and swallows it — only combos the host doesn't bind reach the sandbox.
# The host deliberately binds nothing on Ctrl+Alt (see config comments), so in
# here everything moves onto Ctrl+Alt and the Mod4 equivalents are unbound:
#
#   waybar peek       ONLY the Ctrl+Alt chord (holding Mod4 no longer reveals)
#   new terminal      ONLY Ctrl+Alt+Return
#   new browser       ONLY Ctrl+Alt+C
#   switch workspace  ONLY Ctrl+Alt+1..9 (and 0 -> workspace 10)
#
# $1/$2 are the terminal and browser launch commands, passed from the config
# so sway's $term/$browser variable expansion stays the single source of truth.

[ "$(whoami)" = "sandbox" ] || exit 0

term="${1:-foot}"
browser="${2:-chromium}"

# Waybar peek: only the Ctrl+Alt chord. Bound for either press order since
# sway only matches on the last keysym pressed while the other is held.
swaymsg "bindsym --no-repeat Control+Alt_L  exec ~/.config/sway/scripts/waybar-reveal.sh ping"
swaymsg "bindsym --no-repeat Mod1+Control_L exec ~/.config/sway/scripts/waybar-reveal.sh ping"
# ... and NOT the Mod4 hold the bar blocks configure for real machines.
swaymsg "bar mainbar modifier none" || true
swaymsg "bar bottombar modifier none" || true

# New windows: only Ctrl+Alt+Return (terminal) / Ctrl+Alt+C (browser).
swaymsg "bindsym Control+Mod1+Return exec $term"
swaymsg "bindsym Control+Mod1+c exec $browser"
swaymsg "unbindsym Mod4+Return" || true
swaymsg "unbindsym Mod4+c" || true

# Workspace switching: only Ctrl+Alt+1..9 (0 keeps workspace 10 reachable).
for i in 1 2 3 4 5 6 7 8 9; do
  swaymsg "bindsym Control+Mod1+$i workspace number $i"
  swaymsg "unbindsym Mod4+$i" || true
done
swaymsg "bindsym Control+Mod1+0 workspace number 10"
swaymsg "unbindsym Mod4+0" || true
