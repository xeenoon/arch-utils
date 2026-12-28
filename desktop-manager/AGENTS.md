# Desktop Manager

These instructions cover the desktop-manager directory of arch-utils. Run the commands below from this directory.

## Source map

- `config/sway/config` owns bindings, startup and bar definitions. `config/waybar/` owns module order, actions and styling. The build replaces `__REPO_DIR__` with the stable install link.
- `control-center` is the on-demand command. `control_center/window.py` handles navigation, `ui.py` and `style.css` hold the shared visual language. Keep application lookup, preference storage and display integration independent of GTK page construction.
- `popupctl` sends commands to `popupd.py`. A blocked callback there can freeze every existing popup. Keep the control center usable even if that daemon is stuck.
- See [the control center guide](docs/control-center.md) for the user files and [the README](README.md) for the session restore opt-in.

## Editing a live desktop

- Check the active branch, working tree and `readlink -f ~/.local/share/desktop-manager/current`. This checkout may be running the desktop. Preserve local edits and the user's session restore choice.
- Keep machine-specific settings, output names, personal keybindings, tokens, session captures and logs out of commits. Preserve `~/.config/sway/local.conf`, `outputs`, `workspaces` and `~/.config/desktop-manager/` across installs.
- Use desktop IDs and GIO for app launch. Avoid shell interpolation. Never wait on captured pipes inherited by a long-lived GUI child. Bound IPC calls and avoid idle polling.
- For new settings, add a validated default and tests in the model, then wire the widget, restore path and documentation. Keep keyboard and Waybar actions on the same entry point.
- Use an isolated Sway session for output changes. Set both `I3SOCK` and `SWAYSOCK` to its socket and verify the Wayland display. Never rearrange a user's physical displays for testing.
- Use `./build.sh --check-only` for validation. A normal build installs configs, touches systemd user units and restarts live services. Back up affected files and review rendered diffs before deployment.

## Quality checks before shipping

Double-check each change in two passes. First verify the implementation with focused tests and a diff review. Then exercise the affected workflow from the user's entry point in a running desktop. Tailor the checks to what changed and record any gaps.

- **Smoothness.** Try first open, repeat open, rapid clicks, keyboard navigation, dismissal and reopening after a workspace or monitor change. Verify the intended page is visible, focused and responsive. Check for flicker, clipping, stale state, duplicate windows and lost edits.
- **Integration.** Follow each affected path from Waybar and the keyboard through Sway to the visible result. Check both hidden and pinned bars, mixed display scales, saved preferences, reloads and recovery from a missing app or unavailable service. Verify personal overrides still work.
- **Performance.** Compare the same workload before and after changes to frequently used paths. Separate cold startup from repeated interactions. Check latency, idle CPU, memory growth and leftover processes or callbacks. Keep expensive work off the GTK event loop. Reuse data only while it remains valid and test invalidation.
- **Clean code and technical debt.** Read the complete diff again after tests. Keep responsibilities clear, share common behaviour and remove obsolete branches, duplicate logic, debug output and unused dependencies. Check formatting and lint in touched code. Fix regressions at the source and add a test that catches the original failure. Keep docs and examples in sync.
- **Completion.** Rerun affected checks after the last edit. Report what passed, what failed, what was measured and what remains unverified. Compare existing failures against the base revision. Never weaken tests to get a green run. Identify any remaining debt, its impact and a concrete next step.

## Validation commands

- Run `./build.sh --check-only` and `python3 -m unittest discover -s tests -p 'test_control_center.py'`.
- For the full suite, build the local GPU library with `make -C gpu`, then run `python3 -m pytest -q tests` with system PyGObject available. Compare unrelated failures against the base commit.
- Validate rendered Sway and Waybar files. Test both display scales, app search and launch, empty pins, reorder, a missing app and a settings save/reopen cycle.
- Inspect `git diff --check` and the staged file list. Work on a topic branch and push only the requested branch.
