/* global chrome */
"use strict";

// Keep the encrypted rolling cache near the user's current state.  The content
// script sends no page data itself; it only tells the privileged service worker
// that a fresh checkpoint is worthwhile.
let dirtyTimer = null;

function markDirty() {
  if (dirtyTimer) clearTimeout(dirtyTimer);
  dirtyTimer = setTimeout(() => {
    dirtyTimer = null;
    void chrome.runtime.sendMessage({ type: "wifi-popup-page-dirty" }).catch(() => {});
  }, 2500);
}

document.addEventListener("input", markDirty, { capture: true, passive: true });
document.addEventListener("change", markDirty, { capture: true, passive: true });
document.addEventListener("scroll", markDirty, { capture: true, passive: true });

