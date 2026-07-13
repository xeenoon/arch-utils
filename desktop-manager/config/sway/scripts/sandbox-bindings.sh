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
#   waybar peek       ONLY while the Ctrl+Alt chord is physically held
#   new terminal      ONLY Ctrl+Alt+Return
#   new browser       ONLY Ctrl+Alt+C
#   switch workspace  ONLY Ctrl+Alt+1..9 (and 0 -> workspace 10)
#
# $1/$2 are the terminal and browser launch commands, passed from the config
# so sway's $term/$browser variable expansion stays the single source of truth.

[ "$(whoami)" = "sandbox" ] || exit 0

term="${1:-foot}"
browser="${2:-chromium}"

# Sway's native bar modifier accepts a single modifier, not a Ctrl+Alt chord.
# Install matching press and release bindings for both key orders instead.
# These include the still-held modifier, so ordinary Ctrl/Alt key use remains
# unbound and continues through to applications.
swaymsg "bar mainbar modifier none" || true
swaymsg "bar bottombar modifier none" || true
for chord in Control+Alt_L Control+Alt_R Mod1+Control_L Mod1+Control_R; do
  swaymsg "bindsym --no-repeat $chord exec ~/.config/sway/scripts/waybar-reveal.sh hold"
done
# Keep release bindings distinct from the press bindings in Sway's binding
# table by using XKB keycodes (Alt_L=64, Alt_R=108, Ctrl_L=37, Ctrl_R=105).
for chord in Control+64 Control+108 Mod1+37 Mod1+105; do
  swaymsg "bindcode --release $chord exec ~/.config/sway/scripts/waybar-reveal.sh release"
done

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
