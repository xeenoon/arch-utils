# lockscreen

A patched swaylock that animates the two whiteboard heads bouncing around the
locked screen, DVD-logo style, colliding with the edges and with each other.

## Why a vendored fork

Nothing composites above an `ext-session-lock-v1` surface, so an animated
overlay on top of a running swaylock is impossible -- the animation has to be
part of the locker itself. swaylock is small C + cairo and already does the
auth correctly, so we patch it rather than write a locker from scratch: the
PAM path stays untouched and only rendering changes.

`swaylock/` is a plain vendored copy of upstream swaylock **v1.8.6** (matching
the installed Arch package), following the `vendor/tmux-resurrect` convention
in this repo. The first commit is pristine upstream so later diffs against
upstream stay readable.

## Build

    ./build.sh

Leaves the binary at `swaylock/build/swaylock`. It is deliberately **not**
installed over `/usr/bin/swaylock`, and `$mod+l` stays bound to the packaged
swaylock until this one is proven.

Auth needs no setuid and no sudo: `/etc/pam.d/swaylock` exists, and PAM's
`pam_unix` reads shadow through the setuid `unix_chkpwd` helper, exactly as it
does for the packaged binary.

## Testing

This is a lock screen -- the only meaningful test is locking the screen with
it. There is no separate demo app.

Before running it on the real session, have an escape hatch open:

  * Keep a TTY ready (Ctrl+Alt+F2, log in, `pkill -x swaylock`).
  * If a lock client crashes, sway keeps the session **locked** with a blank
    screen, by design of `ext-session-lock-v1`. That is a safety property --
    the desktop is never exposed -- but it does mean a crash costs you the
    session unless you can reach a TTY.

Run it by absolute path:

    ./swaylock/build/swaylock

## Idle interaction

`~/.local/bin/swayidle-lock` powers the screen off after idling while locked.
That timeout was raised from 3s to 20s so the animation is actually visible.
Frame callbacks stop firing while an output is powered off, so the animation
costs nothing when the screen is dark -- no explicit check needed.

## Design notes

  * Two bodies, no spin -- each head is one pre-rasterised cairo surface,
    translated per frame.
  * Wall bounce against the AABB; head-to-head as circle-circle, equal mass,
    with overlap pushout before the impulse.
  * Speeds renormalised to a constant after every resolution, so the heads
    never slow down or stall.
  * Damage only the union of the old and new rects per frame.
  * Art is rasterised at the output's device scale (eDP-1 is 1.5x).
  * One independent simulation per output for now; heads do not cross between
    monitors.
