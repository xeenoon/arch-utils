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

## Install

Normally through the desktop build, which owns the toggle:

    ./build.sh --bouncing-heads     # patched locker, 20s locked-idle blank
    ./build.sh                      # packaged swaylock, 3s blank

The toggle is sticky in the same sense as `--session-restore`: it is recorded
at `$XDG_STATE_HOME/desktop-manager/bouncing-heads.enabled`, and a build
without the flag turns it back off. A failed lockscreen build falls back to the
packaged swaylock rather than leaving the session without a locker.

The locked-idle blank follows the toggle, because the longer wait only earns
its keep when there is something on screen to look at.

To install just the locker without a full desktop build:

    ./install.sh

Copies the built binary to `~/.local/bin/swaylock`, which comes first on PATH
and so shadows the packaged `/usr/bin/swaylock` for every bare `swaylock` call
-- the `$mod+l` binding, swayidle's `before-sleep`, and desktop-manager's own
calls all use the bare name. No sudo, and the packaged binary stays in place as
a fallback.

It copies rather than symlinks the build output on purpose: a `ninja clean` or
a failed rebuild must not be able to break the lock screen.

To revert:

    rm ~/.local/bin/swaylock

## Background

The lock background used to be a flat grey (`color=808080`). It is now an
image, `assets/background.png`, wired up in `config/swaylock/config` as:

    image=__REPO_DIR__/lockscreen/assets/background.png
    scaling=fill

`__REPO_DIR__` is substituted at install time with the stable install-root
symlink, so the path keeps working across rebuilds. **Swap the PNG at that path
to change the lock screen** -- nothing else needs touching, and any size works
since `scaling=fill` covers the output.

This is independent of the `--bouncing-heads` toggle: `image=` is plain
upstream swaylock, so the background applies whether or not the patched locker
is installed.

`color` is still read, but only as the fallback when the image cannot be
loaded, so it is set to the image's base tone (`16171A`) rather than to a grey
that would flash if the asset ever went missing.

The shipped PNG is a dark, low-contrast backdrop -- a soft off-centre glow, a
vignette, and a very faint grid as a nod to the whiteboard -- chosen so the
orange and blue heads stay legible on top. It is dithered to a 64-colour
palette, which keeps an 8-bit ramp this shallow from banding while holding the
file to 60K.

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

## Assets

`assets/` holds the two heads, traced from `source-photo.webp` (a whiteboard
doodle) by classifying ink pixels into orange and blue against a
lighting-normalised local paper estimate, then tracing each mask with potrace.

The SVGs are the source of truth and are already rotated upright (the doodle
was drawn sideways); the checked-in PNGs are a convenience render. The blue
head's face oval was never finished in the original -- the orange head sits
where the top of the arc would go -- so that segment is reconstructed: an
ellipse fitted to the drawn part of the arc gives the outgoing tangent, and a
Bezier at the measured 10px stroke width bridges to where the hairline starts.

Final rasterisation should happen at the output's device scale rather than
scaling the checked-in PNGs, or the art goes soft on the 1.5x panel.
