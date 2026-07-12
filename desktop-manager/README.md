# desktop-manager

One repo for the full Sway desktop stack: the popup/waybar runtime, clipboard
popup, Chromium/tmux session restore, and the live configs that glue them
together.

## What lives here

- `config/`: sway, waybar, dunst, swaylock, wofi, foot, tmux, battery-saver, and helper scripts.
- `clipboard/`: the standalone clipboard popup daemon used by the sway bindings.
- repo root: popup runtime, session restore code, Chromium native-host tooling, tests, and vendored `tmux-resurrect`.
- `assets/`: wallpaper assets referenced by the installed config.

## Deploy

```bash
./deploy.sh
```

To also install the Arch packages this setup expects:

```bash
./deploy.sh --install-packages
```

`deploy.sh` renders repo-path placeholders into the installed configs, backs up
any replaced files under `~/.local/state/desktop-manager/backups/`, installs
the Chromium native-host manifest, and validates the generated sway/waybar
configs when those tools are available.

## Notes

- The KeePass popup (leftmost tray icon) reads `~/.config/keepass-popup.json`
  for which `.kdbx` to open, which tag marks "quick access" entries, how many
  to show, and the clipboard-clear timeout. `deploy.sh` points it at a bundled
  demo vault (`assets/keepass/dummy.kdbx`, master password `demo1234`) the
  first time it runs — edit the config to point at your real database. The
  popup only ever reads the vault (via `keepassxc-cli export`/`clip`); it has
  no code path that writes to it, so "quick access" tagging has to be done
  from inside KeePassXC itself.
- Runtime state intentionally still uses the existing `wifi-popup` names under
  `~/.local/state` so current session snapshots and encrypted browser captures
  keep working.
- Chromium custom `--user-data-dir` profiles need an extra
  `chromium_session/bin/install --user-data-dir ...` invocation if you use them.
