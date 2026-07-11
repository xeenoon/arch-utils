# Chromium session checkpoints

This directory implements the browser half of wifi-popup's session restore. It
does not mutate or kill a Chromium profile. A Manifest V3 extension captures
browser state and streams it through a native-messaging process to a private,
same-UID Unix socket. The broker encrypts the complete snapshot before it ever
becomes a persistent file.

## Install and launch

Register the native host for the normal Chromium profile:

```sh
chromium_session/bin/install --browser chromium
```

For an isolated/custom `--user-data-dir`, Chromium also searches inside that
profile, so register it there as well:

```sh
chromium_session/bin/install --browser chromium --user-data-dir /tmp/wifi-popup-proof-profile
```

Launch without disabling any existing extensions:

```sh
chromium_session/bin/chromium-with-session --user-data-dir=/tmp/wifi-popup-proof-profile
```

For a real profile, open `chrome://extensions`, verify “wifi-popup Session
Checkpoint” is enabled, open its Details page, and enable **Allow in Incognito**.
Chromium deliberately requires that one user gesture; extensions cannot grant
themselves private-window access.

The launcher adds only `--load-extension=<this directory>/extension`, preserves
all supplied arguments, and exports exact profile/argv metadata to the native
host. It never uses `--disable-extensions-except`.

## Stable adapter API

All successful or failed CLI calls print one JSON object. The exit status is
authoritative.

```sh
chromium_session/bin/chromium-session status
chromium_session/bin/chromium-session save
chromium_session/bin/chromium-session restore              # latest; no snapshot is a safe no-op
chromium_session/bin/chromium-session duplicate            # capture live, then add duplicate windows
chromium_session/bin/chromium-session duplicate SNAPSHOT_ID
chromium_session/bin/chromium-session list
chromium_session/bin/chromium-session save --only-url 'https://chatgpt.com/?temporary-chat=true'
```

`save` is also available as `snapshot`. If no Chromium process exists, `save`
is a successful `saved:false` no-op. If Chromium is running without a connected
extension, it fails loudly so the power menu cannot claim it protected a browser
that it did not capture. `managed_app_ids` tells the Sway restorer not to launch
the same browser a second time.

Normal saves include password fields only as redacted entries. Use
`--include-passwords` explicitly if that risk is desired. Cookies and ordinary
form values are always sensitive and remain encrypted at rest.

`--only-url` is repeatable and uses exact URL matching in the extension and
cookie collector. It exists for narrow recovery/proof operations without
capturing or disturbing unrelated tabs.

## What is captured

- regular and split-incognito contexts independently, including normal,
  popup/panel and app-style windows;
- tab order, active/pinned/muted/zoom state, groups, titles and URLs;
- window bounds, state and focus;
- values/check state/selections for input, textarea and select controls;
- contenteditable HTML, focused element and scroll position in every accessible frame;
- localStorage, sessionStorage, history state and media position;
- cookies in the correct regular or incognito cookie store;
- MHTML (HTML plus fetched resources) for every page;
- a PNG of every active tab as a last-ditch visual reference.

Before `pageCapture.saveAsMHTML`, live form properties are transactionally
mirrored into HTML attributes/textarea text/selected options. A `finally` block
restores the live DOM immediately afterward. This makes the saved HTML itself
display filled controls, not merely the live-URL replay. Password properties are
temporarily blanked during that transaction unless explicitly included.

Restore creates the destination cookie store first, replays cookies before URL
navigation, restores web storage and reloads, then applies form values/events,
contenteditable state, media, scroll and focus. If live-page scripting fails, the
saved MHTML is opened from a mode-0600 runtime file. Plaintext runtime MHTML is
deleted at the next broker start; persistent `.wsnap` files remain encrypted.

### Ephemeral pages and ChatGPT Temporary Chat

For `https://chatgpt.com/?temporary-chat=true`, reloading the URL creates a new,
blank temporary conversation. The extension therefore extracts a structured
user/assistant transcript and message identifiers from the live renderer and
marks the materialized MHTML `archive_preferred`. Normal restore with the
default `--offline fallback` opens that encrypted archive even if the site is
reachable. This preserves what was visible instead of silently replacing it
with an empty page.

The archive is a visually faithful, searchable, read-only page. If the site has
not exposed a durable conversation identifier, it cannot become the same
interactive server conversation. Use suspend/hibernate for exact renderer and
connection continuity. `proof/run_chatgpt_temporary_proof.py` validates this
behavior without reloading or closing the source window.

## Fast rolling checkpoints

Navigation completion and tab deactivation refresh form state plus MHTML/PNG.
Input, change and scroll events debounce lightweight state refreshes. The hot
copy in `chrome.storage.session` is RAM-only; the broker also merges each update
into a continuously encrypted `rolling-*.wsnap` file without changing `latest`.

`save --fast` atomically promotes the rolling cache and avoids final page
serialization. It is intended for latency-sensitive emergency shutdown; its
JSON warning notes that cookies may be older than a full `save`. A full save is
the correctness-first power-menu default.

## Encryption and trust boundary

Snapshots use AES-256-GCM over gzip-compressed JSON and artifacts. Directories
are `0700`; key/snapshot/latest files are `0600`; socket clients are checked with
Linux `SO_PEERCRED` and must have the same UID. On first use the broker stores a
random key in an unlocked Secret Service collection and verifies it. If Secret
Service is unavailable, it reports
`private-key-file-access-control-only` and keeps a mode-0600 fallback key. If the
service later becomes available, that exact fallback key is migrated and deleted
only after verification, so old snapshots never become unreadable.

The fallback protects against accidental disclosure/other local users, not disk
theft by somebody who obtains both ciphertext and key. Use an encrypted home
filesystem for that threat. Incognito reconstruction necessarily persists data
that Chromium itself would normally delete; this is an explicit semantic change.

If encrypted snapshots already exist and Secret Service plus the exact fallback
key are both unavailable, key loading fails closed; it never generates a
replacement key that would make old snapshots unreadable. Broker startup is
protected by an advisory instance lock, socket ownership is inode-checked, and
full captures are serialized so concurrent save requests cannot interleave.

## Reproducible checks

Run all non-GUI tests:

```sh
WIFI_POPUP_DISABLE_SECRET_SERVICE=1 python3 -m pytest -q chromium_session/tests
node --check chromium_session/extension/service_worker.js
```

The integration test runs a real Unix broker with a fake extension, streams an
MHTML artifact and a partially filled field, verifies neither secret occurs in
the persistent file, authenticates/decrypts it, restores the latest snapshot,
and verifies the offline MHTML URL and duplicate semantics.

For GUI proof, serve `proof/form.html` over loopback, open `?mode=regular` and
`?mode=incognito`, then invoke `fillWifiPopupProof("REGULAR")` or
`fillWifiPopupProof("INCOGNITO")` in the isolated test browser. After save and
duplicate/restore, `readWifiPopupProof()` returns the visible field, storage and
scroll evidence. The deterministic labels also make it possible to verify that
the decrypted in-memory MHTML contains the materialized form text.

The complete isolated GUI proof is automated:

```sh
python3 proof/run_browser_proof.py
```

It launches a disposable regular/Incognito profile, fills both forms plus a
standalone popup/app-style window, captures and encrypts them, completely
closes that Chromium process, restores and duplicates all three windows, stops
the loopback origin, then proves all three offline MHTML pages still render. It
records JSON checks and screenshots under
`proof/artifacts/browser-*`. It detects the user's pre-existing Chromium PID
set and verifies that those processes remain untouched.

## Honest boundary

This reconstructs browser-visible durable state; it cannot serialize a V8 heap,
JavaScript closures, a WebSocket/TLS connection, WebGL/DRM/device handles, or
server-side state. Hibernate remains the only byte-exact continuation for those.
