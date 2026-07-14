# Ideas / backlog

## Picture-in-picture attach

Attach a sandbox as a normal resizable floating window on the host desktop
instead of a borderless monitor-filling one, so you can watch an agent work in
a corner while doing other things.

Most of the plumbing already exists: the attach path asks the sandbox's sway
for a `create_output`, which materializes as a native window on the host
compositor — the PiP variant simply *skips* the host-side step that makes it
borderless, floating-fullscreen, and skips disabling the sandbox's headless
output. Sketch:

- `./sandbox attach --pip [name]` (maybe `--pip=WxH` for an initial size)
- host sway rules: keep it a floating, resizable, always-on-top window with a
  normal border/title instead of covering an output
- keep the headless output enabled and mirror/scale rather than moving all
  workspaces over, OR treat the PiP window as a small second output — decide
  which after testing how sway handles tiny output sizes
- input should still pass through when clicked (it's a real nested-backend
  window), so it doubles as a quick "reach in and fix something" surface
- clipboard bridge: probably keep one-way export (detached semantics) unless
  the PiP window is focused — TBD
- `detach` / closing the window should restore exactly like the current
  full-monitor attach does
