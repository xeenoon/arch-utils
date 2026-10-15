import { spawn } from "node:child_process";
import { mkdtemp, readFile, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

const url = process.argv[2];
const screenshot = process.argv[3];
const smokeOnly = process.argv[4] === "--smoke";
const liveTerminal = process.argv[4] === "--live";
if (!url || !screenshot) throw new Error("usage: cockpit-browser-test.mjs URL SCREENSHOT");

const profile = await mkdtemp(path.join(os.tmpdir(), "cockpit-chromium-"));
const chromium = spawn("chromium", [
  "--headless", "--disable-gpu", "--disable-dev-shm-usage", "--no-first-run",
  "--remote-debugging-port=0", `--user-data-dir=${profile}`, "--window-size=393,851", url,
], { stdio: ["ignore", "ignore", "pipe"] });

try {
  const activePort = path.join(profile, "DevToolsActivePort");
  let port;
  for (let attempt = 0; attempt < 100; attempt++) {
    try { port = (await readFile(activePort, "utf8")).split("\n")[0]; break; }
    catch { await new Promise(resolve => setTimeout(resolve, 50)); }
  }
  if (!port) throw new Error("Chromium did not expose its DevTools port");

  let page;
  for (let attempt = 0; attempt < 100; attempt++) {
    const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
    page = targets.find(target => target.type === "page" && target.url.startsWith(url));
    if (page) break;
    await new Promise(resolve => setTimeout(resolve, 50));
  }
  if (!page) throw new Error("Cockpit page target was not created");

  const socket = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
  let nextId = 0;
  const pending = new Map();
  socket.onmessage = event => {
    const message = JSON.parse(event.data);
    if (message.id && pending.has(message.id)) {
      const { resolve, reject } = pending.get(message.id); pending.delete(message.id);
      message.error ? reject(new Error(JSON.stringify(message.error))) : resolve(message.result);
    }
  };
  const call = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++nextId; pending.set(id, { resolve, reject }); socket.send(JSON.stringify({ id, method, params }));
  });
  const assertScreenshotColor = async (pngBase64, [red, green, blue], label) => {
    const sampled = await call("Runtime.evaluate", {
      expression: `new Promise(resolve => {
        const image = new Image();
        image.onload = () => {
          const canvas = document.createElement('canvas');
          canvas.width = image.width; canvas.height = image.height;
          const context = canvas.getContext('2d', { willReadFrequently: true });
          context.drawImage(image, 0, 0);
          const pixels = context.getImageData(0, 0, canvas.width, canvas.height).data;
          let matches = 0;
          for (let index = 0; index < pixels.length; index += 4) {
            if (Math.abs(pixels[index] - ${red}) <= 4 && Math.abs(pixels[index + 1] - ${green}) <= 4 && Math.abs(pixels[index + 2] - ${blue}) <= 4) matches++;
          }
          resolve(matches);
        };
        image.src = 'data:image/png;base64,${pngBase64}';
      })`,
      awaitPromise: true,
      returnByValue: true,
    });
    if (sampled.result.value < 3) throw new Error(`${label} was not rendered in the terminal screenshot`);
  };
  const typeWithCockpitKeyboard = async (text, pressEnter = true) => {
    await call("Runtime.evaluate", {
      expression: `(() => {
        for (const key of ${JSON.stringify([...text])}) {
          document.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true }));
        }
        if (${pressEnter}) document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
      })()`,
    });
  };

  await call("Emulation.setDeviceMetricsOverride", {
    width: 393, height: 851, deviceScaleFactor: 1, mobile: true,
    screenWidth: 1080, screenHeight: 2340,
  });
  await call("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 5 });

  for (let attempt = 0; attempt < 100; attempt++) {
    try {
      const ready = await call("Runtime.evaluate", {
        expression: `document.readyState === 'complete' && typeof Terminal === 'function' && !!window.SwipeKeyboard && ${smokeOnly ? "document.querySelector('#connection-status')?.textContent.includes('connected')" : liveTerminal ? "document.querySelector('#connection-status')?.textContent.includes('connected') && document.querySelectorAll('.sandbox-card').length > 0" : "document.querySelectorAll('.sandbox-card').length === 1"}`,
        returnByValue: true,
      });
      if (ready.result.value) break;
    } catch (error) {
      if (!String(error).includes("execution context")) throw error;
    }
    if (attempt === 99) {
      const diagnostics = await call("Runtime.evaluate", {
        expression: `JSON.stringify({ready:document.readyState, terminal:typeof Terminal, fit:typeof FitAddon, swipe:typeof window.SwipeKeyboard, scripts:[...document.scripts].map(script => script.src)})`,
        returnByValue: true,
      });
      throw new Error(`Cockpit JavaScript did not initialize: ${diagnostics.result.value}`);
    }
    await new Promise(resolve => setTimeout(resolve, 50));
  }

  const evaluated = await call("Runtime.evaluate", {
    expression: `JSON.stringify((() => {
      const shell = document.querySelector('.phone-shell').getBoundingClientRect();
      return {
        width: Math.round(shell.width), height: Math.round(shell.height),
        page: document.querySelector('.page.active')?.id,
        terminal: typeof Terminal, fitAddon: typeof FitAddon?.FitAddon,
        hostFootFont: document.fonts.check('14.6666666667px "Host Foot Mono"'),
        hostSwayFont: document.fonts.check('12px "Host Sway UI"'),
        dashboardBackground: getComputedStyle(document.querySelector('.phone-shell')).backgroundColor,
        hostSwayWallpaper: getComputedStyle(document.querySelector('.phone-shell')).backgroundImage,
        status: document.querySelector('#connection-status')?.textContent,
        cards: document.querySelectorAll('.sandbox-card').length
      };
    })())`,
    returnByValue: true,
  });
  const result = JSON.parse(evaluated.result.value);
  if (result.width !== 393 || result.height !== 851) throw new Error(`A35 viewport mismatch: ${JSON.stringify(result)}`);
  if (result.page !== "dashboard-page" || result.terminal !== "function" || result.fitAddon !== "function" || !result.hostFootFont || !result.hostSwayFont || result.dashboardBackground !== "rgb(0, 0, 0)" || result.hostSwayWallpaper !== "none") {
    throw new Error(`UI did not initialize: ${JSON.stringify(result)}`);
  }
  const image = await call("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
  await writeFile(screenshot, Buffer.from(image.data, "base64"));

  if (smokeOnly) {
    console.log(`PASS: tailnet HTTPS rendered at Samsung A35 viewport ${result.width}x${result.height}`);
  } else {
    await call("Runtime.evaluate", { expression: "document.querySelector('#show-create').click()" });
    await call("Runtime.evaluate", { expression: "document.querySelector('#create-form input[name=name]').value=''; document.querySelector('#create-form button[value=cancel]').click()" });
    const cancelled = await call("Runtime.evaluate", { expression: "!document.querySelector('#create-dialog').open", returnByValue: true });
    if (!cancelled.result.value) throw new Error("New sandbox Cancel did not close the required-name form");

    await call("Runtime.evaluate", { expression: "document.querySelector('#show-create').click()" });
    let repositoriesLoaded = false;
    for (let attempt = 0; attempt < 100; attempt++) {
      const repositoryCount = await call("Runtime.evaluate", {
        expression: "document.querySelectorAll('#repository-list input[name=repository]').length", returnByValue: true,
      });
      if (repositoryCount.result.value > 0) { repositoriesLoaded = true; break; }
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    if (!repositoriesLoaded) throw new Error("Git repository choices did not load in the create dialog");
    await call("Runtime.evaluate", { expression: "document.querySelector('#create-form button[value=cancel]').click()" });

    await call("Runtime.evaluate", { expression: "document.querySelector('#open-host-terminal').click()" });
    let hostTerminalReady = false;
    for (let attempt = 0; attempt < 200; attempt++) {
      const terminalState = await call("Runtime.evaluate", {
        expression: `JSON.stringify({state:document.querySelector('#terminal-state')?.textContent, text:document.querySelector('#terminal')?.textContent})`,
        returnByValue: true,
      });
      const terminalResult = JSON.parse(terminalState.result.value);
      if (terminalResult.state === "Connected" && (liveTerminal || terminalResult.text.includes("FAKE_HOST_SSH_READY"))) {
        hostTerminalReady = true;
        break;
      }
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    if (!hostTerminalReady) throw new Error("Direct laptop terminal did not connect");
    const attachedHost = await call("Runtime.evaluate", {
      expression: "fetch('/api/catalog', {cache:'no-store'}).then(response => response.json()).then(catalog => catalog.host.attachedDevice)",
      awaitPromise: true,
      returnByValue: true,
    });
    if (!attachedHost.result.value) throw new Error("Direct laptop terminal ownership was not registered");
    const mobileKeyboard = await call("Runtime.evaluate", {
      expression: `JSON.stringify({
        inputMode: document.querySelector('.xterm-helper-textarea')?.inputMode,
        nativeReadOnly: document.querySelector('.xterm-helper-textarea')?.readOnly,
        toolsVisible: !document.querySelector('#terminal-input-tools')?.classList.contains('hidden'),
        rows: document.querySelectorAll('#keyboard .keyboard-row').length,
        rowKeyCounts: [...document.querySelectorAll('#keyboard .keyboard-row')].map(row => row.children.length),
        firstKey: (() => { const box = document.querySelector('#keyboard .keyboard-key').getBoundingClientRect(); return {width:box.width,height:box.height}; })(),
        keyGap: (() => { const keys = document.querySelectorAll('#keyboard .keyboard-row:first-child .keyboard-key'); return keys[1].getBoundingClientRect().left - keys[0].getBoundingClientRect().right; })(),
        headerDisplay: getComputedStyle(document.querySelector('.app-header')).display,
        connectionDisplay: getComputedStyle(document.querySelector('.connection-strip')).display,
        toolbarDisplay: getComputedStyle(document.querySelector('.terminal-toolbar')).display,
        terminalTop: document.querySelector('#terminal').getBoundingClientRect().top,
        words: document.querySelector('#word-predictions')?.textContent,
        commands: document.querySelector('#command-predictions')?.textContent,
        backTooltip: document.querySelector('#terminal-back')?.dataset.tooltip,
        reconnectTooltip: document.querySelector('#terminal-reconnect')?.dataset.tooltip
      })`,
      returnByValue: true,
    });
    const keyboardResult = JSON.parse(mobileKeyboard.result.value);
    if (keyboardResult.inputMode !== "none" || !keyboardResult.nativeReadOnly || !keyboardResult.toolsVisible || keyboardResult.rows !== 5 ||
        JSON.stringify(keyboardResult.rowKeyCounts) !== JSON.stringify([10, 10, 9, 9, 5]) ||
        keyboardResult.firstKey.width !== 32 || keyboardResult.firstKey.height !== 38 || keyboardResult.keyGap !== 6 ||
        keyboardResult.headerDisplay !== "none" || keyboardResult.connectionDisplay !== "none" || keyboardResult.toolbarDisplay !== "none" || keyboardResult.terminalTop !== 0 ||
        !keyboardResult.commands.includes("ls") || keyboardResult.commands.includes(":w") || !keyboardResult.words.includes("$HOME") ||
        keyboardResult.backTooltip !== "Detach" || keyboardResult.reconnectTooltip !== "Reconnect") {
      throw new Error(`Mobile keyboard or tooltips were not initialized: ${mobileKeyboard.result.value}`);
    }
    await call("Runtime.evaluate", {
      expression: `document.dispatchEvent(new KeyboardEvent('keydown', {key:'$',bubbles:true}))`,
    });
    const envPrediction = await call("Runtime.evaluate", {
      expression: "document.querySelector('#word-predictions button')?.textContent",
      returnByValue: true,
    });
    if (!envPrediction.result.value?.startsWith("$")) throw new Error("Linux environment-variable completion was not prioritized for a dollar token");
    await call("Runtime.evaluate", {
      expression: `document.dispatchEvent(new KeyboardEvent('keydown', {key:'Backspace',bubbles:true}))`,
    });
    await typeWithCockpitKeyboard("hell", false);
    const englishPrediction = await call("Runtime.evaluate", {
      expression: "document.querySelector('#word-predictions button')?.textContent",
      returnByValue: true,
    });
    if (!englishPrediction.result.value?.startsWith("hello")) throw new Error(`English autocomplete did not suggest hello for hell: ${englishPrediction.result.value}`);
    await call("Runtime.evaluate", {
      expression: `for (let count=0; count<4; count++) document.dispatchEvent(new KeyboardEvent('keydown', {key:'Backspace',bubbles:true}))`,
    });

    const fontBeforePinch = await call("Runtime.evaluate", {
      expression: "Number(localStorage.cockpitTerminalFontSize) || (11 * 96 / 72)",
      returnByValue: true,
    });
    await call("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x: 120, y: 120, id: 1 }, { x: 220, y: 120, id: 2 }] });
    await call("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ x: 70, y: 120, id: 1 }, { x: 270, y: 120, id: 2 }] });
    await call("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    await new Promise(resolve => setTimeout(resolve, 150));
    const fontAfterPinch = await call("Runtime.evaluate", {
      expression: "Number(localStorage.cockpitTerminalFontSize)",
      returnByValue: true,
    });
    if (!(fontAfterPinch.result.value > fontBeforePinch.result.value)) {
      throw new Error(`Pinch gesture did not increase terminal font size: ${fontBeforePinch.result.value} -> ${fontAfterPinch.result.value}`);
    }

    if (!liveTerminal) {
      await typeWithCockpitKeyboard("TEST_NVIM_INSERT");
      let insertMode = false;
      for (let attempt = 0; attempt < 100; attempt++) {
        const modeState = await call("Runtime.evaluate", {
          expression: `JSON.stringify({context:document.querySelector('#keyboard-context')?.textContent,commands:document.querySelector('#command-predictions')?.textContent})`,
          returnByValue: true,
        });
        const mode = JSON.parse(modeState.result.value);
        if (mode.context === "Neovim Insert" && !mode.commands.includes(":w") && !mode.commands.includes("ls")) { insertMode = true; break; }
        await new Promise(resolve => setTimeout(resolve, 50));
      }
      if (!insertMode) throw new Error("Program commands leaked into Neovim Insert mode");
      await call("Runtime.evaluate", { expression: "document.querySelector('[data-terminal-key=escape]').click()" });
      const normalCommands = await call("Runtime.evaluate", {
        expression: "document.querySelector('#command-predictions')?.textContent",
        returnByValue: true,
      });
      if (!normalCommands.result.value.includes(":w")) throw new Error("Neovim commands did not appear after Escape entered Normal mode");
      await typeWithCockpitKeyboard("TEST_NVIM_EXIT");
      for (let attempt = 0; attempt < 100; attempt++) {
        const context = await call("Runtime.evaluate", { expression: "document.querySelector('#keyboard-context')?.textContent", returnByValue: true });
        if (context.result.value === "Linux shell input") break;
        if (attempt === 99) throw new Error("Autocomplete did not return to shell commands after Neovim exited");
        await new Promise(resolve => setTimeout(resolve, 50));
      }

      await typeWithCockpitKeyboard("DELETEHOLD", false);
      const deleteBox = await call("Runtime.evaluate", {
        expression: `JSON.stringify((() => { const box=document.querySelector('#keyboard [data-action=backspace]').getBoundingClientRect(); return {x:box.left+box.width/2,y:box.top+box.height/2}; })())`,
        returnByValue: true,
      });
      const deletePoint = JSON.parse(deleteBox.result.value);
      await call("Input.dispatchMouseEvent", { type: "mousePressed", x: deletePoint.x, y: deletePoint.y, button: "left", clickCount: 1 });
      await new Promise(resolve => setTimeout(resolve, 620));
      await call("Input.dispatchMouseEvent", { type: "mouseReleased", x: deletePoint.x, y: deletePoint.y, button: "left", clickCount: 1 });
      await call("Runtime.evaluate", { expression: `document.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter',bubbles:true}))` });
      let heldDeleteWorked = false;
      for (let attempt = 0; attempt < 100; attempt++) {
        const terminalText = await call("Runtime.evaluate", { expression: "document.querySelector('#terminal').textContent", returnByValue: true });
        const echo = [...terminalText.result.value.matchAll(/HOST_ECHO:([A-Z]*)/g)].at(-1)?.[1];
        if (echo !== undefined && echo.length <= 4) { heldDeleteWorked = true; break; }
        await new Promise(resolve => setTimeout(resolve, 50));
      }
      if (!heldDeleteWorked) throw new Error("Holding Backspace did not repeatedly delete characters");
    }

    const hostProbe = liveTerminal ? "printf HOST_DIRECT_TAILSCALE_OK" : "HOST_MOBILE_OK";
    await typeWithCockpitKeyboard(hostProbe);
    let hostInputWorked = false;
    for (let attempt = 0; attempt < 200; attempt++) {
      const terminalText = await call("Runtime.evaluate", { expression: "document.querySelector('#terminal').textContent", returnByValue: true });
      const expected = liveTerminal ? "HOST_DIRECT_TAILSCALE_OK" : "HOST_ECHO:HOST_MOBILE_OK";
      if (terminalText.result.value.includes(expected)) { hostInputWorked = true; break; }
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    if (!hostInputWorked) throw new Error("Custom mobile keyboard did not reach the direct laptop terminal");
    const hostTerminalImage = await call("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
    await writeFile(screenshot.replace(/\.png$/i, "-host-terminal.png"), Buffer.from(hostTerminalImage.data, "base64"));
    await call("Runtime.evaluate", { expression: "document.querySelector('#terminal-back').click()" });
    let hostDetached = false;
    for (let attempt = 0; attempt < 200; attempt++) {
      const detached = await call("Runtime.evaluate", {
        expression: `Promise.all([
          Promise.resolve(document.querySelector('#dashboard-page').classList.contains('active')),
          fetch('/api/catalog', {cache:'no-store'}).then(response => response.json()).then(catalog => !catalog.host.attachedDevice)
        ]).then(results => results.every(Boolean))`,
        awaitPromise: true,
        returnByValue: true,
      });
      if (detached.result.value) { hostDetached = true; break; }
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    if (!hostDetached) throw new Error("Laptop terminal Back button did not explicitly detach its owner");

    await call("Runtime.evaluate", {
      expression: "[...document.querySelectorAll('.sandbox-card .card-actions button')].find(button => button.textContent === 'SSH Terminal' && !button.disabled).click()",
    });
    let terminalReady = false;
    for (let attempt = 0; attempt < 200; attempt++) {
      const terminalState = await call("Runtime.evaluate", {
        expression: `JSON.stringify({state:document.querySelector('#terminal-state')?.textContent, text:document.querySelector('#terminal')?.textContent})`,
        returnByValue: true,
      });
      const terminalResult = JSON.parse(terminalState.result.value);
      if (terminalResult.state === "Connected" && (liveTerminal || terminalResult.text.includes("FAKE_SSH_READY:web-e2e"))) {
        terminalReady = true;
        break;
      }
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    if (!terminalReady) throw new Error("PTY WebSocket terminal did not connect to SSH");
    await new Promise(resolve => setTimeout(resolve, 350));
    let sandboxShellCommands = false;
    for (let attempt = 0; attempt < 100; attempt++) {
      const commandState = await call("Runtime.evaluate", {
        expression: `JSON.stringify({commands:document.querySelector('#command-predictions')?.textContent,context:document.querySelector('#keyboard-context')?.textContent})`,
        returnByValue: true,
      });
      const commands = JSON.parse(commandState.result.value);
      if (commands.context === "Linux shell input" && commands.commands.includes("ls") && !commands.commands.includes(":w")) { sandboxShellCommands = true; break; }
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    if (!sandboxShellCommands) throw new Error("A sandbox shell prompt was misclassified as a full-screen program");
    if (liveTerminal) {
      await typeWithCockpitKeyboard("clear; printf '\\033[38;2;137;180;250m\\124\\101\\111\\114\\123\\103\\101\\114\\105\\137\\102\\114\\125\\105\\033[0m \\033[38;2;166;227;161m\\124\\122\\125\\105\\103\\117\\114\\117\\122\\033[0m \\033[38;2;203;166;247m\\124\\101\\111\\114\\123\\103\\101\\114\\105\\137\\114\\111\\126\\105\\137\\123\\123\\110\\137\\117\\113\\033[0m\\n'");
      let commandWorked = false;
      for (let attempt = 0; attempt < 200; attempt++) {
        const terminalText = await call("Runtime.evaluate", { expression: "document.querySelector('#terminal').textContent", returnByValue: true });
        if (terminalText.result.value.includes("TAILSCALE_LIVE_SSH_OK")) { commandWorked = true; break; }
        await new Promise(resolve => setTimeout(resolve, 50));
      }
      if (!commandWorked) throw new Error("A command did not round-trip through the live Tailscale SSH terminal");
      await new Promise(resolve => setTimeout(resolve, 350));
      const postCommandContext = await call("Runtime.evaluate", {
        expression: `JSON.stringify({commands:document.querySelector('#command-predictions')?.textContent,context:document.querySelector('#keyboard-context')?.textContent})`,
        returnByValue: true,
      });
      const postCommand = JSON.parse(postCommandContext.result.value);
      if (postCommand.context !== "Linux shell input" || !postCommand.commands.includes("ls")) {
        throw new Error(`Shell prompt autocomplete disappeared after output: ${postCommandContext.result.value}`);
      }
      const terminalImage = await call("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
      await writeFile(screenshot.replace(/\.png$/i, "-terminal.png"), Buffer.from(terminalImage.data, "base64"));
      await assertScreenshotColor(terminalImage.data, [137, 180, 250], "Truecolor blue");
      await assertScreenshotColor(terminalImage.data, [166, 227, 161], "Truecolor green");
      await assertScreenshotColor(terminalImage.data, [203, 166, 247], "Truecolor mauve");
      console.log(`PASS: Tailscale HTTPS, immersive terminals, English/program autocomplete, pinch font sizing, direct laptop terminal, detach, and sandbox SSH at ${result.width}x${result.height}`);
    } else {
      await typeWithCockpitKeyboard("COCKPIT_PTY_OK");
      let echoed = false;
      for (let attempt = 0; attempt < 100; attempt++) {
        const terminalText = await call("Runtime.evaluate", { expression: "document.querySelector('#terminal').textContent", returnByValue: true });
        if (terminalText.result.value.includes("ECHO:COCKPIT_PTY_OK")) { echoed = true; break; }
        await new Promise(resolve => setTimeout(resolve, 50));
      }
      if (!echoed) throw new Error("Terminal input did not round-trip through the PTY WebSocket");
      const terminalImage = await call("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
      await writeFile(screenshot.replace(/\.png$/i, "-terminal.png"), Buffer.from(terminalImage.data, "base64"));
      await assertScreenshotColor(terminalImage.data, [166, 227, 161], "ANSI green");
      await call("Runtime.evaluate", {
        expression: `(() => {
          const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
          window.takeoverSocket = new WebSocket(scheme + '://' + location.host + '/ws/terminal/web-e2e?device=browser-b&label=Browser%20B&rows=20&columns=70&takeover=true');
        })()`,
      });
      let takeoverWorked = false;
      for (let attempt = 0; attempt < 100; attempt++) {
        const takeover = await call("Runtime.evaluate", {
          expression: `JSON.stringify({socket:window.takeoverSocket?.readyState, state:document.querySelector('#terminal-state')?.textContent})`,
          returnByValue: true,
        });
        const takeoverState = JSON.parse(takeover.result.value);
        if (takeoverState.socket === WebSocket.OPEN && takeoverState.state === "Taken over by another device") {
          takeoverWorked = true;
          break;
        }
        await new Promise(resolve => setTimeout(resolve, 50));
      }
      if (!takeoverWorked) {
        const takeover = await call("Runtime.evaluate", {
          expression: `JSON.stringify({socket:window.takeoverSocket?.readyState, state:document.querySelector('#terminal-state')?.textContent})`,
          returnByValue: true,
        });
        throw new Error(`Explicit terminal takeover did not detach the first browser: ${takeover.result.value}`);
      }
      await call("Runtime.evaluate", { expression: "window.takeoverSocket.close(1000, 'test_complete')" });
      console.log(`PASS: Samsung A35 viewport ${result.width}x${result.height}, immersive terminal, English/program autocomplete, hold-delete, pinch sizing, host/sandbox PTYs, detach, and takeover`);
    }
  }
  socket.close();
} finally {
  chromium.kill("SIGTERM");
}
