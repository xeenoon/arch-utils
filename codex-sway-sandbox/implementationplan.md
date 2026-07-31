# Implementation Plan — Sandbox Companion App

A single-user phone app for driving the `codex-sway-sandbox` system over Tailscale
SSH. It is part terminal, part sandbox control plane, part notification client, and
part **custom swipe keyboard** with session-aware autocompletion.

> **Status of this document.** An earlier draft described a system that does not
> match the repo. This version is rebuilt against verified facts, each tied to a
> `file:line` anchor (see §0.1). Any claim about how the sandbox behaves must trace
> to an anchor; anything else is proposed/unbuilt work and is labelled as such.

---

## 0. Context and constraints

Fixed by earlier design discussion:

- **Hosting:** sandboxes run locally on a desktop/server. Access is **SSH only**,
  from **1–2 personal devices**, over **Tailscale**. No router port-forwarding.
- **Git:** the box also runs the self-hosted Forgejo server for laptop↔phone sync.
- **Agents:** `claude` / `codex` run inside sandboxes fully autonomously ("yolo").
  No tool-approval prompts wanted. (This has consequences for §6 — see there.)
- **Threat model:** an unlocked phone is the owner. Security beyond the OS lock +
  on-device key storage is out of scope.

### 0.1 Verified repo facts this plan is built on

| Fact | Anchor |
|---|---|
| No editor (nvim/vim/nano/emacs/helix) and no language server in the image | `Containerfile` (verified by grep) |
| Each sandbox's sshd is published to **host loopback only** | `scripts/start:216` — `--publish "127.0.0.1:$SSH_PORT:$SSH_PORT"` |
| Reaching a container goes host→nested: host-side `tmux new-session -A` → `ssh sandbox@127.0.0.1` → `sandbox-controller` | `scripts/ssh:66,79,86` |
| VNC/noVNC is **still started** (not stripped) | `entrypoint.sh:374` — `sandbox-view start` |
| `socat`/`netcat` are **absent**; container sshd forwarding is `AllowTcpForwarding=local` + `PermitOpen=…$WEB …$VNC`, and **no StreamLocal (unix-socket) forwarding** is enabled | `Containerfile` (grep), `entrypoint.sh:296` — note the restriction lives entirely in these `-o` overrides; `container/sshd_config` contains **no** forwarding directives |
| Existing relay plumbing exists | `scripts/host-broker` (SO_PEERCRED uid auth), `container/forge-relay.py` |
| Agents run fully autonomous | `host-claude.sh:30` `--dangerously-skip-permissions`; `host-codex.sh:29` `--dangerously-bypass-approvals-and-sandbox` |
| Clipboard bridge is **one-way export when detached** | `scripts/attach` (export-only path) |
| Sandboxes are throwaway / recreated | `scripts/recreate`, `host-claude.sh` ("throwaway") |

Two corrections to the earlier draft worth stating plainly:
- It claimed VNC/noVNC "is being stripped" as established fact. It is not stripped;
  that is separate, unfinished, optional work discussed elsewhere. This plan does
  **not** depend on it.
- It claimed nvim `Ctrl-P`/LSP-over-swipe as the headline feature. There is no nvim
  and no LSP in the image, so that feature is now scoped as a gated later phase
  (§7, Phase B), not the headline.

---

## 1. Keyboard architecture decision

**The keyboard *surface* must live inside this app; the *engine* is a decoupled,
independently testable module.**

Two separate claims, both load-bearing.

**Why the surface must be in-app.** The value of the keyboard is that it snaps to
session context — `$PATH` commands, git branches, tmux/sandbox names, on-screen
tokens. A normal Android keyboard is a sandboxed `InputMethodService` that only
sees the target app's `InputConnection`; it **cannot** read the SSH session. So a
system-wide IME can't do context-snapping. The keyboard therefore has to be a view
inside the same app as the terminal, with in-process access to the session state.
(Bonus: because it's our own view, iOS's custom-keyboard restrictions don't apply.)

**Why the engine is decoupled, not monolithic.** The swipe engine depends only on a
**`ContextProvider` interface** (§7.4), never on SSH, Forgejo, or the terminal
directly. This buys three things the earlier "everything in-process" framing gave
up:
1. **Independent testing/development** — the engine runs against a `mock`
   ContextProvider and recorded swipes with **no sandbox** (an explicit user
   requirement; see §7.3).
2. **License isolation** — the GPLv3 CleverKeys engine sits behind the module
   boundary, away from the SSH-key handling and Forgejo code (§12).
3. **Smaller blast radius** — an SSH-layer bug can't wedge the keyboard engine.

**Honest cost (not spun as upside):** the keyboard can never be used in other apps,
and the app is larger and more coupled than four separate tools would be. That is
an accepted trade for context access; the decoupled-engine boundary is what keeps
the coupling from becoming a single fragile blob.

---

## 2. Topology (the part the earlier draft hid)

The phone does **not** talk to containers. It talks to the **host**, and reuses the
host's existing `./sandbox` tooling, which nests into containers.

```
 phone ──Tailscale──▶ HOST sshd  (⚠ NOT IN REPO — see §2.1)
                         │
                         ├─ ./sandbox <name>  /  scripts/ssh
                         │     └─ host-side  tmux new-session -A -s <container>   (scripts/ssh:66)
                         │           └─ ssh sandbox@127.0.0.1:$SSH_PORT           (scripts/start:216)
                         │                 └─ sandbox-controller                  (scripts/ssh:79,86)
                         │                       └─ container tmux / shell
                         └─ ./sandbox list · grim · git/Forgejo · event monitor (§6)
```

Consequences the design must respect:
- Container sshds are on **host loopback**; they are not reachable from the tailnet.
  Everything goes through the host.
- The real shell path is a **double tmux** (host session wrapping a container
  session) mediated by `sandbox-controller` — not a single flat tmux. The recent
  "Drop nested controller tmux session on ssh attach" commit is evidence this area
  is subtle; §5 plans around it rather than assuming it away.
- Because the app drives host tooling, **most features are host commands**
  (`sandbox list`, `scripts/ssh`, host-run `grim`), not direct container sockets.

### 2.1 Prerequisite that does not exist yet
The repo manages containers, **not host access**. There is no host sshd config, no
ProxyJump story, and no phone-key enrollment in this repo. "Phone → host" assumes a
host entry layer that must be built as an explicit prerequisite:
- a host sshd reachable over Tailscale, keys-only;
- the phone's public key installed in the host user's `authorized_keys`
  (**one-time**, host-level — see §8.1, this does *not* recur per sandbox).

This is named work, not a footnote.

---

## 3. Platform & stack

**Primary: Android** — the swipe ecosystem is Android-first (**CleverKeys** engine,
ONNX + XNNPACK), `AndroidKeyStore` + biometrics are first-class, and the §1
in-app-surface decision sidesteps IME restrictions.

**iOS is a possible later port**, bigger lift: ONNX Runtime has an iOS build so the
engine can be re-implemented, but there's no CleverKeys reuse and background
delivery is more restricted (§6). Do not share keyboard code across platforms
initially.

Stack: Kotlin + Jetpack Compose; an SSH client lib (sshj / Apache MINA SSHD);
ONNX Runtime Android; a VT100 terminal widget. Candidate for the terminal widget:
Termux's `terminal-view`/`terminal-emulator` modules — these **derive from
jackpal's Apache-2.0 Terminal Emulator**, but the exact license of Termux's fork
of them is an **open upstream question** (termux-app issue #4257) and the parent
app is GPLv3. So treat it as **candidate, license-to-verify** — not a settled
Apache-2.0 fact — because if it resolves to GPL it compounds the CleverKeys
copyleft (§12). Integration is likewise unverified.

Performance note: CleverKeys' "~200ms on a Pixel 7" is a **single-component floor**
for raw model inference. Our per-swipe budget is larger — it adds context fetches,
dynamic-lexicon-constrained beam search, and ranking. Treat 200ms as the model
floor, not the system budget (§7.9 quantifies the rest).

---

## 4. Transport

**One SSH connection, phone → host.** The app drives host tooling over it; it does
not open per-container sessions (that follows from §2 / decision on topology).

- **Key auth only.** `ed25519` generated on-device, stored in `AndroidKeyStore`
  (hardware-backed where available), biometric-gated, non-exportable. Enrollment in
  §8.1.
- **Known-hosts pinning** on the host key; warn loudly on change.
- **Reconnect/resume.** Phone networks drop constantly; auto-reconnect with backoff.
  Because shells are tmux attaches (§5), a reconnect is a UI blip, not lost work.
- **No `socat`/`netcat` transport tricks.** The earlier draft's
  `ssh host socat - UNIX-CONNECT:…` does not work — neither tool is installed, and
  sshd forwarding is restricted to the web/vnc ports (`entrypoint.sh:296`). Where a
  unix-socket bridge is genuinely needed, follow the **existing Python-relay
  pattern** (`container/forge-relay.py` in-container half; `scripts/host-broker`
  host half, with its `SO_PEERCRED` uid check) rather than inventing transport.

Honest cost: the transport layer (host-key handling, keepalives, channel teardown,
reconnect) is where most of the early bugs will live. Budget real time for it.

---

## 5. Terminal

### 5.1 tmux-native, via the real path
The shell view attaches through the existing `scripts/ssh` flow, which means a
**host-side tmux session** (`tmux new-session -A -s <container>`, `scripts/ssh:66`)
wrapping a container-side session via `sandbox-controller`. The app must model this
double-tmux/controller reality, not a single flat tmux.

Persistence is the payoff and it's free: close the app or drop the network, and
tmux (plus `tmux-resurrect`, already configured) holds state.

Open question for implementation: whether to consume **tmux control mode (`-CC`)**
for structured per-pane events (cleaner for routing swipe context to a specific
pane, §7) vs. plain attach + raw VT for the MVP. Start with plain attach; revisit.

### 5.2 Rendering & input
- Real VT/xterm-256color emulator.
- **Custom key bar** for hidden keys, sized for future nvim use: `Esc`, `Ctrl`,
  `Alt`, `Tab`, arrows, and vim motions (`$`, `0`, `^`, `w`, `b`, `dd`, `ciw`).
  tmux is configured with vim keybinds server-side, so the bar mostly sends literal
  keys.
- Cut, deliberately: command palette, snippet manager, font settings, horizontal
  scroll. tmux + the editor already provide these.

### 5.3 Pull-from-pane (copy)
Only extraction path is tmux copy-mode as on desktop: `Ctrl-b [` → select → `Enter`
delivers the tmux buffer to the phone clipboard. No file browser.

### 5.4 Manual clipboard
A dedicated clipboard button overrides the unreliable OS long-press paste. It can
also drive the existing `--clipboard` bridge — **with a caveat**: `scripts/attach`
shows that a **detached** sandbox retains **one-way export** behaviour (sandbox →
host), not bidirectional. So "paste into the sandbox" is only reliable when a
`--clipboard` session is active; the button must reflect that state, not assume the
bidirectional happy path.

---

## 6. Notifications — server-owned (Instagram model)

Wanted events, only these: **task complete**, **agent asks for clarification**,
**session/daemon died unexpectedly**.

### 6.1 The server owns detection, state, and history
Design principle (per decision): the **host owns the notifications**, like a social
app's backend. A **host-side monitor daemon** continuously watches all sandboxes,
decides when a notification is warranted, stores the notification state + history,
and pushes to the phone. The phone is a **receiver**: it displays pushes and can
pull the full history on open. No notification logic lives on the phone; no
persistent SSH socket is held for delivery.

Event sources feeding the daemon:
- **Agent lifecycle — and this is a real change, not "wrap the launcher."** The
  wrappers currently **`exec`** the agent (`host-claude.sh:30`, `host-codex.sh:29`):
  after `exec` the wrapper process is *replaced* by the agent, so it can observe
  nothing afterward — not idle, not even its own exit. To emit start / idle-at-
  prompt / exit events you must **drop the `exec` and run the agent under a
  supervising parent (a PTY monitor)**. That interacts with the autonomy-flag
  injection already in those files and is the actual mechanism behind every §6
  event. Transport of the emitted events reuses the `forge-relay.py` / `host-broker`
  **mounted-unix-socket** pattern (`/run/host-control/...`), not SSH forwarding.
- **Daemon death** — `entrypoint.sh` already `wait -n`'s on sshd/sway and logs which
  died; extend that path to emit an event.

### 6.2 Delivery
Self-hosted push: the daemon publishes to a **self-hosted ntfy** server; the phone
subscribes and shows OS notifications, matching "server owns the messages, merely
notifies the phone." History lives on the host/ntfy and is pulled on open.

Honest about the costs — ntfy does **not** dissolve the notification trilemma, it
relocates it:
- **Battery cost moved, not deleted.** A self-hosted ntfy topic *without* FCM means
  the **ntfy Android app holds its own persistent foreground-service websocket** —
  the exact always-on-socket cost the earlier draft was rightly criticized for,
  just living in ntfy's process instead of ours. The *only* way to avoid that
  persistent socket is ntfy-over-FCM, which is the cloud dependency we're avoiding.
  So: self-hosted-without-FCM = persistent foreground socket (in the ntfy app).
- **On-tailnet only.** The phone reaches the self-hosted ntfy over Tailscale. If
  Tailscale is off / backgrounded-and-killed / off-network — i.e. some of the exact
  "I walked away" moments notifications exist for — no push arrives.

Net: ntfy is still a reasonable pick (it keeps notification *logic and history* on
the server, which is the point), but it is "persistent socket in the ntfy app,
delivered only while on the tailnet," not "free and cloudless." If reliable
delivery while fully disconnected from the tailnet ever matters, that forces FCM
(or an external relay) — a deliberate trade, flagged here rather than buried.

### 6.3 Honest reconciliation with autonomy (the hard one)
The most-wanted event — "agent asks for clarification" — is the **weakest signal**,
and our own autonomy choice is why. Agents run `--dangerously-skip-permissions` /
`--dangerously-bypass-approvals-and-sandbox` (`host-claude.sh:30`,
`host-codex.sh:29`): a yolo agent is designed **not** to stop for approval. What
remains detectable is "process is idle, blocked on a read at a prompt" in an
interactive TUI session — and that is **best-effort and version-sensitive**, not a
clean API. So:
- **task complete** and **died** are the reliable notifications; build those first.
- **clarification** is delivered on a best-effort idle-at-prompt heuristic, flagged
  as such, and may miss or misfire. Prompt-string matching is the last resort and
  is explicitly not relied upon.

This tension is real and is stated here rather than hidden.

---

## 7. The swipe-to-type engine

Research background and citations in §11. The engine is the differentiator; it is
also research-grade and the riskiest part, so it is built decoupled and
test-first.

### 7.1 The two paradigms (why we pick what we pick)
- **Deterministic template matching (SHARK2 / ShapeWriter, 2004):** ideal gesture
  per word from key centres; scale/translation-invariant normalization + resampling;
  a **shape channel** + a **location channel**; times a frequency prior. Zero
  training, graceful, but weak on noisy input.
- **Neural sequence decoding (Google LSTM-CTC 2015 → transformer today):** treat a
  swipe like speech; decode to characters. **4–22% absolute WER improvement** over
  shape matching and robust where shape matching hits ~0%.

**Decision:** frozen **neural spatial model** for trajectory→characters, plus
**deterministic machinery** (lexicon trie + frequency priors + a hard raw-fallback
rule) carrying *our* session context. This is the `C∘L∘G` structure Gboard uses;
we contribute the novel part — a **session-sourced dynamic lexicon**.

### 7.2 Base engine
Reuse the **CleverKeys** transformer encoder-decoder (quantized ONNX + XNNPACK,
char-level autoregressive, beam width 8 with length-norm/pruning/early-stop; input
features x/y + velocity + acceleration + nearest keys). It is the only open-source
swipe engine proven to work inside a terminal, and its training code + datasets are
open. Model stays **frozen**; we replace only the dictionary layer. GPLv3
obligation in §12.

### 7.3 Standalone test harness (first-class, built early)
Per requirement: the keyboard must be testable **in its entirety without any
sandbox**. So:
- The engine depends only on the `ContextProvider` interface (§7.4).
- A **`mock` ContextProvider** supplies synthetic candidate sets (fake PATH, fake
  branches, fake tmux/sandbox names, fake on-screen tokens).
- A corpus of **recorded swipe trajectories** with ground-truth targets.
- A **decode-accuracy eval metric** (top-1 / top-3 word accuracy on the corpus)
  run in CI. **Scope note:** a static corpus catches **engine regressions**, and if
  it's CleverKeys' public data it measures *their* users' thumbs. It does **not**
  measure *your* geometry. Answering "does this work for me" needs a separate,
  currently-unscoped **capture-and-label pipeline**: record your own swipes each
  tagged with the intended token, and eval against that. That personal corpus is
  its own small task (a labelling mode in the dev surface below), listed here so the
  claim isn't overstated the way the borrowed 200ms number was.
- A dev surface (a plain text field, no SSH) to try the keyboard live — and to
  double as the capture-and-label tool for the personal corpus above.

This harness is how §7 is developed; the `real` ContextProvider is wired in later.

### 7.4 Context / mode detection (`ContextProvider`)
Interface with `real` (host queries via §4) and `mock` (harness) implementations.
Mode is chosen from the focused pane:
- `tmux display -p '#{pane_current_command}'` → `bash`/`zsh` = command mode,
  `nvim` = code mode (Phase B), agent CLI = prompt mode.
- Shell line position: first token = commands, later tokens = args/paths/flags.
- Manual **Raw / Snap toggle** for when detection is wrong.

Multi-sandbox routing (a real problem the earlier draft ignored): "focused pane"
and "on-screen tokens" are defined relative to the **currently attached session**
the app is showing. The ContextProvider is scoped to that one attached
sandbox/pane; switching sandboxes swaps the provider's target. This is stated as a
first-class concern, not assumed singular.

### 7.5 Candidate sources (Phase A — no editor needed)
- **Command mode:** shell builtins + coreutils; `$PATH` (`compgen -c`); aliases &
  functions (`close`, `new-task`, `open-pr`, `sandbox`); weighted history
  (`fc -l`); subcommand/flag lists for the command on the line.
- **Argument mode:** cwd entries; project paths (`/workspace`, `instances/<name>`);
  env vars after `$`; git refs; tmux session/window/pane names; sandbox names
  (`sandbox list`); Forgejo repo names.
- **Universal, highest priority:** tokens **currently visible in the attached
  pane**. Scraping this is not a local read — it's `tmux capture-pane` run inside
  the *container* tmux, reached through the host tmux + `sandbox-controller` (another
  traversal of the §2 nesting). Cache the captured tokens and refresh on pane
  change rather than per-swipe.

Each candidate carries a **source tag** (`cmd·file·branch·var·tmux`) shown in the
prediction bar.

### 7.6 Ranking (determinism × ML)
```
score = w_shape · P_neural(candidate | trajectory)     ← ML, frozen
      + w_ctx   · contextWeight(candidate)             ← deterministic
```
`contextWeight` = source priority (on-screen > session-used > static) × recency ×
frequency (with decay) × relevance. User-tunable weights. Analogue of Gboard
interpolating a base LM with a dynamic personal LM.

### 7.7 Raw-fallback rule (hard requirement)
If no lexicon candidate clears threshold, **emit the raw decode verbatim, no
dictionary correction** — `chmod` stays `chmod`. Implemented like Gboard's epsilon
OOV arc. Ordinary autocorrect is allowed only in prompt mode. In a terminal a wrong
"correction" runs the wrong command, so predictability wins; this rule is absolute.

### 7.8 Learning — "gets better as I use it"
Adapt the **LM/lexicon only**; never retrain the spatial model on-device.
1. **Adaptive frequency counts** feeding `contextWeight` (immediate).
2. **Personal cache / n-gram LM** interpolated with the base LM.
3. **OOV trie insertion** for new tokens (local version of Google's federated-OOV
   idea; no federation needed for one user).
4. Optional local calibration if your swipe geometry is consistently off.

**Personalization is keyed per-repo, not per-sandbox.** Sandboxes are throwaway
(`scripts/recreate`), so per-instance learning state is wasted; per-repo persists
usefully.

### 7.9 Phase B (gated): nvim `Ctrl-P` / LSP over swipe
**Prerequisite that does not exist today:** there is no nvim and no language server
in the image. This feature is **blocked** until a phase adds an editor toolchain
(nvim + chosen LSPs) to the `Containerfile` and launches nvim with a listen socket.
That phase is named work, costed separately; §7.9 does not proceed without it.

Once available: nvim is an msgpack-RPC server (`nvim --listen`). In insert mode the
app asks nvim for the candidates it *would* offer — `Ctrl-P` buffer keywords and
LSP/omni completion — and injects them as top-priority lexicon entries (source tag
`lsp`/`symbol`). We drive nvim's own completion rather than reimplementing it, so we
inherit whatever the user configured.

**Transport is the hard part, and §4's own cited fact blocks the easy path.** The
nvim RPC endpoint is a unix socket; reaching it would need StreamLocal forwarding —
which is **not** enabled — and even a TCP `--listen` port is unreachable because the
container sshd is locked to `AllowTcpForwarding=local` + `PermitOpen=…web …vnc`
(`entrypoint.sh:296`). So the same lockdown §4 uses to kill the `socat` idea also
kills "just forward the nvim socket." Phase B's transport therefore **is** the
relay work: either (a) extend the existing **mounted-unix-socket** pattern
(`forge-relay.py` + a `/run/host-control`-style bind mount) to expose the nvim
socket, or (b) reach it via `podman exec` from the host (the `scripts/shell`
fallback path). Both are **Containerfile/entrypoint/mount changes plus a relay** —
not "one line to launch nvim with `--listen`." §7.9 does not proceed until that
transport, and the editor toolchain prerequisite above, both exist.

**Latency — corrected.** This is **not** "single-digit ms." Per swipe in code mode:
pane-command query → nvim mode query → LSP `textDocument/completion` (the server may
take hundreds of ms and is itself async/debounced) → feed results into beam search —
all over an SSH-through-host-over-Tailscale-over-phone-radio path. Cursor-position
completion is the **least cacheable** thing in the editor (it changes every
keystroke), so "cache aggressively" does not rescue it. Expect nvim mode to feel
laggier than shell mode; it is **best-effort**, and shell/tmux snapping (Phase A) is
what must feel instant.

### 7.10 Swipe UX
Source-tagged prediction bar; tap to pick, re-swipe to cycle, `Space` commits top;
one-tap **undo-snap** to the raw glide; auto-append `/` after dirs; **Tab still
fires real shell completion**; a swipe-accessible symbol/bracket layer for code.

---

## 8. Data, storage, enrollment

- SSH private key → hardware keystore, non-exportable.
- Host list / tailnet names, known-hosts pins.
- **Per-repo** personalization (frequency models, personal n-gram, OOV tries).
- Cached context with TTLs — disposable.
- No transcripts, no file mirror. Host is the source of truth.

### 8.1 Enrollment (a simplification the topology buys)
Because the app talks to the **host** (§2), the phone's public key is provisioned
**once** into the host user's `authorized_keys`. It does **not** need re-provisioning
into each throwaway sandbox — the host tooling already holds the per-instance keys.
This is the one recurring-operational-step the earlier draft missed, made
non-recurring by the phone→host decision.

---

## 9. Security posture (deliberately minimal)
OS lock + biometric-gated hardware key + Tailscale's private transport + known-hosts
pinning. No app-level second password, audit log, or per-sandbox keys. Accepted
caveat, not an oversight: an unlocked phone is full access to the host and every
sandbox.

---

## 10. Phasing & test strategy

Build order (each phase independently useful):
1. **Host access layer (§2.1)** + transport + tmux terminal (real double-tmux path)
   + key bar. A working SSH cockpit.
2. **Sandbox control plane** (wrap `./sandbox`, `sandbox list`) + Forgejo/PR surface.
3. **Notifications** — host monitor daemon + ntfy; ship *task-complete* and *died*
   first, *clarification* best-effort.
4. **Screenshot viewer** (host-run `grim`, output selection, pan/zoom) + PDF.
5. **Swipe engine — harness first (§7.3):** engine + `mock` ContextProvider +
   recorded-swipe eval, no sandbox.
6. **Swipe engine Phase A:** wire `real` ContextProvider (shell/tmux/on-screen).
7. **Editor toolchain prerequisite** (nvim + LSPs in the image) **+ nvim-socket
   relay transport** (§7.9), then **Swipe engine Phase B** (nvim RPC/LSP).

Test strategy (not just build order):
- **Swipe:** the §7.3 eval harness (top-1/top-3 accuracy on a labelled corpus) in
  CI; regression on decode quality is caught automatically.
- **Transport/control:** integration tests against a real sandbox on the host
  (spin up, `sandbox list`, attach, tear down).
- **Notifications:** inject synthetic lifecycle/death events into the monitor daemon
  and assert a push arrives.

Honest risk map: host access layer is unbuilt (§2.1); observing agent lifecycle
needs the wrappers to stop `exec`-ing and supervise via a PTY (§6.1); "clarification"
detection is fundamentally weak (§6.3); notification delivery is on-tailnet-only with
a persistent socket in the ntfy app (§6.2); Phase B nvim needs relay transport, not
SSH forwarding, plus an editor toolchain (§7.9); nvim-mode latency will feel slow
(§7.9); the CI harness catches engine regressions but **not** personal-geometry fit —
that needs an unscoped capture-and-label corpus (§7.3). None are blockers; all are
real work, not asides.

---

## 11. Background research — how gesture typing works

Condensed from primary sources (§13).

- **Open-source reality:** AOSP `LatinIME` has the gesture UI but a proprietary
  recognizer (`libjni_latinimegoogle.so`); OpenBoard/HeliBoard can't legally ship
  glide typing without it. **CleverKeys** is the fully-open engine — hence §7.2.
- **SHARK2 / ShapeWriter (Kristensson & Zhai, 2004):** template gestures, invariant
  normalization + resampling, shape + location channels, frequency prior.
- **Google LSTM-CTC (Alsharif, Ouyang, Beaufays, Zhai, Breuel, Schalkwyk):** swipe-
  as-speech; 34 features/frame; BLSTM + CTC → characters; trie lexicon FST + beam;
  4–22% WER improvement over shape matching, robust on noisy input.
- **Modern Gboard (`C∘L∘G`; Ouyang et al. 2017; Neural Search Space 2024):** context
  ∘ lexicon ∘ grammar; neural-LM arcs at runtime; **epsilon arcs → unigram for OOV**
  (the model for §7.7); dynamic inference for space errors.
- **Personalization:** adapt the LM/lexicon, not the spatial model; Gboard uses
  `FederatedAveraging` and federated OOV learning — we keep the *local* frequency /
  n-gram / OOV mechanisms (§7.8) and drop federation (irrelevant for one user).
- **nvim:** msgpack-RPC server (`--listen`) exposing `Ctrl-P` buffer completion and
  LSP/omni completion — basis for §7.9 (Phase B).

---

## 12. Licensing

**CleverKeys is GPLv3**, so the engine is copyleft. Under §1 it lives as a
**decoupled module behind the `ContextProvider` boundary** and is exercised by the
standalone harness (§7.3), which isolates the copyleft from the app's SSH-key and
Forgejo code and keeps the engine independently buildable/testable. If distribution
ever needs a permissive license, the alternatives are a clean-room decoder retrained
from the open `CleverKeys-ML` data, or a SHARK2-style deterministic engine (no ML,
lower noisy-input quality). Default: accept GPLv3, keep it behind the module
boundary.

---

## 13. Sources

Gesture-typing algorithms and models:
- SHARK2 (Kristensson & Zhai, UIST 2004): https://dl.acm.org/doi/10.1145/1029632.1029640
- The word-gesture keyboard (CACM 2012): https://dl.acm.org/doi/10.1145/2330667.2330689
- Kristensson gesture-keyboard page: http://pokristensson.com/gesturekeyboard.html
- LSTM Neural Network for Keyboard Gesture Decoding (Google): https://research.google.com/pubs/archive/43461.pdf
- Mobile Keyboard Input Decoding with Finite-State Transducers (Ouyang et al., 2017): https://arxiv.org/abs/1704.03987
- Neural Search Space in Gboard Decoder (2024): https://arxiv.org/html/2410.15575
- The Machine Intelligence Behind Gboard: https://research.google/blog/the-machine-intelligence-behind-gboard/

Personalization / federated learning:
- Federated Learning for Mobile Keyboard Prediction (Hard et al., 2018): https://arxiv.org/abs/1811.03604
- Federated Learning of Out-of-Vocabulary Words (2019): https://arxiv.org/pdf/1903.10635

Open-source keyboards:
- CleverKeys (GitHub): https://github.com/tribixbite/CleverKeys
- CleverKeys project site: https://tribixbite.github.io/CleverKeys/
- CleverKeys on F-Droid: https://f-droid.org/en/packages/tribixbite.cleverkeys/
- HeliBoard (GitHub): https://github.com/heliborg/heliboard
- NLnet — open-source Gesture Typing for AOSP keyboards: https://nlnet.nl/project/GestureTyping/

Notifications:
- ntfy (self-hosted push): https://ntfy.sh

nvim integration (Phase B):
- Neovim RPC / msgpack-rpc API: https://neovim.io/doc/user/api/
- Neovim LSP client: https://neovim.io/doc/user/lsp/
- Neovim insert-mode completion (`Ctrl-P`/`Ctrl-X`): https://neovim.io/doc/user/insert.html
