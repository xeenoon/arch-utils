# Vendored tmux-resurrect

This is the runtime subset of
[tmux-plugins/tmux-resurrect](https://github.com/tmux-plugins/tmux-resurrect),
pinned at commit `cff343cf9e81983d3da0c8562b01616f12e8d548` (fetched
2026-07-10). Its MIT licence is in `LICENSE.md`.

There are two small compatibility/reliability changes in `scripts/helpers.sh`:
hostname expansion falls back to `uname -n` because this Arch installation
does not have the optional `hostname(1)` utility, and checkpoint filenames add
nanoseconds so two saves in one second cannot collide. Snapshot and restore
behaviour is otherwise upstream.
