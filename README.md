# arch-utils

Arch Linux desktop, clipboard, sandbox, and self-hosted development utilities
maintained together because they share configuration and runtime boundaries.

## Projects

- [`desktop-manager/`](desktop-manager/README.md): Sway/Waybar configuration,
  desktop popups, session restoration, and supporting utilities.
- [`clipboard/`](clipboard/README.md): the Wayland clipboard history daemon,
  popup UI, and its functional/performance tests.
- [`codex-sway-sandbox/`](codex-sway-sandbox/README.md): rootless Podman desktop
  sandboxes, UI automation, the mobile cockpit, and deployment tooling.
- [`git-server/`](git-server/README.md): the Forgejo service and repository
  broker used by sandboxed agents.
- `dotfiles/`: small, hand-maintained shell, Git, Neovim, tmux, and Vim
  configuration that is not owned by `desktop-manager`.

The three projects are normal directories, not nested Git repositories. Their
default path discovery assumes this sibling layout but still supports the old
standalone `~/repos/<project>` arrangement and explicit environment overrides.

## Secrets and generated state

Secrets are intentionally absent. Create local `.env` or `.secrets` files as
required by each component; they, TLS private keys/certificates, build output,
Podman state, sandbox instances, proof captures, and dependency directories are
ignored at every level.

The OpenRouter client reads `OPENROUTER_API_KEY` or `OPENROUTER_KEY` from the
environment or `desktop-manager/.env`. Never commit that file.
