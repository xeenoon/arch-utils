# git-server

Self-hosted [Forgejo](https://forgejo.org/) instance that serves every repo under
`~/repos`. Runs as a rootless Podman container wired into user systemd, so it
starts on boot. This directory can run from the `arch-utils` monorepo or as a
standalone checkout; install scripts resolve their paths from their own location.

## Layout

```
~/repos/
  git-server/        <- this repo (the server, versioned)
  <project>/         <- your projects, each hosted on the forge, default branch = main
  vendor/            <- upstream clones (FreeRTOS, yay, ...) NOT hosted, remotes untouched
```

## Operating it

```sh
scripts/install.sh          # install/refresh the quadlet, enable linger, start Forgejo
systemctl --user status forgejo
systemctl --user restart forgejo
podman logs forgejo
```

Web UI + API: http://localhost:3000   SSH clone port: 2222

Config is entirely in `quadlet/forgejo.container` (env vars). Edit it, re-run
`scripts/install.sh`. Data is the named volume `forgejo-data`.

## Workflow (today: just me)

I review and merge PRs myself in the web UI. Normal loop:

```sh
git clone http://localhost:3000/xeenoon/<repo>.git
git checkout -b wip/<thing>
# edit, commit, push
git push -u origin wip/<thing>
# open a PR in the UI (or via API) against main, review, merge
```

## Workflow (later: agents) — the extension point

The architecture already assumes agents; onboarding one is a single command:

```sh
FORGE_ADMIN_TOKEN=... scripts/new-agent.sh <agent-name>
```

That creates a Forgejo bot account + a scoped token. A sandbox
(`codex-sway-sandbox`) is then handed a **repo name + that token** and runs the
exact same clone -> `wip/<task>` branch -> push -> open-PR loop a human does —
the PR is the only integration point, so agents never touch working trees or
`main` directly. See `scripts/new-agent.sh` for the copy-pasteable flow.

## Moving to a real server later

1. `podman volume export forgejo-data > forgejo-data.tar` on this box.
2. Copy this repo + the tarball to the server.
3. `podman volume import forgejo-data forgejo-data.tar` and `scripts/install.sh`.
4. Update `ROOT_URL`/`SSH_DOMAIN` in the quadlet to the server's hostname.
```
