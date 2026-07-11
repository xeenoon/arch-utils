/* global chrome */
"use strict";

const HOST = "com.wifi_popup.session";
const PROTOCOL = 1;
const BYTE_CHUNK = 180 * 1024;
const MHTML_CAPTURE_TIMEOUT_MS = 15000;
// PWAs and `window.open(..., "popup")` surfaces share the browser process with
// ordinary windows. Capture them too so Sway's PID ownership cannot suppress a
// browser-app window which the browser adapter never recorded.
const CAPTURE_WINDOW_TYPES = ["normal", "popup", "panel", "app"];
const CONTEXT = chrome.extension.inIncognitoContext ? "incognito" : "regular";
const restoreTransfers = new Map();
const bootstrapWindowIds = new Set();
const checkpointTimers = new Map();
const lastActiveTabByWindow = new Map();
let nativePort = null;
let reconnectTimer = null;
let captureQueue = Promise.resolve();
let archiveQueue = Promise.resolve();
let fullCaptureActive = false;

function post(message) {
  if (!nativePort) {
    throw new Error("native session host is disconnected");
  }
  nativePort.postMessage(message);
}

function connectNative() {
  if (nativePort) return;
  try {
    const port = chrome.runtime.connectNative(HOST);
    nativePort = port;
    port.onMessage.addListener((message) => {
      void handleNativeMessage(message).catch((error) => {
        try {
          post({
            type: message.command === "capture" ? "capture_error" : "restore_error",
            request_id: message.request_id,
            error: String(error && error.stack ? error.stack : error),
          });
        } catch (_) {
          // A disconnect is handled by onDisconnect and its retry timer.
        }
      });
    });
    port.onDisconnect.addListener(() => {
      if (nativePort === port) nativePort = null;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      reconnectTimer = setTimeout(connectNative, 1000);
    });
    post({
      type: "hello",
      role: "extension",
      context: CONTEXT,
      protocol: PROTOCOL,
      extension_version: chrome.runtime.getManifest().version,
      user_agent: navigator.userAgent,
    });
  } catch (_) {
    nativePort = null;
    if (reconnectTimer) clearTimeout(reconnectTimer);
    reconnectTimer = setTimeout(connectNative, 1500);
  }
}

chrome.runtime.onStartup.addListener(connectNative);
chrome.runtime.onInstalled.addListener(connectNative);
connectNative();

chrome.runtime.onMessage.addListener((message, sender) => {
  if (message && message.type === "wifi-popup-page-dirty" && sender.tab && sender.tab.id !== undefined) {
    scheduleRollingCheckpoint(sender.tab.id, false, "page-dirty");
  }
});

chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
  if (changeInfo.status === "complete") scheduleRollingCheckpoint(tabId, true, "navigation-complete");
});

chrome.tabs.onActivated.addListener((activeInfo) => {
  const previous = lastActiveTabByWindow.get(activeInfo.windowId);
  if (previous !== undefined && previous !== activeInfo.tabId) {
    scheduleRollingCheckpoint(previous, true, "tab-deactivated");
  }
  lastActiveTabByWindow.set(activeInfo.windowId, activeInfo.tabId);
});

chrome.tabs.onRemoved.addListener((tabId) => {
  try {
    post({ type: "rolling_remove", context: CONTEXT, tab_id: tabId });
  } catch (_) {
    // The broker will reconcile against the next full save after reconnect.
  }
});

function scheduleRollingCheckpoint(tabId, includeArchive, reason) {
  const old = checkpointTimers.get(tabId);
  if (old) clearTimeout(old.timer);
  const combinedArchive = Boolean(includeArchive || (old && old.includeArchive));
  const timer = setTimeout(() => {
    checkpointTimers.delete(tabId);
    void rollingCheckpoint(tabId, combinedArchive, reason).catch(() => {});
  }, includeArchive ? 1200 : 3000);
  checkpointTimers.set(tabId, { timer, includeArchive: combinedArchive });
}

async function rollingCheckpoint(tabId, includeArchive, reason) {
  if (!nativePort || fullCaptureActive) return;
  const tab = await chrome.tabs.get(tabId);
  if (Boolean(tab.incognito) !== (CONTEXT === "incognito")) return;
  const window = await chrome.windows.get(tab.windowId, { populate: true });
  const requestId = `rolling-${CONTEXT}-${tabId}-${crypto.randomUUID()}`;
  post({
    type: "rolling_begin",
    request_id: requestId,
    context: CONTEXT,
    tab_id: tabId,
    window_id: tab.windowId,
    reason,
    captured_at: new Date().toISOString(),
  });
  const errors = [];
  const command = { request_id: requestId, artifact_prefix: `rolling-${CONTEXT}` };
  const record = await captureTab(
    tab,
    window,
    command,
    { include_mhtml: includeArchive, include_screenshots: includeArchive, include_passwords: false },
    errors,
  );
  let groups = [];
  try {
    groups = (await chrome.tabGroups.query({ windowId: window.id })).map((group) => ({
      id: group.id,
      title: group.title,
      color: group.color,
      collapsed: group.collapsed,
    }));
  } catch (_) {
    // Groups are refreshed by the final full save.
  }
  const manifest = {
    schema: 1,
    context: CONTEXT,
    captured_at: new Date().toISOString(),
    windows: [{
      id: window.id,
      focused: window.focused,
      incognito: window.incognito,
      state: window.state,
      left: window.left,
      top: window.top,
      width: window.width,
      height: window.height,
      groups,
      tabs: [record],
    }],
    cookie_stores: [],
  };
  try {
    await chrome.storage.session.set({ [`rolling-tab-${tabId}`]: { captured_at: manifest.captured_at, record } });
  } catch (_) {
    // Broker persistence is authoritative; session storage is only a RAM hot cache.
  }
  await sendJsonChunks("rolling_manifest", requestId, manifest);
  post({ type: "rolling_result", request_id: requestId, errors });
}

async function handleNativeMessage(message) {
  if (!message || typeof message !== "object") return;
  if (message.type === "hello_ack") return;
  if (message.type === "command" && message.command === "capture") {
    const run = captureQueue.catch(() => {}).then(() => captureSession(message));
    captureQueue = run.catch(() => {});
    await run;
    return;
  }
  if (message.type === "command" && message.command === "ensure_incognito") {
    if (CONTEXT === "regular") {
      const bootstrap = await chrome.windows.create({ url: "about:blank", incognito: true, focused: false });
      if (bootstrap.id !== undefined) bootstrapWindowIds.add(bootstrap.id);
    }
    return;
  }
  if (message.type === "restore_begin") {
    restoreTransfers.set(message.request_id, { command: message, chunks: [] });
    return;
  }
  if (message.type === "restore_manifest_chunk") {
    const transfer = restoreTransfers.get(message.request_id);
    if (!transfer) throw new Error("restore chunk arrived before restore_begin");
    transfer.chunks.push(base64ToBytes(message.data || ""));
    return;
  }
  if (message.type === "restore_commit") {
    const transfer = restoreTransfers.get(message.request_id);
    if (!transfer) throw new Error("restore_commit arrived before restore_begin");
    restoreTransfers.delete(message.request_id);
    const bytes = concatenateBytes(transfer.chunks);
    const manifest = JSON.parse(new TextDecoder().decode(bytes));
    try {
      const result = await restoreSession(manifest, transfer.command);
      post({ type: "restore_result", request_id: message.request_id, ...result });
    } catch (error) {
      post({
        type: "restore_error",
        request_id: message.request_id,
        error: String(error && error.stack ? error.stack : error),
      });
    }
  }
}

async function captureSession(command) {
  fullCaptureActive = true;
  for (const checkpoint of checkpointTimers.values()) clearTimeout(checkpoint.timer);
  checkpointTimers.clear();
  try {
    return await captureSessionNow(command);
  } finally {
    fullCaptureActive = false;
  }
}

async function captureSessionNow(command) {
  const errors = [];
  const windows = await chrome.windows.getAll({
    populate: true,
    windowTypes: CAPTURE_WINDOW_TYPES,
  });
  const options = command.options || {};
  const onlyUrls = new Set(
    Array.isArray(options.only_urls)
      ? options.only_urls.filter((value) => typeof value === "string" && value.length > 0)
      : [],
  );
  const visibleWindows = [];
  for (const window of windows) {
    if (Boolean(window.incognito) !== (CONTEXT === "incognito")) continue;
    const tabs = (window.tabs || []).filter(
      (tab) => onlyUrls.size === 0 || onlyUrls.has(tab.url || tab.pendingUrl || "about:blank"),
    );
    if (tabs.length) visibleWindows.push({ ...window, tabs });
  }
  const manifest = {
    schema: 1,
    context: CONTEXT,
    captured_at: new Date().toISOString(),
    windows: [],
    cookie_stores: [],
  };
  for (const window of visibleWindows) {
    const windowRecord = {
      id: window.id,
      focused: window.focused,
      incognito: window.incognito,
      always_on_top: window.alwaysOnTop,
      state: window.state,
      type: window.type,
      left: window.left,
      top: window.top,
      width: window.width,
      height: window.height,
      tabs: [],
      groups: [],
    };
    try {
      const groups = await chrome.tabGroups.query({ windowId: window.id });
      windowRecord.groups = groups.map((group) => ({
        id: group.id,
        title: group.title,
        color: group.color,
        collapsed: group.collapsed,
      }));
    } catch (error) {
      errors.push(`window ${window.id} groups: ${error}`);
    }
    for (const tab of window.tabs || []) {
      const tabRecord = await captureTab(tab, window, command, options, errors);
      windowRecord.tabs.push(tabRecord);
    }
    manifest.windows.push(windowRecord);
  }

  try {
    manifest.cookie_stores = await captureCookies(visibleWindows, onlyUrls);
  } catch (error) {
    errors.push(`cookies: ${error}`);
  }

  await sendJsonChunks("capture_manifest", command.request_id, manifest);
  post({ type: "capture_result", request_id: command.request_id, errors });
}

async function captureTab(tab, window, command, options, errors) {
  let archiveTimedOut = false;
  const record = {
    id: tab.id,
    window_id: tab.windowId,
    index: tab.index,
    url: tab.url || tab.pendingUrl || "about:blank",
    pending_url: tab.pendingUrl,
    title: tab.title,
    active: tab.active,
    highlighted: tab.highlighted,
    pinned: tab.pinned,
    audible: tab.audible,
    muted: Boolean(tab.mutedInfo && tab.mutedInfo.muted),
    auto_discardable: tab.autoDiscardable,
    discarded: tab.discarded,
    group_id: tab.groupId,
    opener_tab_id: tab.openerTabId,
    fav_icon_url: tab.favIconUrl,
    frames: [],
  };
  try {
    record.zoom = await chrome.tabs.getZoom(tab.id);
  } catch (_) {
    record.zoom = 1;
  }
  try {
    const results = await chrome.scripting.executeScript({
      target: { tabId: tab.id, allFrames: true },
      func: collectPageState,
      args: [Boolean(options.include_passwords)],
    });
    record.frames = results.map((result) => ({
      frame_id: result.frameId,
      document_id: result.documentId,
      ...(result.result || {}),
    }));
  } catch (error) {
    errors.push(`tab ${tab.id} content: ${error}`);
  }

  try {
    const results = await chrome.scripting.executeScript({
      target: { tabId: tab.id, frameIds: [0] },
      world: "MAIN",
      func: collectEphemeralState,
    });
    const ephemeral = results[0] && results[0].result;
    if (ephemeral && ephemeral.kind) {
      record.ephemeral_state = ephemeral;
      record.archive_preferred = true;
    }
  } catch (error) {
    // Most pages are not ephemeral and need no main-world inspection result.
    // A restricted/internal page may reject MAIN-world injection harmlessly.
  }

  if (options.include_mhtml !== false) {
    const path = `${command.artifact_prefix}/window-${window.id}/tab-${tab.id}.mhtml`;
    const archiveToken = crypto.randomUUID();
    let archivePatched = false;
    try {
      await chrome.scripting.executeScript({
        target: { tabId: tab.id, allFrames: true },
        func: materializeFormsForArchive,
        args: ["patch", archiveToken, Boolean(options.include_passwords)],
      });
      archivePatched = true;
      const archive = await queuedSaveAsMHTMLChunks(tab.id);
      await sendMaterializedArtifact(command.request_id, path, "multipart/related", archive);
      record.mhtml_artifact = path;
    } catch (error) {
      archiveTimedOut = String(error).includes("pageCapture timed out");
      errors.push(`tab ${tab.id} MHTML: ${error}`);
    } finally {
      if (archivePatched) {
        try {
          const rollback = chrome.scripting.executeScript({
            target: { tabId: tab.id, allFrames: true },
            func: materializeFormsForArchive,
            args: ["restore", archiveToken, Boolean(options.include_passwords)],
          });
          if (archiveTimedOut) void rollback.catch(() => {});
          else await rollback;
        } catch (error) {
          errors.push(`tab ${tab.id} MHTML DOM rollback: ${error}`);
        }
      }
    }
  }

  if (
    options.include_screenshots !== false
    && tab.active
    && window.focused
    && !archiveTimedOut
  ) {
    const path = `${command.artifact_prefix}/window-${window.id}/tab-${tab.id}.png`;
    try {
      const dataUrl = await withDeadline(
        chrome.tabs.captureVisibleTab(window.id, { format: "png" }),
        8000,
        "captureVisibleTab",
      );
      await sendDataUrlArtifact(command.request_id, path, "image/png", dataUrl);
      record.screenshot_artifact = path;
    } catch (error) {
      errors.push(`tab ${tab.id} screenshot: ${error}`);
    }
  }
  return record;
}

function withDeadline(promise, milliseconds, label) {
  return new Promise((resolve, reject) => {
    let done = false;
    const timer = setTimeout(() => {
      if (done) return;
      done = true;
      reject(new Error(`${label} timed out after ${milliseconds}ms`));
    }, milliseconds);
    Promise.resolve(promise).then(
      (value) => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        resolve(value);
      },
      (error) => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        reject(error);
      },
    );
  });
}

function queuedSaveAsMHTMLChunks(tabId) {
  const run = archiveQueue.catch(() => {}).then(() => saveAsMHTMLChunks(tabId));
  archiveQueue = run.catch(() => {});
  return run;
}

function saveAsMHTMLChunks(tabId) {
  return new Promise((resolve, reject) => {
    let settled = false;
    const timer = setTimeout(() => {
      if (settled) return;
      settled = true;
      reject(new Error(`pageCapture timed out after ${MHTML_CAPTURE_TIMEOUT_MS}ms`));
    }, MHTML_CAPTURE_TIMEOUT_MS);
    chrome.pageCapture.saveAsMHTML({ tabId }, (blob) => {
      if (settled) return;
      const error = chrome.runtime.lastError;
      if (error) {
        settled = true;
        clearTimeout(timer);
        reject(new Error(error.message));
      }
      else if (!blob) {
        settled = true;
        clearTimeout(timer);
        reject(new Error("pageCapture returned no MHTML blob"));
      }
      else {
        // Chrome may back this Blob with a temporary file whose lifetime ends
        // when the callback returns. Start every read *inside* the callback;
        // reading blob.slice() later intermittently throws NotFoundError.
        const reads = [];
        for (let offset = 0; offset < blob.size; offset += BYTE_CHUNK) {
          reads.push(blob.slice(offset, offset + BYTE_CHUNK).arrayBuffer());
        }
        Promise.all(reads).then(
          (buffers) => {
            if (settled) return;
            settled = true;
            clearTimeout(timer);
            resolve({ size: blob.size, chunks: buffers.map((buffer) => new Uint8Array(buffer)) });
          },
          (reason) => {
            if (settled) return;
            settled = true;
            clearTimeout(timer);
            reject(reason);
          },
        );
      }
    });
  });
}

async function captureCookies(windows, onlyUrls = new Set()) {
  const tabIds = new Set(windows.flatMap((window) => (window.tabs || []).map((tab) => tab.id)));
  const stores = await chrome.cookies.getAllCookieStores();
  const visibleStores = stores.filter((store) => store.tabIds.some((id) => tabIds.has(id)));
  const result = [];
  for (const store of visibleStores) {
    let cookies;
    if (onlyUrls.size) {
      const unique = new Map();
      for (const url of onlyUrls) {
        try {
          for (const cookie of await chrome.cookies.getAll({ storeId: store.id, url })) {
            unique.set(`${cookie.domain}\n${cookie.path}\n${cookie.name}`, cookie);
          }
        } catch (_) {
          // Invalid/internal URLs simply have no scoped cookies.
        }
      }
      cookies = [...unique.values()];
    } else {
      cookies = await chrome.cookies.getAll({ storeId: store.id });
    }
    result.push({
      source_store_id: store.id,
      cookies: cookies.map((cookie) => ({
        name: cookie.name,
        value: cookie.value,
        domain: cookie.domain,
        host_only: cookie.hostOnly,
        path: cookie.path,
        secure: cookie.secure,
        http_only: cookie.httpOnly,
        session: cookie.session,
        expiration_date: cookie.expirationDate,
        same_site: cookie.sameSite,
        partition_key: cookie.partitionKey,
      })),
    });
  }
  return result;
}

async function sendBlobArtifact(requestId, path, mime, blob) {
  post({ type: "artifact_begin", request_id: requestId, path, mime, size: blob.size });
  let sequence = 0;
  for (let offset = 0; offset < blob.size; offset += BYTE_CHUNK) {
    const bytes = new Uint8Array(await blob.slice(offset, offset + BYTE_CHUNK).arrayBuffer());
    post({
      type: "artifact_chunk",
      request_id: requestId,
      path,
      seq: sequence++,
      data: bytesToBase64(bytes),
    });
  }
  post({ type: "artifact_end", request_id: requestId, path, chunks: sequence });
}

async function sendMaterializedArtifact(requestId, path, mime, archive) {
  post({ type: "artifact_begin", request_id: requestId, path, mime, size: archive.size });
  for (let sequence = 0; sequence < archive.chunks.length; sequence += 1) {
    post({
      type: "artifact_chunk",
      request_id: requestId,
      path,
      seq: sequence,
      data: bytesToBase64(archive.chunks[sequence]),
    });
  }
  post({ type: "artifact_end", request_id: requestId, path, chunks: archive.chunks.length });
}

async function sendDataUrlArtifact(requestId, path, mime, dataUrl) {
  const marker = dataUrl.indexOf(",");
  const raw = base64ToBytes(marker >= 0 ? dataUrl.slice(marker + 1) : dataUrl);
  post({ type: "artifact_begin", request_id: requestId, path, mime, size: raw.length });
  let sequence = 0;
  for (let offset = 0; offset < raw.length; offset += BYTE_CHUNK) {
    post({
      type: "artifact_chunk",
      request_id: requestId,
      path,
      seq: sequence++,
      data: bytesToBase64(raw.slice(offset, offset + BYTE_CHUNK)),
    });
  }
  post({ type: "artifact_end", request_id: requestId, path, chunks: sequence });
}

async function sendJsonChunks(type, requestId, value) {
  const bytes = new TextEncoder().encode(JSON.stringify(value));
  post({ type: `${type}_begin`, request_id: requestId, size: bytes.length });
  let sequence = 0;
  for (let offset = 0; offset < bytes.length; offset += BYTE_CHUNK) {
    post({
      type: `${type}_chunk`,
      request_id: requestId,
      seq: sequence++,
      data: bytesToBase64(bytes.slice(offset, offset + BYTE_CHUNK)),
    });
  }
  post({ type: `${type}_end`, request_id: requestId, chunks: sequence });
}

function bytesToBase64(bytes) {
  let binary = "";
  const stride = 0x8000;
  for (let offset = 0; offset < bytes.length; offset += stride) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + stride));
  }
  return btoa(binary);
}

function base64ToBytes(value) {
  const binary = atob(value);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
  return bytes;
}

function concatenateBytes(parts) {
  const total = parts.reduce((sum, part) => sum + part.length, 0);
  const result = new Uint8Array(total);
  let offset = 0;
  for (const part of parts) {
    result.set(part, offset);
    offset += part.length;
  }
  return result;
}

// This function is serialized into each accessible frame by chrome.scripting.
function collectPageState(includePasswords) {
  function selectorFor(element) {
    if (!element || element.nodeType !== Node.ELEMENT_NODE) return null;
    const parts = [];
    let current = element;
    while (current && current.nodeType === Node.ELEMENT_NODE && parts.length < 32) {
      let part = current.localName;
      if (!part) break;
      if (current.id) {
        part += `#${CSS.escape(current.id)}`;
        parts.unshift(part);
        break;
      }
      const parent = current.parentElement;
      if (parent) {
        const siblings = Array.from(parent.children).filter((sibling) => sibling.localName === current.localName);
        if (siblings.length > 1) part += `:nth-of-type(${siblings.indexOf(current) + 1})`;
      }
      parts.unshift(part);
      current = parent;
    }
    return parts.join(" > ");
  }

  function storageObject(storage) {
    const result = {};
    try {
      for (let index = 0; index < storage.length; index += 1) {
        const key = storage.key(index);
        if (key !== null) result[key] = storage.getItem(key);
      }
    } catch (_) {
      return { inaccessible: true, values: {} };
    }
    return { inaccessible: false, values: result };
  }

  const fields = [];
  const candidates = document.querySelectorAll("input, textarea, select, [contenteditable=''], [contenteditable='true']");
  for (const element of candidates) {
    const selector = selectorFor(element);
    if (!selector) continue;
    if (element instanceof HTMLInputElement) {
      const isPassword = element.type.toLowerCase() === "password";
      fields.push({
        selector,
        kind: "input",
        input_type: element.type,
        value: isPassword && !includePasswords ? null : element.value,
        redacted: isPassword && !includePasswords,
        checked: element.checked,
        indeterminate: element.indeterminate,
        selection_start: element.selectionStart,
        selection_end: element.selectionEnd,
      });
    } else if (element instanceof HTMLTextAreaElement) {
      fields.push({
        selector,
        kind: "textarea",
        value: element.value,
        selection_start: element.selectionStart,
        selection_end: element.selectionEnd,
      });
    } else if (element instanceof HTMLSelectElement) {
      fields.push({
        selector,
        kind: "select",
        value: element.value,
        selected: Array.from(element.options).map((option) => option.selected),
      });
    } else {
      fields.push({ selector, kind: "contenteditable", html: element.innerHTML });
    }
  }
  let historyState = null;
  try {
    historyState = JSON.parse(JSON.stringify(history.state));
  } catch (_) {
    historyState = null;
  }
  return {
    url: location.href,
    origin: location.origin,
    title: document.title,
    scroll_x: window.scrollX,
    scroll_y: window.scrollY,
    active_selector: selectorFor(document.activeElement),
    fields,
    local_storage: storageObject(localStorage),
    session_storage: storageObject(sessionStorage),
    history_state: historyState,
    media: Array.from(document.querySelectorAll("audio,video")).map((media) => ({
      selector: selectorFor(media),
      current_time: media.currentTime,
      paused: media.paused,
      playback_rate: media.playbackRate,
      volume: media.volume,
      muted: media.muted,
    })),
  };
}

// ChatGPT Temporary Chats deliberately have no durable conversation URL. The
// server-backed thread identifier is kept in page memory (when present), while
// the only reliable universal representation is the rendered transcript. Keep
// a small structured transcript alongside MHTML so the archive is searchable
// and future restore strategies can use any discovered thread identifier.
// This runs in MAIN world to inspect React props without exporting arbitrary
// application state.
function collectEphemeralState() {
  let parsed;
  try {
    parsed = new URL(location.href);
  } catch (_) {
    return null;
  }
  const chatGptHost = parsed.hostname === "chatgpt.com" || parsed.hostname.endsWith(".chatgpt.com");
  const markedFixture = Boolean(document.querySelector("[data-wifi-popup-ephemeral-chat]"));
  if (!(chatGptHost && parsed.searchParams.get("temporary-chat") === "true") && !markedFixture) {
    return null;
  }

  const turns = [];
  const messageIds = new Set();
  const seen = new Set();
  const roleElements = [...document.querySelectorAll("[data-message-author-role]")];
  const candidates = roleElements.length
    ? roleElements
    : [...document.querySelectorAll("[data-turn]")];
  for (const element of candidates) {
    const role = element.getAttribute("data-message-author-role") || element.getAttribute("data-turn");
    if (!role || !["user", "assistant", "system", "tool"].includes(role)) continue;
    const messageId = element.getAttribute("data-message-id")
      || element.getAttribute("data-turn-id")
      || element.closest("[data-turn-id]")?.getAttribute("data-turn-id")
      || null;
    const text = (element.innerText || element.textContent || "").trim();
    if (!text) continue;
    const key = messageId || `${role}\n${text}`;
    if (seen.has(key)) continue;
    seen.add(key);
    if (messageId) messageIds.add(messageId);
    turns.push({ role, message_id: messageId, text });
  }

  const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
  const discovered = new Map();
  const remember = (value, source) => {
    if (typeof value !== "string" || !uuid.test(value) || messageIds.has(value)) return;
    if (!discovered.has(value)) discovered.set(value, source);
  };
  const visited = new WeakSet();
  let inspected = 0;
  const scan = (value, path, depth) => {
    if (depth > 7 || inspected > 10000 || value === null || value === undefined) return;
    if (typeof value === "string") {
      if (/(conversation|thread|chat)[_.-]?(id)?/i.test(path)) remember(value, path);
      return;
    }
    if (typeof value !== "object" && typeof value !== "function") return;
    if (visited.has(value)) return;
    visited.add(value);
    inspected += 1;
    let keys;
    try {
      keys = Object.keys(value).slice(0, 120);
    } catch (_) {
      return;
    }
    for (const key of keys) {
      let child;
      try {
        child = value[key];
      } catch (_) {
        continue;
      }
      scan(child, `${path}.${key}`, depth + 1);
    }
  };

  try { scan(history.state, "history.state", 0); } catch (_) { /* no serializable history */ }
  for (const element of candidates.slice(0, 20)) {
    let current = element;
    for (let level = 0; current && level < 4; level += 1, current = current.parentElement) {
      for (const key of Object.getOwnPropertyNames(current)) {
        if (key.startsWith("__reactProps$") || key.startsWith("__reactFiber$")) {
          try { scan(current[key], `dom.${key}`, 0); } catch (_) { /* inaccessible prop */ }
        }
      }
    }
  }
  try {
    for (const entry of performance.getEntriesByType("resource")) {
      const resource = new URL(entry.name);
      if (!/(conversation|thread|chat)/i.test(resource.pathname)) continue;
      for (const match of resource.href.matchAll(/[0-9a-f]{8}-[0-9a-f-]{27,}/ig)) {
        remember(match[0], `resource:${resource.pathname}`);
      }
    }
  } catch (_) {
    // Performance entries may be hidden by the application/browser policy.
  }

  return {
    schema: 1,
    kind: chatGptHost ? "chatgpt-temporary" : "temporary-chat-fixture",
    captured_url: location.href,
    captured_title: document.title,
    turns,
    conversation_id_candidates: [...discovered].map(([id, source]) => ({ id, source })),
  };
}

// MHTML is an HTML serialization, while user edits usually live only in DOM
// properties.  Mirror those properties into attributes/text just for the
// pageCapture transaction, and then put the live page back byte-for-byte.
function materializeFormsForArchive(mode, token, includePasswords) {
  const slot = "__wifiPopupArchiveTransactions";
  if (!globalThis[slot]) globalThis[slot] = new Map();
  const transactions = globalThis[slot];
  if (mode === "restore") {
    const changes = transactions.get(token) || [];
    for (let index = changes.length - 1; index >= 0; index -= 1) {
      const change = changes[index];
      const element = change.element;
      if (!element || !element.isConnected) continue;
      if (change.kind === "input") {
        if (change.hadValue) element.setAttribute("value", change.valueAttribute);
        else element.removeAttribute("value");
        if (change.hadChecked) element.setAttribute("checked", change.checkedAttribute);
        else element.removeAttribute("checked");
        if (change.hadIndeterminate) element.setAttribute("data-wifi-popup-indeterminate", change.indeterminateAttribute);
        else element.removeAttribute("data-wifi-popup-indeterminate");
        element.value = change.propertyValue;
        element.checked = change.propertyChecked;
        element.indeterminate = change.propertyIndeterminate;
      } else if (change.kind === "textarea") {
        element.textContent = change.textContent;
        element.value = change.propertyValue;
      } else if (change.kind === "select") {
        Array.from(element.options).forEach((option, optionIndex) => {
          const original = change.options[optionIndex];
          if (!original) return;
          if (original.hadSelected) option.setAttribute("selected", original.selectedAttribute);
          else option.removeAttribute("selected");
          option.selected = original.propertySelected;
        });
      }
    }
    transactions.delete(token);
    return { restored: changes.length };
  }

  const changes = [];
  for (const element of document.querySelectorAll("input,textarea,select")) {
    if (element instanceof HTMLInputElement) {
      const isPassword = element.type.toLowerCase() === "password";
      const change = {
        kind: "input",
        element,
        hadValue: element.hasAttribute("value"),
        valueAttribute: element.getAttribute("value"),
        hadChecked: element.hasAttribute("checked"),
        checkedAttribute: element.getAttribute("checked"),
        hadIndeterminate: element.hasAttribute("data-wifi-popup-indeterminate"),
        indeterminateAttribute: element.getAttribute("data-wifi-popup-indeterminate"),
        propertyValue: element.value,
        propertyChecked: element.checked,
        propertyIndeterminate: element.indeterminate,
      };
      changes.push(change);
      if (isPassword && !includePasswords) {
        element.value = "";
        element.setAttribute("value", "");
      } else {
        element.setAttribute("value", element.value);
      }
      if (element.checked) element.setAttribute("checked", "");
      else element.removeAttribute("checked");
      if (element.indeterminate) element.setAttribute("data-wifi-popup-indeterminate", "true");
      else element.removeAttribute("data-wifi-popup-indeterminate");
    } else if (element instanceof HTMLTextAreaElement) {
      changes.push({
        kind: "textarea",
        element,
        textContent: element.textContent,
        propertyValue: element.value,
      });
      element.textContent = element.value;
    } else if (element instanceof HTMLSelectElement) {
      changes.push({
        kind: "select",
        element,
        options: Array.from(element.options).map((option) => ({
          hadSelected: option.hasAttribute("selected"),
          selectedAttribute: option.getAttribute("selected"),
          propertySelected: option.selected,
        })),
      });
      for (const option of element.options) {
        if (option.selected) option.setAttribute("selected", "");
        else option.removeAttribute("selected");
      }
    }
  }
  transactions.set(token, changes);
  return { patched: changes.length };
}

async function restoreSession(manifest, command) {
  const errors = [];
  const created = [];
  const reusableWindows = [];
  let ephemeralArchives = 0;
  if (!command.duplicate) {
    const existing = await chrome.windows.getAll({ populate: true, windowTypes: ["normal"] });
    for (const candidate of existing) {
      const tabs = candidate.tabs || [];
      const url = tabs.length === 1 ? (tabs[0].url || tabs[0].pendingUrl || "") : "";
      if (
        Boolean(candidate.incognito) === (CONTEXT === "incognito")
        && tabs.length === 1
        && (url === "about:blank" || url.startsWith("chrome://newtab"))
      ) {
        reusableWindows.push(candidate);
      }
    }
  }
  for (const savedWindow of manifest.windows || []) {
    try {
      const createOptions = {
        url: "about:blank",
        incognito: CONTEXT === "incognito",
        focused: false,
        // Chrome cannot create a new `app` window through this API, but a
        // popup preserves the standalone/no-tab-strip shape and its saved URL.
        type: ["popup", "panel", "app"].includes(savedWindow.type)
          ? "popup"
          : "normal",
      };
      if (savedWindow.state === "normal") {
        for (const key of ["left", "top", "width", "height"]) {
          if (Number.isFinite(savedWindow[key])) createOptions[key] = savedWindow[key];
        }
      }
      let window = reusableWindows.shift();
      if (window) {
        bootstrapWindowIds.delete(window.id);
        const geometry = {};
        for (const key of ["left", "top", "width", "height"]) {
          if (Number.isFinite(createOptions[key])) geometry[key] = createOptions[key];
        }
        if (Object.keys(geometry).length) window = await chrome.windows.update(window.id, geometry);
      } else {
        window = await chrome.windows.create(createOptions);
      }
      created.push({ saved: savedWindow, window, tabs: [] });
    } catch (error) {
      errors.push(`create window: ${error}`);
    }
  }

  const storeId = await cookieStoreForCreatedWindows(created);
  if (storeId) await restoreCookies(manifest.cookie_stores || [], storeId, errors);

  for (const entry of created) {
    const blank = (await chrome.tabs.query({ windowId: entry.window.id }))[0];
    const savedTabs = entry.saved.tabs || [];
    for (let index = 0; index < savedTabs.length; index += 1) {
      const savedTab = savedTabs[index];
      const archivePreferred = Boolean(
        savedTab.offline_url
        && (
          command.offline === "always"
          || (command.offline === "fallback" && savedTab.archive_preferred)
        )
      );
      if (archivePreferred && savedTab.archive_preferred) ephemeralArchives += 1;
      const desiredUrl = archivePreferred
        ? savedTab.offline_url
        : savedTab.url || savedTab.pending_url || "about:blank";
      try {
        let tab;
        if (index === 0 && blank) {
          tab = await chrome.tabs.update(blank.id, { url: desiredUrl, pinned: Boolean(savedTab.pinned) });
        } else {
          tab = await chrome.tabs.create({
            windowId: entry.window.id,
            url: desiredUrl,
            active: false,
            pinned: Boolean(savedTab.pinned),
            index,
          });
        }
        entry.tabs.push({ saved: savedTab, tab, archivePreferred });
        await waitForTab(tab.id, 20000);
        if (!archivePreferred) {
          let liveSucceeded = true;
          try {
            const storageResults = await chrome.scripting.executeScript({
              target: { tabId: tab.id, allFrames: true },
              func: restoreFrameState,
              args: [savedTab.frames || [], "storage"],
            });
            const changed = storageResults.some((result) => result.result && result.result.storage_changed);
            if (changed && command.reload_after_storage !== false) {
              await chrome.tabs.reload(tab.id);
              await waitForTab(tab.id, 20000);
            }
            await chrome.scripting.executeScript({
              target: { tabId: tab.id, allFrames: true },
              func: restoreFrameState,
              args: [savedTab.frames || [], "content"],
            });
          } catch (error) {
            liveSucceeded = false;
            errors.push(`tab ${savedTab.title || savedTab.url} live state: ${error}`);
          }
          if (!liveSucceeded && command.offline === "fallback" && savedTab.offline_url) {
            await chrome.tabs.update(tab.id, { url: savedTab.offline_url });
            await waitForTab(tab.id, 20000);
          }
        }
        if (Number.isFinite(savedTab.zoom) && savedTab.zoom > 0) {
          try { await chrome.tabs.setZoom(tab.id, savedTab.zoom); } catch (_) { /* origin may forbid zoom */ }
        }
        if (savedTab.muted) await chrome.tabs.update(tab.id, { muted: true });
      } catch (error) {
        errors.push(`restore tab ${savedTab.title || savedTab.url}: ${error}`);
      }
    }
    await restoreGroups(entry, errors);
    const active = entry.tabs.find((item) => item.saved.active) || entry.tabs[0];
    if (active) {
      try {
        await chrome.tabs.update(active.tab.id, { active: true });
        // Some Chromium compositors reset a background tab's scroll offset on
        // first activation. Reapply the visible-state phase after activation.
        if (!active.archivePreferred) {
          await chrome.scripting.executeScript({
            target: { tabId: active.tab.id, allFrames: true },
            func: restoreFrameState,
            args: [active.saved.frames || [], "content"],
          });
        }
      } catch (_) { /* window may have closed or be an internal/offline page */ }
    }
    try {
      const state = ["normal", "minimized", "maximized", "fullscreen"].includes(entry.saved.state)
        ? entry.saved.state
        : "normal";
      await chrome.windows.update(entry.window.id, { state, focused: Boolean(entry.saved.focused) });
    } catch (error) {
      errors.push(`window geometry/state: ${error}`);
    }
  }
  if (!command.duplicate) {
    for (const windowId of [...bootstrapWindowIds]) {
      try {
        const tabs = await chrome.tabs.query({ windowId });
        const url = tabs.length === 1 ? (tabs[0].url || tabs[0].pendingUrl || "") : "";
        if (tabs.length === 1 && (url === "about:blank" || url.startsWith("chrome://newtab"))) {
          await chrome.windows.remove(windowId);
        }
      } catch (_) {
        // It was already closed or acquired real content; never close blindly.
      }
      bootstrapWindowIds.delete(windowId);
    }
  }
  return {
    windows: created.length,
    tabs: created.reduce((sum, entry) => sum + entry.tabs.length, 0),
    errors,
    duplicate: Boolean(command.duplicate),
    ephemeral_archives: ephemeralArchives,
  };
}

async function cookieStoreForCreatedWindows(created) {
  const tabIds = new Set();
  for (const entry of created) {
    for (const tab of await chrome.tabs.query({ windowId: entry.window.id })) tabIds.add(tab.id);
  }
  const stores = await chrome.cookies.getAllCookieStores();
  const match = stores.find((store) => store.tabIds.some((id) => tabIds.has(id)));
  return match ? match.id : null;
}

async function restoreCookies(stores, storeId, errors) {
  for (const store of stores) {
    for (const cookie of store.cookies || []) {
      try {
        const host = String(cookie.domain || "").replace(/^\./, "");
        if (!host) continue;
        const details = {
          url: `${cookie.secure ? "https" : "http"}://${host}${cookie.path || "/"}`,
          name: cookie.name,
          value: cookie.value,
          path: cookie.path || "/",
          secure: Boolean(cookie.secure),
          httpOnly: Boolean(cookie.http_only),
          storeId,
        };
        if (!cookie.host_only) details.domain = cookie.domain;
        if (!cookie.session && Number.isFinite(cookie.expiration_date)) details.expirationDate = cookie.expiration_date;
        if (["no_restriction", "lax", "strict", "unspecified"].includes(cookie.same_site)) {
          details.sameSite = cookie.same_site;
        }
        if (cookie.partition_key) details.partitionKey = cookie.partition_key;
        await chrome.cookies.set(details);
      } catch (error) {
        errors.push(`cookie ${cookie.domain}/${cookie.name}: ${error}`);
      }
    }
  }
}

async function restoreGroups(entry, errors) {
  for (const group of entry.saved.groups || []) {
    const tabIds = entry.tabs.filter((item) => item.saved.group_id === group.id).map((item) => item.tab.id);
    if (!tabIds.length) continue;
    try {
      const groupId = await chrome.tabs.group({ tabIds, createProperties: { windowId: entry.window.id } });
      await chrome.tabGroups.update(groupId, {
        title: group.title || "",
        color: group.color || "grey",
        collapsed: Boolean(group.collapsed),
      });
    } catch (error) {
      errors.push(`tab group ${group.title || group.id}: ${error}`);
    }
  }
}

async function waitForTab(tabId, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const tab = await chrome.tabs.get(tabId);
      if (tab.status === "complete") return tab;
    } catch (error) {
      throw new Error(`tab disappeared while loading: ${error}`);
    }
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error(`tab ${tabId} did not finish loading within ${timeoutMs}ms`);
}

// This function is serialized into each restored frame by chrome.scripting.
async function restoreFrameState(frameStates, phase) {
  const state = frameStates.find((item) => item.url === location.href)
    || frameStates.find((item) => item.origin === location.origin)
    || (frameStates.length === 1 ? frameStates[0] : null);
  if (!state) return { matched: false, storage_changed: false };

  function applyStorage(storage, saved) {
    if (!saved || saved.inaccessible || !saved.values) return false;
    let changed = false;
    for (const [key, value] of Object.entries(saved.values)) {
      if (storage.getItem(key) !== value) {
        storage.setItem(key, value);
        changed = true;
      }
    }
    return changed;
  }

  if (phase === "storage") {
    let changed = false;
    try { changed = applyStorage(localStorage, state.local_storage) || changed; } catch (_) { /* opaque origin */ }
    try { changed = applyStorage(sessionStorage, state.session_storage) || changed; } catch (_) { /* opaque origin */ }
    return { matched: true, storage_changed: changed };
  }

  function setNativeValue(element, value) {
    const prototype = element instanceof HTMLTextAreaElement
      ? HTMLTextAreaElement.prototype
      : HTMLInputElement.prototype;
    const descriptor = Object.getOwnPropertyDescriptor(prototype, "value");
    if (descriptor && descriptor.set) descriptor.set.call(element, value);
    else element.value = value;
  }

  for (const field of state.fields || []) {
    let element;
    try { element = document.querySelector(field.selector); } catch (_) { continue; }
    if (!element) continue;
    if (field.kind === "input" && element instanceof HTMLInputElement) {
      if (!field.redacted && field.value !== null) setNativeValue(element, field.value);
      element.checked = Boolean(field.checked);
      element.indeterminate = Boolean(field.indeterminate);
      if (field.selection_start !== null && field.selection_start !== undefined) {
        try { element.setSelectionRange(field.selection_start, field.selection_end); } catch (_) { /* non-text input */ }
      }
    } else if (field.kind === "textarea" && element instanceof HTMLTextAreaElement) {
      setNativeValue(element, field.value || "");
      try { element.setSelectionRange(field.selection_start, field.selection_end); } catch (_) { /* ignored */ }
    } else if (field.kind === "select" && element instanceof HTMLSelectElement) {
      if (Array.isArray(field.selected)) {
        Array.from(element.options).forEach((option, index) => { option.selected = Boolean(field.selected[index]); });
      } else {
        element.value = field.value;
      }
    } else if (field.kind === "contenteditable" && element.isContentEditable) {
      element.innerHTML = field.html || "";
    }
    element.dispatchEvent(new Event("input", { bubbles: true, composed: true }));
    element.dispatchEvent(new Event("change", { bubbles: true, composed: true }));
  }

  for (const savedMedia of state.media || []) {
    let media;
    try { media = document.querySelector(savedMedia.selector); } catch (_) { continue; }
    if (!(media instanceof HTMLMediaElement)) continue;
    try { media.currentTime = savedMedia.current_time || 0; } catch (_) { /* stream may not seek */ }
    media.playbackRate = savedMedia.playback_rate || 1;
    media.volume = Number.isFinite(savedMedia.volume) ? savedMedia.volume : 1;
    media.muted = Boolean(savedMedia.muted);
    if (!savedMedia.paused) void media.play().catch(() => {});
  }
  window.scrollTo(state.scroll_x || 0, state.scroll_y || 0);
  // requestAnimationFrame can be suspended indefinitely in a background tab,
  // which would deadlock the whole restore. Use bounded, unawaited timers; the
  // active tab is synchronously reapplied by the service worker too.
  // Browser windows can be tiled/resized by Sway just after the adapter
  // returns. A resize may apply scroll anchoring and perturb the offset, so
  // reassert it through the bounded startup-layout window.
  for (const delay of [100, 750, 2000]) {
    setTimeout(() => window.scrollTo(state.scroll_x || 0, state.scroll_y || 0), delay);
  }
  if (state.active_selector) {
    try {
      const active = document.querySelector(state.active_selector);
      if (active) active.focus({ preventScroll: true });
    } catch (_) { /* invalidated selector */ }
  }
  return { matched: true, storage_changed: false };
}
