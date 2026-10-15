(() => {
  "use strict";

  const state = {
    catalog: null,
    active: null,
    socket: null,
    terminal: null,
    fit: null,
    keyboard: null,
    repositories: null,
    reconnectAttempt: 0,
    reconnectTimer: null,
    intentionalClose: false,
    isComposing: false,
    snap: true,
    rawSwipe: "",
    touchPoints: new Map(),
    pinch: null,
    drag: null,
    tap: null,
    pendingCtrl: false,
    terminalFontSize: null,
    completionTimer: null,
    completionAnalysis: null,
    commandsLoadedFor: null,
    pendingTerminalInput: null,
  };
  // Escape sequences sent by the toolbar keys that sit above the phone keyboard.
  const TERMINAL_SEQUENCES = {
    escape: "\x1b", tab: "\t",
    left: "\x1b[D", right: "\x1b[C", up: "\x1b[A", down: "\x1b[B",
  };
  const deviceId = localStorage.cockpitDeviceId ||= crypto.randomUUID();
  const deviceLabel = localStorage.cockpitDeviceLabel ||= browserLabel();
  const decoder = new TextDecoder();
  const encoder = new TextEncoder();
  const $ = selector => document.querySelector(selector);

  document.addEventListener("DOMContentLoaded", initialize);

  async function initialize() {
    bindNavigation();
    bindActions();
    bindViewport();
    await initializeTerminal();
    initializeKeyboards();
    listenForNotifications();
    await Promise.all([refreshCatalog(), refreshNotifications()]);
    setInterval(() => refreshCatalog(true), 15000);
  }

  function bindNavigation() {
    document.querySelectorAll(".bottom-nav button").forEach(button => button.addEventListener("click", () => showPage(button.dataset.page)));
  }

  function showPage(name) {
    document.querySelectorAll(".page").forEach(page => page.classList.toggle("active", page.id === `${name}-page`));
    document.querySelectorAll(".bottom-nav button").forEach(button => button.classList.toggle("active", button.dataset.page === name));
    document.body.classList.toggle("terminal-active", name === "terminal");
    if (name !== "terminal") { renderCompletion([], null); if (state.active) closeTerminal(true); }
  }

  function bindActions() {
    $("#refresh").addEventListener("click", () => refreshCatalog());
    $("#terminal-back").addEventListener("click", leaveTerminal);
    $("#terminal-reconnect").addEventListener("click", () => connectTerminal(true));
    $("#terminal-keyboard").addEventListener("click", toggleTerminalTools);
    $("#open-host-terminal").addEventListener("click", openHostTerminal);
    $("#show-create").addEventListener("click", async () => {
      $("#create-dialog").showModal();
      await refreshRepositories();
    });
    $("#repository-list").addEventListener("change", syncNameRequirement);
    $("#folder-path").addEventListener("input", syncNameRequirement);
    $("#create-form").addEventListener("submit", async event => {
      if (event.submitter?.value !== "create") return;
      event.preventDefault();
      const form = event.currentTarget;
      const values = Object.fromEntries(new FormData(form));
      values.repositories = [...form.querySelectorAll('input[name="repository"]:checked')].map(input => input.value);
      delete values.repository;
      const created = await mutate("/api/sandboxes", values, "Creating sandbox…");
      if (created) {
        $("#create-dialog").close();
        form.reset();
        syncNameRequirement();
      }
    });
    $("#dismiss-operation-error").addEventListener("click", clearOperationError);
    $("#enable-notifications").addEventListener("click", async () => {
      if (!("Notification" in window)) return toast("Browser notifications are unavailable.", true);
      const permission = await Notification.requestPermission();
      toast(permission === "granted" ? "Browser alerts enabled." : "Alerts were not enabled.", permission !== "granted");
    });
    $("#paste-key").addEventListener("click", async () => {
      try { sendTerminal(await navigator.clipboard.readText()); focusTerminal(); }
      catch { toast("Clipboard permission was denied.", true); }
    });
    $("#copy-key").addEventListener("click", copyClipboardToPhone);
    $("#ss-key").addEventListener("click", sendScreenshotToClipboard);
    document.querySelectorAll(".key-bar [data-terminal-key]").forEach(button => button.addEventListener("click", () => {
      const key = button.dataset.terminalKey;
      if (key === "control") {
        state.pendingCtrl = !state.pendingCtrl;
        button.classList.toggle("active", state.pendingCtrl);
      } else {
        sendTerminal(TERMINAL_SEQUENCES[key] || "");
      }
      focusTerminal();
    }));
    $("#save-sample").addEventListener("click", saveLabSample);
    window.addEventListener("popstate", () => {
      if ($("#terminal-page").classList.contains("active")) detachTerminal();
    });
  }

  async function initializeTerminal() {
    const footFontSize = 11 * 96 / 72;
    const savedFontSize = Number.parseFloat(localStorage.cockpitTerminalFontSize);
    state.terminalFontSize = Number.isFinite(savedFontSize) ? Math.min(30, Math.max(9, savedFontSize)) : footFontSize;
    await Promise.all([
      document.fonts.load(`${footFontSize}px "Host Foot Mono"`, "MW@#"),
      document.fonts.load('12px "Host Sway UI"', "Sandbox Cockpit"),
    ]);
    state.terminal = new Terminal({
      cursorBlink: false,
      cursorStyle: "block",
      cursorInactiveStyle: "outline",
      convertEol: false,
      fontFamily: '"Host Foot Mono"',
      fontSize: state.terminalFontSize,
      fontWeight: "400",
      fontWeightBold: "700",
      letterSpacing: 0,
      lineHeight: 1.25,
      scrollback: 5000,
      theme: {
        background: "#1e1e2e", foreground: "#cdd6f4", cursor: "#cdd6f4", cursorAccent: "#1e1e2e",
        selectionBackground: "#cdd6f4", selectionForeground: "#1e1e2e",
        black: "#1e1e2e", red: "#f38ba8", green: "#a6e3a1", yellow: "#f9e2af",
        blue: "#89b4fa", magenta: "#f5c2e7", cyan: "#94e2d5", white: "#bac2de",
        brightBlack: "#616161", brightRed: "#ff4d51", brightGreen: "#35d450", brightYellow: "#e9e836",
        brightBlue: "#5dc5f8", brightMagenta: "#feabf2", brightCyan: "#24dfc4", brightWhite: "#ffffff",
      },
    });
    state.fit = new FitAddon.FitAddon();
    state.terminal.loadAddon(state.fit);
    state.terminal.open($("#terminal"));
    state.terminal.onData(handleTerminalData);
    state.terminal.onResize(size => sendControl({ type: "resize", rows: size.rows, columns: size.cols }));
    new ResizeObserver(() => {
      if ($("#terminal-page").classList.contains("active")) state.fit.fit();
    }).observe($("#terminal"));
    // Type with the phone's own keyboard (via xterm's textarea), with the
    // assistive features turned off so it behaves like a terminal input.
    const nativeInput = $("#terminal .xterm-helper-textarea");
    nativeInput.inputMode = "text";
    nativeInput.autocomplete = "off";
    nativeInput.setAttribute("autocorrect", "off");
    nativeInput.autocapitalize = "none";
    nativeInput.spellcheck = false;
    nativeInput.setAttribute("enterkeyhint", "enter");
    bindNativeTerminalInput(nativeInput);
    bindTerminalGestures();
    bindCompletion();
  }

  // Touch handling: a stationary tap must raise the phone keyboard, a one-finger
  // drag scrolls, and two fingers pinch-zoom the font. We deliberately do NOT
  // preventDefault the initial pointerdown — that was suppressing the browser's
  // focus, so the soft keyboard never opened. We only capture the pointer and
  // block default scrolling once a drag/pinch is actually detected.
  const MOVE_THRESHOLD = 10;
  function bindTerminalGestures() {
    const surface = $("#terminal");
    const distance = points => Math.hypot(points[0].x - points[1].x, points[0].y - points[1].y);
    surface.addEventListener("pointerdown", event => {
      if (event.pointerType !== "touch") return;
      state.touchPoints.set(event.pointerId, { x: event.clientX, y: event.clientY });
      if (state.touchPoints.size === 1) {
        state.tap = { id: event.pointerId, x: event.clientX, y: event.clientY, moved: false };
        state.drag = null;
      } else if (state.touchPoints.size === 2) {
        const points = [...state.touchPoints.values()];
        state.pinch = { distance: distance(points), fontSize: state.terminal.options.fontSize };
        state.drag = null;
        state.tap = null;
      }
    });
    surface.addEventListener("pointermove", event => {
      if (!state.touchPoints.has(event.pointerId)) return;
      state.touchPoints.set(event.pointerId, { x: event.clientX, y: event.clientY });
      if (state.touchPoints.size === 2 && state.pinch) {
        event.preventDefault();
        const scale = distance([...state.touchPoints.values()]) / Math.max(state.pinch.distance, 1);
        const next = Math.min(30, Math.max(9, Math.round(state.pinch.fontSize * scale * 2) / 2));
        if (next !== state.terminal.options.fontSize) {
          state.terminalFontSize = next;
          state.terminal.options.fontSize = next;
          localStorage.cockpitTerminalFontSize = String(next);
          requestAnimationFrame(() => state.fit.fit());
        }
        return;
      }
      if (state.touchPoints.size !== 1 || !state.tap || event.pointerId !== state.tap.id) return;
      if (!state.drag && Math.hypot(event.clientX - state.tap.x, event.clientY - state.tap.y) > MOVE_THRESHOLD) {
        // Promote to a scroll drag; capture so we keep the moves and stop native scroll.
        state.tap.moved = true;
        state.drag = { y: event.clientY, remainder: 0 };
        try { surface.setPointerCapture(event.pointerId); } catch { /* capture is best-effort */ }
      }
      if (state.drag) {
        event.preventDefault();
        const movement = event.clientY - state.drag.y;
        state.drag.y = event.clientY;
        state.drag.remainder += movement;
        const lineHeight = state.terminal.options.fontSize * state.terminal.options.lineHeight;
        const lines = Math.trunc(state.drag.remainder / Math.max(lineHeight, 1));
        if (lines) {
          state.terminal.scrollLines(-lines);
          state.drag.remainder -= lines * lineHeight;
        }
      }
    }, { passive: false });
    const release = event => {
      if (!state.touchPoints.has(event.pointerId)) return;
      state.touchPoints.delete(event.pointerId);
      state.pinch = null;
      // A tap that never moved raises the keyboard; the focus() call sits inside
      // this pointerup so it counts as the user gesture Android needs.
      if (state.tap && event.pointerId === state.tap.id && !state.tap.moved) focusTerminal();
      state.tap = null;
      const remaining = [...state.touchPoints.values()][0];
      state.drag = remaining ? { y: remaining.y, remainder: 0 } : null;
    };
    surface.addEventListener("pointerup", release);
    surface.addEventListener("pointercancel", release);
  }

  function focusTerminal() {
    $("#terminal .xterm-helper-textarea")?.focus({ preventScroll: true });
  }

  // Smart bar: after every render, read the current input line straight from the
  // xterm buffer and offer shell/nvim-aware completions above the key toolbar.
  function bindCompletion() {
    state.terminal.onRender(() => scheduleCompletion());
  }

  function scheduleCompletion() {
    clearTimeout(state.completionTimer);
    state.completionTimer = setTimeout(updateCompletion, 40);
  }

  function updateCompletion() {
    if (!window.CockpitComplete || !$("#terminal-page").classList.contains("active")) {
      return renderCompletion([], null);
    }
    const before = readLineBeforeCursor();
    const analysis = CockpitComplete.analyzeLine(before);
    renderCompletion(analysis ? CockpitComplete.suggest(analysis) : [], analysis);
  }

  // Reconstruct the logical input line (wrapped rows included) up to the cursor.
  // xterm stores rendered glyphs with no escape codes, so this mirrors exactly
  // what the shell — or nvim's ':' line — currently shows.
  function readLineBeforeCursor() {
    const buffer = state.terminal?.buffer.active;
    if (!buffer) return null;
    const cursorRow = buffer.baseY + buffer.cursorY;
    let start = cursorRow;
    while (start > 0 && buffer.getLine(start)?.isWrapped) start--;
    let text = "";
    for (let row = start; row < cursorRow; row++) {
      text += buffer.getLine(row)?.translateToString(false) ?? "";
    }
    const cursorLine = buffer.getLine(cursorRow)?.translateToString(false) ?? "";
    return text + cursorLine.slice(0, buffer.cursorX);
  }

  function renderCompletion(suggestions, analysis) {
    const bar = $("#completion-bar");
    if (!bar) return;
    bar.replaceChildren();
    state.completionAnalysis = analysis;
    if (!suggestions.length) {
      bar.classList.add("hidden");
      return;
    }
    bar.classList.remove("hidden");
    for (const suggestion of suggestions) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = suggestion.word;
      button.addEventListener("click", () => applyCompletion(suggestion.word));
      bar.append(button);
    }
    bar.scrollLeft = 0;
  }

  // Insert a tapped completion by typing only the missing suffix when the choice
  // extends what's typed; otherwise erase the partial token and type it whole.
  function applyCompletion(word) {
    const analysis = state.completionAnalysis;
    const token = analysis?.token ?? "";
    if (token && word.startsWith(token)) {
      sendTerminal(word.slice(token.length));
    } else {
      sendTerminal("\x7f".repeat(token.length) + word);
    }
    sendTerminal(" ");
    focusTerminal();
  }

  function commandsBase() {
    return state.active?.kind === "sandbox"
      ? `/api/sandboxes/${encodeURIComponent(state.active.name)}/commands`
      : "/api/host/commands";
  }

  // Fetch the attached session's PATH commands once and fold them into the
  // completion universe, so installed tools are suggested alongside the bundled set.
  async function loadCommands() {
    const key = state.active?.kind === "sandbox" ? `sandbox:${state.active.name}` : "host";
    if (state.commandsLoadedFor === key || !window.CockpitComplete) return;
    try {
      const response = await fetch(commandsBase(), { cache: "no-store" });
      if (!response.ok) return;
      CockpitComplete.mergeCommands((await response.json()).commands || []);
      state.commandsLoadedFor = key;
    } catch { /* bundled commands still cover the common cases */ }
  }

  // Track the on-screen keyboard via the visual viewport so the terminal (and
  // its toolbar) fill exactly the area above it. --app-height feeds .phone-shell.
  function bindViewport() {
    const viewport = window.visualViewport;
    if (!viewport) return;
    const sync = () => {
      document.documentElement.style.setProperty("--app-height", `${Math.round(viewport.height)}px`);
      if ($("#terminal-page").classList.contains("active")) requestAnimationFrame(() => state.fit?.fit());
    };
    viewport.addEventListener("resize", sync);
    viewport.addEventListener("scroll", sync);
    sync();
  }

  // Drive the PTY straight from the textarea's edit events. Android's Gboard
  // composes predictive words and never fires a per-character `input` event, so
  // xterm's own `onData` stays silent until Space/Enter and the shell echoes
  // nothing as you type. We forward every edit — plain keystrokes via
  // `beforeinput`, and each composition step via its own events — so the shell's
  // echo lands live. `handleTerminalData` then drops xterm's word-at-a-time
  // composition flush so nothing is sent twice. Also carries the one-shot Ctrl:
  // after tapping the Ctrl toolbar key the next letter becomes its control code.
  function bindNativeTerminalInput(input) {
    let composed = "";
    input.addEventListener("beforeinput", event => {
      if (state.pendingCtrl && event.inputType === "insertText" && event.data?.length >= 1) {
        event.preventDefault();
        for (const character of event.data) sendTerminal(controlCode(character));
        clearPendingCtrl();
        return;
      }
      if (state.isComposing) return; // composition events own this input
      const bytes = beforeInputBytes(event);
      if (bytes === null) return; // let xterm's onData handle anything unmapped
      event.preventDefault();
      if (bytes) sendTerminal(bytes);
    });
    input.addEventListener("keydown", event => {
      if (state.pendingCtrl && event.key.length === 1) {
        event.preventDefault();
        event.stopPropagation();
        sendTerminal(controlCode(event.key));
        clearPendingCtrl();
      }
    }, true);
    input.addEventListener("compositionstart", () => { state.isComposing = true; composed = ""; });
    input.addEventListener("compositionupdate", event => {
      const next = event.data ?? "";
      sendTerminal(composeDelta(composed, next));
      composed = next;
    });
    input.addEventListener("compositionend", event => {
      sendTerminal(composeDelta(composed, event.data ?? ""));
      composed = "";
      // xterm's own compositionend (registered first) has already fed the whole
      // word to onData; handleTerminalData dropped it because we're still
      // "composing". Clear the flag last so that guard held, and empty the
      // textarea so the committed word doesn't accumulate off-screen.
      state.isComposing = false;
      input.value = "";
    });
  }

  // Map a textarea edit to the bytes a PTY expects. Returns null for edits we do
  // not translate so xterm's normal key handling still applies.
  function beforeInputBytes(event) {
    switch (event.inputType) {
      case "insertText":
      case "insertReplacementText":
      case "insertFromPaste": return event.data ?? "";
      case "insertLineBreak":
      case "insertParagraph": return "\r";
      case "deleteContentBackward": return "\x7f";
      case "deleteWordBackward": return "\x17"; // Ctrl-W
      case "deleteContentForward": return "\x1b[3~";
      default: return null;
    }
  }

  // Turn a composing string transition into keystrokes: backspace whatever the
  // predictive edit removed, then send the new tail.
  function composeDelta(previous, next) {
    let shared = 0;
    const limit = Math.min(previous.length, next.length);
    while (shared < limit && previous[shared] === next[shared]) shared += 1;
    return "\x7f".repeat(previous.length - shared) + next.slice(shared);
  }

  // xterm's onData: everything except the word-at-a-time flush it emits when an
  // IME composition ends, which the composition events above already streamed.
  function handleTerminalData(value) {
    if (state.isComposing) return;
    sendTerminal(value);
  }

  function controlCode(character) {
    const upper = character.toUpperCase();
    return upper >= "A" && upper <= "Z" ? String.fromCharCode(upper.charCodeAt(0) - 64) : character;
  }

  function clearPendingCtrl() {
    state.pendingCtrl = false;
    document.querySelector('.key-bar [data-terminal-key="control"]')?.classList.remove("active");
  }

  function initializeKeyboards() {
    const lab = { predictions: [], raw: "" };
    const labKeyboard = new SwipeKeyboard(
      $("#lab-keyboard"), $("#lab-swipe-trace"), value => $("#lab-output").value += value,
      (words, commands, raw) => {
        const predictions = [...words, ...commands];
        lab.predictions = predictions;
        lab.raw = raw;
        showPredictions($("#lab-predictions"), predictions, raw, candidate => $("#lab-output").value += `${candidate.word} `);
      });
    labKeyboard.setContext([
      { word: "sandbox", source: "sandbox" }, { word: "feature/mobile", source: "branch" },
      { word: "Program.cs", source: "file" }, { word: "COCKPIT_URL", source: "var" },
    ]);
    window.cockpitLab = lab;
    updateLabMetrics();
  }

  async function refreshCatalog(quiet = false) {
    try {
      const response = await fetch("/api/catalog", { cache: "no-store" });
      if (!response.ok) throw new Error(await problem(response));
      state.catalog = await response.json();
      renderCatalog();
      refreshChangeRequests();
      setConnection(true, `${location.protocol === "https:" ? "Tailscale HTTPS" : "Local preview"} connected`);
    } catch (error) {
      setConnection(false, "Host unavailable");
      if (!quiet) toast(error.message, true);
    }
  }

  async function refreshRepositories() {
    try {
      const response = await fetch("/api/repositories", { cache: "no-store" });
      if (!response.ok) throw new Error(await problem(response));
      state.repositories = (await response.json()).repositories;
      renderRepositories();
    } catch (error) {
      const list = $("#repository-list");
      list.replaceChildren();
      const message = document.createElement("span");
      message.className = "muted repository-option";
      message.textContent = error.message;
      list.append(message);
    }
  }

  function renderRepositories() {
    const list = $("#repository-list");
    list.replaceChildren();
    if (!state.repositories.length) {
      const empty = document.createElement("span");
      empty.className = "muted repository-option";
      empty.textContent = "No Git repositories found.";
      list.append(empty);
      return;
    }
    for (const repository of state.repositories) {
      const option = document.createElement("label");
      option.className = "repository-option";
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.name = "repository";
      checkbox.value = repository.id;
      const name = document.createElement("span");
      name.textContent = repository.name;
      const branch = document.createElement("small");
      branch.textContent = repository.branch;
      option.append(checkbox, name, branch);
      list.append(option);
    }
    syncNameRequirement();
  }

  function syncNameRequirement() {
    const form = $("#create-form");
    const selected = form.querySelector('input[name="repository"]:checked');
    const folder = $("#folder-path").value.trim();
    const name = form.elements.name;
    name.required = !selected && !folder;
    $("#name-help").textContent = folder
      ? "Ignored while opening a host folder"
      : selected ? "Ignored; a unique name is generated" : "Required only for an empty sandbox";
    // We can't know the real home path client-side; the server enforces it. Warn on
    // anything that clearly isn't under ~ so the user expects the sudo path.
    const outsideHome = folder.length > 0 && !/^(~($|\/)|\/home\/)/.test(folder);
    $("#folder-warning").classList.toggle("hidden", !outsideHome);
  }

  function renderCatalog() {
    $("#host-name").textContent = state.catalog.host.name;
    $("#host-terminal-meta").textContent = `${state.catalog.host.name} · direct host shell · no sandbox`;
    const hostOwner = $("#host-terminal-owner");
    hostOwner.classList.toggle("hidden", !state.catalog.host.attachedDevice);
    hostOwner.textContent = state.catalog.host.attachedDevice ? `Attached: ${state.catalog.host.attachedDevice.label}` : "";
    const capacity = state.catalog.host.capacity;
    $("#capacity").textContent = `${capacity.cpuCount} CPUs · ${formatBytes(capacity.memoryBytes)} RAM · ${state.catalog.sandboxes.length} known`;
    const list = $("#sandbox-list");
    list.replaceChildren();
    $("#empty-state").classList.toggle("hidden", state.catalog.sandboxes.length !== 0);
    for (const sandbox of state.catalog.sandboxes) list.append(sandboxCard(sandbox));
    state.keyboard?.setContext(state.catalog.sandboxes.map(item => ({ word: item.name, source: "sandbox", priority: 28 })));
  }

  function sandboxCard(sandbox) {
    const card = document.createElement("article");
    card.className = `sandbox-card ${state.active?.kind === "sandbox" && state.active.name === sandbox.name ? "active-sandbox" : ""}`;
    const head = document.createElement("div");
    head.className = "card-head";
    const icon = document.createElement("div");
    icon.className = "sandbox-icon";
    icon.textContent = sandbox.variant === "android" ? "A" : sandbox.variant === "ios" ? "i" : ">_";
    const title = document.createElement("div");
    title.className = "card-title";
    const heading = document.createElement("h3");
    heading.textContent = sandbox.name;
    const meta = document.createElement("p");
    meta.className = "card-meta";
    meta.textContent = `${sandbox.variant} · ${sandbox.profile} · ${sandbox.displaySize}`;
    title.append(heading, meta);
    const badge = document.createElement("span");
    badge.className = `state-badge ${sandbox.state}`;
    badge.textContent = sandbox.state;
    head.append(icon, title, badge);
    card.append(head);
    if (sandbox.attachedDevice) {
      const owner = document.createElement("p");
      owner.className = "owner";
      owner.textContent = `Attached: ${sandbox.attachedDevice.label}`;
      card.append(owner);
    }
    const actions = document.createElement("div");
    actions.className = "card-actions";
    const lifecycleAction = sandbox.state === "paused" ? "resume" : sandbox.state === "running" ? "pause" : "start";
    actions.append(
      actionButton("SSH Terminal", sandbox.state === "running", () => openTerminal(sandbox), sandbox.state !== "running"),
      actionButton(lifecycleAction[0].toUpperCase() + lifecycleAction.slice(1), sandbox.state !== "running", () => lifecycle(sandbox.name, lifecycleAction)),
      actionButton("Screenshot", false, () => capture(sandbox.name), sandbox.state !== "running" || !sandbox.viewAvailable)
    );
    card.append(actions);
    return card;
  }

  function actionButton(label, primary, handler, disabled = false) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.classList.toggle("primary", primary);
    button.disabled = disabled;
    button.addEventListener("click", handler);
    return button;
  }

  // Change requests raised by plain (open-folder) sandboxes. Accepting is a sudo
  // shell action, so the button drops `./sandbox accept <name>` into the Laptop
  // terminal rather than applying anything from the browser.
  async function refreshChangeRequests() {
    try {
      const response = await fetch("/api/changes", { cache: "no-store" });
      if (!response.ok) return;
      renderChangeRequests((await response.json()).requests || []);
    } catch { /* transient; the 15s poll retries */ }
  }

  function renderChangeRequests(requests) {
    const container = $("#change-requests");
    container.replaceChildren();
    if (!requests.length) return;
    const title = document.createElement("p");
    title.className = "eyebrow change-requests-title";
    title.textContent = `AGENT CHANGE REQUESTS · ${requests.length}`;
    container.append(title);
    for (const request of requests) {
      const card = document.createElement("article");
      card.className = "change-request";
      const heading = document.createElement("h3");
      heading.textContent = request.description || request.name;
      const meta = document.createElement("p");
      meta.className = "card-meta";
      meta.textContent = `${request.instance} → ${request.folder || "?"}`;
      const actions = document.createElement("div");
      actions.className = "card-actions";
      actions.append(
        actionButton("Review & accept in terminal", true, () => acceptChangeInTerminal(request.name)),
        actionButton("Reject", false, () => rejectChange(request.name))
      );
      card.append(heading, meta, actions);
      container.append(card);
    }
  }

  function acceptChangeInTerminal(name) {
    // Queue the command so it runs once the host terminal's socket is open; the
    // user then sees the diff, answers y/N, and types their sudo password.
    state.pendingTerminalInput = `./sandbox accept ${name}\n`;
    toast("Opening the Laptop terminal to review this change…");
    openHostTerminal();
  }

  async function rejectChange(name) {
    try {
      const response = await fetch(`/api/changes/${encodeURIComponent(name)}/reject`, {
        method: "POST", headers: { "X-Cockpit-Request": "1" },
      });
      if (!response.ok) throw new Error(await problem(response));
      toast("Change request rejected.");
      refreshChangeRequests();
    } catch (error) { toast(`Reject failed: ${error.message}`, true); }
  }

  async function lifecycle(name, action) {
    await mutate(`/api/sandboxes/${encodeURIComponent(name)}/lifecycle`, { action }, `${action} ${name}…`);
  }

  async function mutate(url, body, pending) {
    clearOperationError();
    toast(pending);
    try {
      const response = await fetch(url, {
        method: "POST", headers: { "Content-Type": "application/json", "X-Cockpit-Request": "1" }, body: JSON.stringify(body),
      });
      if (!response.ok) throw new Error(await problem(response));
      state.catalog = await response.json();
      renderCatalog();
      toast("Done.");
      return true;
    } catch (error) {
      showOperationError(error.message);
      toast(error.message, true);
      return false;
    }
  }

  function openTerminal(sandbox) {
    openTerminalSession({
      kind: "sandbox", name: sandbox.name, title: sandbox.name,
      path: `/ws/terminal/${encodeURIComponent(sandbox.name)}`,
      attachedDevice: sandbox.attachedDevice,
    });
  }

  function openHostTerminal() {
    openTerminalSession({
      kind: "host", name: "", title: `${state.catalog.host.name} · laptop`,
      path: "/ws/host-terminal", attachedDevice: state.catalog.host.attachedDevice,
    });
  }

  function openTerminalSession(session) {
    if (session.attachedDevice && session.attachedDevice.id !== deviceId) {
      const dialog = $("#takeover-dialog");
      $("#takeover-message").textContent = `${session.title} is attached to ${session.attachedDevice.label}. Takeover detaches that browser only; tmux and the shell keep running.`;
      dialog.onclose = () => {
        if (dialog.returnValue === "takeover") openTerminalNow(session, true);
      };
      dialog.showModal();
      return;
    }
    openTerminalNow(session, false);
  }

  function openTerminalNow(session, takeover) {
    if (!$("#terminal-page").classList.contains("active")) {
      history.pushState({ ...(history.state || {}), cockpitTerminal: true }, "", location.href);
    }
    state.active = session;
    $("#toast").classList.remove("show");
    $("#terminal-title").textContent = session.title;
    showPage("terminal");
    requestAnimationFrame(() => { state.fit.fit(); connectTerminal(takeover); });
  }

  function leaveTerminal() {
    if (history.state?.cockpitTerminal) history.back();
    else detachTerminal();
  }

  function toggleTerminalTools() {
    const tools = $("#terminal-input-tools");
    const showing = tools.classList.contains("hidden");
    tools.classList.toggle("hidden", !showing);
    $("#terminal").classList.toggle("tools-open", showing);
    $("#terminal-keyboard").setAttribute("aria-pressed", String(showing));
    $("#terminal-keyboard").setAttribute("aria-label", `${showing ? "Hide" : "Show"} the terminal key toolbar`);
    requestAnimationFrame(() => state.fit.fit());
  }

  function connectTerminal(takeover) {
    clearTimeout(state.reconnectTimer);
    closeTerminal(false);
    state.intentionalClose = false;
    state.terminal.clear();
    state.fit.fit();
    const size = { rows: state.terminal.rows, columns: state.terminal.cols };
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const query = new URLSearchParams({ device: deviceId, label: deviceLabel, rows: size.rows, columns: size.columns, takeover });
    const socket = new WebSocket(`${scheme}://${location.host}${state.active.path}?${query}`);
    socket.binaryType = "arraybuffer";
    state.socket = socket;
    setTerminalState("Connecting…");
    socket.onopen = () => {
      state.reconnectAttempt = 0; setTerminalState("Connected"); state.fit.fit(); loadCommands();
      if (state.pendingTerminalInput) {
        const input = state.pendingTerminalInput;
        state.pendingTerminalInput = null;
        // Let the shell paint its prompt before we send the command + newline.
        setTimeout(() => sendTerminal(input), 700);
      }
    };
    socket.onmessage = event => {
      const bytes = event.data instanceof ArrayBuffer ? new Uint8Array(event.data) : encoder.encode(event.data);
      const text = decoder.decode(bytes, { stream: true });
      state.terminal.write(text);
    };
    socket.onerror = () => setTerminalState("Connection error");
    socket.onclose = event => {
      if (state.socket === socket) state.socket = null;
      const takenOver = event.reason === "taken_over_by_other_device";
      setTerminalState(takenOver ? "Taken over by another device" : "Disconnected");
      if (takenOver) {
        state.intentionalClose = true;
        toast("Another device took over this terminal.", true);
        return;
      }
      if (!state.intentionalClose && state.active && $("#terminal-page").classList.contains("active")) {
        scheduleReconnect();
      }
    };
  }

  async function detachTerminal() {
    const active = state.active;
    if (!active) return showPage("dashboard");
    closeTerminal(true);
    showPage("dashboard");
    setTerminalState("Detached");
    try {
      const response = await fetch("/api/terminals/detach", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Cockpit-Request": "1" },
        body: JSON.stringify({ kind: active.kind, name: active.name, deviceId }),
      });
      if (!response.ok) throw new Error(await problem(response));
      await refreshCatalog(true);
      if ($("#dashboard-page").classList.contains("active")) toast("Terminal detached. Session kept running.");
    } catch (error) {
      toast(`Detach failed: ${error.message}`, true);
      await refreshCatalog(true);
    }
  }

  function closeTerminal(clearActive) {
    state.intentionalClose = true;
    clearTimeout(state.reconnectTimer);
    if (state.socket) { state.socket.close(1000, "leaving_terminal"); state.socket = null; }
    if (clearActive) state.active = null;
  }

  function scheduleReconnect() {
    const seconds = Math.min(30, 2 ** state.reconnectAttempt++);
    setTerminalState(`Reconnecting in ${seconds}s…`);
    state.reconnectTimer = setTimeout(() => connectTerminal(false), seconds * 1000);
  }

  function sendTerminal(value) {
    if (state.socket?.readyState === WebSocket.OPEN) state.socket.send(encoder.encode(value));
  }
  function sendControl(value) {
    if (state.socket?.readyState === WebSocket.OPEN) state.socket.send(JSON.stringify(value));
  }
  function setTerminalState(value) { $("#terminal-state").textContent = value; }

  function showPredictions(container, predictions, raw, commit) {
    state.rawSwipe = raw;
    container.replaceChildren();
    const usable = predictions.filter(item => item.score === undefined || item.score >= .42);
    const choices = usable.length && state.snap ? usable : raw ? [{ word: raw, source: "raw", kind: "word", score: 1 }] : [];
    if (!choices.length) {
      const empty = document.createElement("span");
      empty.className = "prediction-empty";
      empty.textContent = "—";
      container.append(empty);
      return;
    }
    for (const prediction of choices) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = prediction.word;
      const source = document.createElement("small");
      source.textContent = prediction.source;
      button.append(source);
      button.addEventListener("click", () => commit(prediction));
      container.append(button);
    }
  }

  async function capture(name) {
    toast(`Capturing ${name}…`);
    try {
      const response = await fetch(`/api/sandboxes/${encodeURIComponent(name)}/capture.png`, { cache: "no-store" });
      if (!response.ok) throw new Error(await problem(response));
      const image = $("#capture-image");
      if (image.dataset.objectUrl) URL.revokeObjectURL(image.dataset.objectUrl);
      image.src = image.dataset.objectUrl = URL.createObjectURL(await response.blob());
      image.alt = `Current ${name} sandbox desktop screenshot`;
      $("#capture-dialog").showModal();
      toast("Screenshot ready.");
    } catch (error) { toast(error.message, true); }
  }

  // Copy and "ss" target whichever clipboard the active terminal belongs to:
  // the laptop clipboard on a host SSH session, or the sandbox clipboard when
  // attached to one.
  function clipboardScope() {
    return state.active?.kind === "sandbox"
      ? { base: `/api/sandboxes/${encodeURIComponent(state.active.name)}/clipboard`, label: state.active.name }
      : { base: "/api/host/clipboard", label: "laptop" };
  }

  async function copyClipboardToPhone() {
    const { base, label } = clipboardScope();
    toast(`Reading ${label} clipboard…`);
    try {
      const response = await fetch(base, { cache: "no-store" });
      if (!response.ok) throw new Error(await problem(response));
      const text = (await response.json()).text ?? "";
      if (!text) return toast(`The ${label} clipboard is empty.`, true);
      await navigator.clipboard.writeText(text);
      toast("Copied to this phone's clipboard.");
    } catch (error) { toast(`Copy failed: ${error.message}`, true); }
  }

  async function sendScreenshotToClipboard() {
    const { base, label } = clipboardScope();
    try {
      const image = await pickImageFile();
      toast(`Sending screenshot to ${label} clipboard…`);
      const response = await fetch(`${base}/image`, {
        method: "POST",
        headers: { "Content-Type": image.type || "image/png", "X-Cockpit-Request": "1" },
        body: image,
      });
      if (!response.ok) throw new Error(await problem(response));
      toast(`Screenshot placed on the ${label} clipboard.`);
    } catch (error) { toast(`ss failed: ${error.message}`, true); }
  }

  // A sandboxed page cannot read the phone's screenshot folder directly, so "ss"
  // opens the photo picker; Android lists the newest screenshot first.
  function pickImageFile() {
    return new Promise((resolve, reject) => {
      const input = document.createElement("input");
      input.type = "file";
      input.accept = "image/*";
      input.addEventListener("change", () => {
        const file = input.files?.[0];
        file ? resolve(file) : reject(new Error("No screenshot was selected."));
      }, { once: true });
      input.addEventListener("cancel", () => reject(new Error("Screenshot selection was cancelled.")), { once: true });
      input.click();
    });
  }

  async function refreshNotifications() {
    try {
      const response = await fetch("/api/notifications?limit=100", { cache: "no-store" });
      if (!response.ok) throw new Error(await problem(response));
      renderNotifications(await response.json());
    } catch (error) { toast(error.message, true); }
  }

  function listenForNotifications() {
    const events = new EventSource("/api/notifications/stream");
    events.addEventListener("notification", event => {
      const entry = JSON.parse(event.data);
      refreshNotifications();
      if (Notification.permission === "granted") new Notification(entry.title, { body: entry.message, tag: `${entry.kind}-${entry.sandbox || "host"}` });
    });
  }

  function renderNotifications(entries) {
    const list = $("#notification-list");
    list.replaceChildren();
    if (!entries.length) {
      const empty = document.createElement("p"); empty.className = "muted"; empty.textContent = "No events yet. Task completion and unexpected exits will appear here."; list.append(empty); return;
    }
    for (const entry of entries) {
      const item = document.createElement("article"); item.className = `notification ${entry.kind}`;
      const title = document.createElement("h3"); title.textContent = entry.title;
      const time = document.createElement("time"); time.dateTime = entry.createdAt; time.textContent = new Date(entry.createdAt).toLocaleString();
      const message = document.createElement("p"); message.textContent = entry.message;
      item.append(title, time, message); list.append(item);
    }
  }

  function saveLabSample() {
    const intended = $("#lab-label").value.trim();
    const sample = window.cockpitLab;
    if (!intended || !sample.raw) return toast("Swipe once and enter the intended token first.", true);
    const samples = JSON.parse(localStorage.cockpitSwipeSamples || "[]");
    samples.push({ intended, raw: sample.raw, predictions: sample.predictions.map(item => item.word), createdAt: new Date().toISOString() });
    localStorage.cockpitSwipeSamples = JSON.stringify(samples.slice(-500));
    updateLabMetrics(); toast("Labelled swipe saved locally.");
  }

  function updateLabMetrics() {
    const samples = JSON.parse(localStorage.cockpitSwipeSamples || "[]");
    if (!samples.length) return;
    const top1 = samples.filter(item => item.predictions[0] === item.intended).length;
    const top3 = samples.filter(item => item.predictions.slice(0, 3).includes(item.intended)).length;
    $("#lab-metrics").textContent = `${samples.length} personal samples · top-1 ${percent(top1 / samples.length)} · top-3 ${percent(top3 / samples.length)}`;
  }

  function setConnection(online, message) {
    $("#connection-dot").className = `status-dot ${online ? "online" : "offline"}`;
    $("#connection-status").textContent = message;
  }
  function showOperationError(message) {
    $("#operation-error-message").textContent = message;
    $("#operation-error").classList.remove("hidden");
  }
  function clearOperationError() {
    $("#operation-error-message").textContent = "";
    $("#operation-error").classList.add("hidden");
  }
  function toast(message, error = false) {
    const element = $("#toast"); element.textContent = message; element.className = `toast show ${error ? "error" : ""}`;
    clearTimeout(toast.timer); toast.timer = setTimeout(() => element.classList.remove("show"), error ? 8000 : 2600);
  }
  async function problem(response) {
    try { const body = await response.json(); return body.title || body.detail || body.error || `Request failed (${response.status})`; }
    catch { return `Request failed (${response.status})`; }
  }
  function formatBytes(value) { return value ? `${(value / 1073741824).toFixed(1)} GiB` : "unknown"; }
  function percent(value) { return `${Math.round(value * 100)}%`; }
  function browserLabel() { return `${navigator.userAgentData?.platform || navigator.platform || "Browser"} web`; }
})();
