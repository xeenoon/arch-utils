#!/usr/bin/env bash
set -euo pipefail

# Rebind the desktop for life inside the sandbox (its user is literally
# "sandbox"); a no-op everywhere else. Run from sway's exec_always.
#
# When the sandbox desktop is attached to a real monitor as a native window
# (`./sandbox attach` on the host), the HOST compositor sees every Mod4 chord
# first and swallows it — only combos the host doesn't bind reach the sandbox.
# The host deliberately binds nothing on Alt (see config comments), so in
# here everything moves onto Alt and the Mod4 equivalents are unbound:
#
#   waybar peek       ONLY while the Alt key is physically held
#   new terminal      ONLY Alt+Return
#   new browser       ONLY Alt+C
#   switch workspace  ONLY Alt+1..9 (and 0 -> workspace 10)
#
# $1/$2 are the terminal and browser launch commands, passed from the config
# so sway's $term/$browser variable expansion stays the single source of truth.

[ "$(whoami)" = "sandbox" ] || exit 0

term="${1:-foot}"
browser="${2:-chromium}"

# Reveal the bars only while Alt is physically held. Press bindings use
# keysyms and release bindings use XKB keycodes (Alt_L=64, Alt_R=108) so the
# two stay distinct in Sway's binding table.
swaymsg "bar mainbar modifier none" || true
swaymsg "bar bottombar modifier none" || true
for key in Alt_L Alt_R; do
  swaymsg "bindsym --no-repeat $key exec ~/.config/sway/scripts/waybar-reveal.sh hold"
done
for code in 64 108; do
  swaymsg "bindcode --release $code exec ~/.config/sway/scripts/waybar-reveal.sh release"
done

# New windows: only Alt+Return (terminal) / Alt+C (browser).
swaymsg "bindsym Mod1+Return exec $term"
swaymsg "bindsym Mod1+c exec $browser"
swaymsg "unbindsym Mod4+Return" || true
swaymsg "unbindsym Mod4+c" || true

# Workspace switching: only Alt+1..9 (0 keeps workspace 10 reachable).
for i in 1 2 3 4 5 6 7 8 9; do
  swaymsg "bindsym Mod1+$i workspace number $i"
  swaymsg "unbindsym Mod4+$i" || true
done
swaymsg "bindsym Mod1+0 workspace number 10"
swaymsg "unbindsym Mod4+0" || true
