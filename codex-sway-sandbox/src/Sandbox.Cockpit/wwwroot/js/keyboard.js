(() => {
  "use strict";

  const letterRows = [
    "1234567890".split(""),
    "qwertyuiop".split(""),
    // Samsung indents the home row by half a key on each side; spacers reproduce
    // that without widening the letters relative to the 10-key rows.
    [{ spacer: true }, ..."asdfghjkl".split(""), { spacer: true }],
    [{ action: "shift", label: "⇧", size: "wide" }, ..."zxcvbnm".split(""), { action: "backspace", label: "⌫", size: "wide" }],
    [
      { action: "symbols", label: "!#1", size: "control" }, "/",
      { action: "space", label: "EN(AU)", size: "space" }, ".",
      { action: "enter", label: "↵", size: "control" },
    ],
  ];
  const symbolRows = [
    "1234567890".split(""),
    ["-", "_", "=", "+", "[", "]", "{", "}", "\\", "|"],
    ["!", "@", "#", "%", "^", "&", "*", "(", ")", "~"],
    ["`", "'", "\"", ":", ";", "<", ">", "?", "$", "€"],
    [
      { action: "letters", label: "ABC", size: "control" }, "/",
      { action: "space", label: "EN(AU)", size: "space" }, ".",
      { action: "enter", label: "↵", size: "control" },
    ],
  ];

  const linuxCommands = [
    "ls", "cd", "pwd", "cp", "mv", "rm", "mkdir", "rmdir", "touch", "ln", "cat", "less", "head", "tail",
    "find", "locate", "which", "whereis", "file", "stat", "tree", "grep", "rg", "sed", "awk", "cut", "sort", "uniq",
    "xargs", "tee", "printf", "echo", "env", "export", "source", "history", "alias", "chmod", "chown", "df", "du",
    "free", "ps", "top", "kill", "pkill", "jobs", "fg", "bg", "nohup", "man", "sudo", "systemctl", "journalctl",
    "ssh", "scp", "sftp", "rsync", "curl", "wget", "ip", "ss", "ping", "dig", "git", "gh", "tmux", "nvim", "vim",
    "podman", "docker", "dotnet", "npm", "node", "python", "python3", "make", "cmake", "cargo", "go", "bash", "zsh",
  ].map(word => ({ word, source: "shell", kind: "command", priority: 40 }));
  const environmentVariables = [
    "$HOME", "$PATH", "$PWD", "$OLDPWD", "$USER", "$LOGNAME", "$SHELL", "$TERM", "$COLORTERM", "$EDITOR", "$VISUAL",
    "$LANG", "$XDG_CONFIG_HOME", "$XDG_DATA_HOME", "$XDG_CACHE_HOME", "$XDG_RUNTIME_DIR", "$WAYLAND_DISPLAY", "$DISPLAY",
  ].map(word => ({ word, source: "env", kind: "word", priority: 42 }));
  const neovimCommands = [
    ":w", ":q", ":wq", ":qa", ":qa!", ":e", ":edit", ":set", ":help", ":checkhealth", ":messages", ":terminal",
    ":split", ":vsplit", ":tabnew", ":bnext", ":bprevious", ":buffer", ":write", ":quit", ":source", ":lua",
  ].map(word => ({ word, source: "nvim", kind: "command", priority: 44 }));
  const neovimWords = ["vim.g", "vim.o", "vim.opt", "vim.api", "vim.fn", "vim.keymap.set", "vim.env", "vim.cmd"]
    .map(word => ({ word, source: "nvim", kind: "word", priority: 44 }));
  const englishWords = `
    a able about above accept across act action actually add after again against age ago agree air all allow almost alone along already also always am among amount an and animal another answer any anyone anything appear apply area are around arrive art as ask at away back bad be beautiful because become bed been before begin behind believe best better between big bit black body book both boy bring build business but buy by call can car care carry case cause center certain change check child choose city class clear close cold color come common company complete consider continue control could country course create cut day decide different do does done down draw during each early easy eat education effect end enough even ever every example eye face fact family far fast feel few field file fill find first follow food for form found free friend from full game get girl give go good great green group grow had hand happen hard has have he head health hear help her here high him his hold home hope hot house how however human idea if important in include increase inside interest into is issue it its job join just keep key kind know language large last late later learn leave left less let life light like line list little live long look love low machine made main make man many may me mean might mode more most move much must my name near need never new next night no not now number of off often old on once one only open or order other our out over own page part people person place plan play point possible power present problem process program project provide public put question quick read real really reason red remember result right run said same say school screen see seem set several she should show simple since small so some something sound space start state still stop story such system take talk tell terminal test text than that the their them then there these they thing think this those through time to today together too tool top true try turn two under understand up update us use user value very want was way we web well were what when where which while white who why will with without woman word work world would write year yes yet you young
    hello helpful helping helped welcome thanks please sorry sure okay awesome excellent ready correct wrong maybe probably definitely quickly slowly directly exactly currently finally really simply clearly easily usually sometimes often never always today tomorrow yesterday morning afternoon evening
  `.trim().split(/\s+/).map(word => ({ word, source: "english", kind: "word", priority: 30 }));

  class SwipeKeyboard {
    constructor(element, canvas, onCommit, onPredictions) {
      this.element = element;
      this.canvas = canvas;
      this.onCommit = onCommit;
      this.onPredictions = onPredictions;
      this.dynamicContext = [];
      this.input = "";
      this.path = [];
      this.points = [];
      this.pointer = null;
      this.shift = false;
      this.control = false;
      this.symbols = false;
      this.application = "shell";
      this.mode = "prompt";
      this.repeatAction = null;
      this.repeatDelay = null;
      this.repeatTimer = null;
      this.render();
      this.bind();
      this.refreshPredictions();
    }

    render() {
      this.element.replaceChildren();
      const rows = this.symbols ? symbolRows : letterRows;
      rows.forEach((keys, rowIndex) => {
        const row = document.createElement("div");
        row.className = `keyboard-row keyboard-row-${rowIndex + 1}`;
        for (const definition of keys) {
          if (typeof definition === "object" && definition.spacer) {
            const gap = document.createElement("div");
            gap.className = "keyboard-spacer";
            row.append(gap);
            continue;
          }
          const item = typeof definition === "string" ? { key: definition, label: definition } : definition;
          const key = document.createElement("button");
          key.type = "button";
          key.className = "keyboard-key";
          if (item.size) key.classList.add(`${item.size}-key`);
          if (item.action) key.dataset.action = item.action;
          if (item.key) key.dataset.key = item.key;
          if (item.key && /^[a-z]$/.test(item.key)) key.dataset.swipeKey = item.key;
          key.textContent = item.key && this.shift ? item.label.toUpperCase() : item.label;
          key.setAttribute("aria-label", item.action || item.key);
          if (item.action === "shift" && this.shift) key.classList.add("active");
          row.append(key);
        }
        this.element.append(row);
      });
    }

    bind() {
      this.element.addEventListener("pointerdown", event => {
        event.preventDefault();
        this.stopRepeat();
        this.pointer = event.pointerId;
        this.element.setPointerCapture(event.pointerId);
        const hit = event.target.closest(".keyboard-key");
        if (hit?.dataset.action === "backspace") {
          this.repeatAction = "backspace";
          this.handleAction("backspace");
          this.repeatDelay = setTimeout(() => {
            this.repeatTimer = setInterval(() => this.handleAction("backspace"), 55);
          }, 330);
          return;
        }
        this.path = [];
        this.points = [];
        this.capture(event);
      });
      this.element.addEventListener("pointermove", event => {
        if (event.pointerId === this.pointer && !this.repeatAction) this.capture(event);
      });
      const finish = event => {
        if (event.pointerId !== this.pointer) return;
        const repeated = Boolean(this.repeatAction);
        this.stopRepeat();
        this.pointer = null;
        if (repeated) return;
        this.capture(event);
        const raw = this.path.join("");
        if (raw.length > 1) {
          this.onPredictions(this.rankWords(raw), this.commandPredictions(raw), raw);
        } else {
          const hit = document.elementFromPoint(event.clientX, event.clientY)?.closest(".keyboard-key");
          if (hit?.dataset.action) this.handleAction(hit.dataset.action);
          else if (hit?.dataset.key) this.insertText(this.shift ? hit.dataset.key.toUpperCase() : hit.dataset.key);
        }
        this.fadeTrace();
      };
      this.element.addEventListener("pointerup", finish);
      this.element.addEventListener("pointercancel", finish);
      window.addEventListener("blur", () => this.stopRepeat());
    }

    stopRepeat() {
      clearTimeout(this.repeatDelay);
      clearInterval(this.repeatTimer);
      this.repeatDelay = null;
      this.repeatTimer = null;
      this.repeatAction = null;
    }

    setContext(candidates) {
      const seen = new Set();
      this.dynamicContext = candidates
        .map(candidate => ({ kind: "word", ...candidate, word: String(candidate.word || "").trim() }))
        .filter(candidate => candidate.word && candidate.word.length <= 96 && !seen.has(candidate.word) && seen.add(candidate.word));
      this.refreshPredictions();
    }

    setApplication(application, mode = "prompt") {
      const nextApplication = ["shell", "nvim", "program"].includes(application) ? application : "program";
      const nextMode = nextApplication === "nvim" ? mode : nextApplication === "shell" ? "prompt" : "active";
      if (this.application === nextApplication && this.mode === nextMode) return;
      this.application = nextApplication;
      this.mode = nextMode;
      this.input = "";
      this.refreshPredictions();
    }

    handlePhysicalKey(event) {
      if (event.ctrlKey && event.key.length === 1) {
        this.control = true;
        this.insertText(event.key);
        return true;
      }
      const actions = {
        Backspace: "backspace", Enter: "enter", Tab: "tab", Escape: "escape",
        ArrowLeft: "left", ArrowRight: "right", ArrowUp: "up", ArrowDown: "down",
      };
      if (actions[event.key]) {
        this.handleAction(actions[event.key]);
        return true;
      }
      if (event.key.length === 1 && !event.metaKey && !event.altKey) {
        this.insertText(event.key);
        return true;
      }
      return false;
    }

    handleAction(action) {
      const sequences = {
        backspace: "\x7f", enter: "\r", tab: "\t", escape: "\x1b",
        left: "\x1b[D", right: "\x1b[C", up: "\x1b[A", down: "\x1b[B",
      };
      if (action === "shift") {
        this.shift = !this.shift;
        this.render();
        return;
      }
      if (action === "control") {
        this.control = !this.control;
        this.element.classList.toggle("control-active", this.control);
        return;
      }
      if (action === "symbols" || action === "letters") {
        this.symbols = action === "symbols";
        this.shift = false;
        this.render();
        return;
      }
      if (action === "space") return this.insertText(" ");
      const sequence = sequences[action];
      if (!sequence) return;
      const submitted = this.input.trim();
      this.onCommit(sequence);
      if (action === "backspace") this.input = [...this.input].slice(0, -1).join("");
      if (action === "escape") {
        this.input = "";
        if (this.application === "nvim") this.mode = "normal";
      }
      if (action === "enter") {
        this.input = "";
        if (this.application === "shell" && /^(?:n?vim)(?:\s|$)/.test(submitted)) {
          this.application = "nvim";
          this.mode = "normal";
        } else if (this.application === "nvim" && this.mode === "command") {
          this.mode = "normal";
        }
      }
      if (["up", "down"].includes(action)) this.input = "";
      this.refreshPredictions();
    }

    insertText(value) {
      let output = value;
      if (this.control && /^[A-Za-z]$/.test(value)) {
        output = String.fromCharCode(value.toUpperCase().charCodeAt(0) - 64);
        this.control = false;
        this.element.classList.remove("control-active");
        this.input = "";
      } else if (this.application === "nvim" && this.mode === "normal") {
        if (value === ":") {
          this.mode = "command";
          this.input = ":";
        } else if (/^[iIaAoO]$/.test(value)) {
          this.mode = "insert";
          this.input = "";
        } else if (/^[vV]$/.test(value)) {
          this.mode = "visual";
          this.input = "";
        } else {
          this.input = "";
        }
      } else {
        this.input += value;
      }
      this.onCommit(output);
      if (this.shift) {
        this.shift = false;
        this.render();
      }
      this.refreshPredictions();
    }

    acceptSuggestion(candidate) {
      const token = this.currentToken();
      if (token) this.onCommit("\x7f".repeat([...token].length));
      const prefix = this.input.slice(0, this.input.length - token.length);
      const suffix = candidate.kind === "command" && this.application === "nvim" ? "" : " ";
      this.input = `${prefix}${candidate.word}${suffix}`;
      if (candidate.kind === "command" && this.application === "nvim") this.mode = "command";
      this.onCommit(`${candidate.word}${suffix}`);
      this.refreshPredictions();
    }

    currentToken() {
      return this.input.match(/[^\s]*$/)?.[0] || "";
    }

    wordCandidates() {
      const seen = new Set();
      if (this.application === "program" || (this.application === "nvim" && ["normal", "visual"].includes(this.mode))) return [];
      const programWords = this.application === "nvim" && ["insert", "replace"].includes(this.mode) ? neovimWords : [];
      const variables = this.application === "shell" ? environmentVariables : [];
      return [...this.dynamicContext, ...programWords, ...variables, ...englishWords]
        .filter(candidate => !seen.has(candidate.word) && seen.add(candidate.word));
    }

    activeCommands() {
      if (this.application === "shell") return linuxCommands;
      if (this.application === "nvim" && ["normal", "command"].includes(this.mode)) return neovimCommands;
      return [];
    }

    refreshPredictions() {
      const raw = this.currentToken();
      const words = raw ? this.rankPrefix(raw, this.wordCandidates()) : this.defaultWords();
      const commands = this.commandPredictions(raw);
      this.onPredictions(words, commands, raw);
    }

    defaultWords() {
      const contextual = this.wordCandidates().filter(candidate => !candidate.word.startsWith("$")).slice(0, 4);
      const variables = this.application === "shell" ? environmentVariables.slice(0, 2) : [];
      return [...contextual, ...variables].slice(0, 6);
    }

    commandPredictions(raw) {
      const candidates = this.activeCommands();
      if (!candidates.length) return [];
      if (raw) return this.rankPrefix(raw, candidates);
      const defaults = this.application === "nvim" ? [":w", ":q", ":e", ":set", ":terminal"] : ["ls", "cd", "git", "nvim", "rg"];
      return defaults.map(word => candidates.find(item => item.word === word)).filter(Boolean);
    }

    rankPrefix(raw, candidates) {
      const lowered = raw.toLowerCase();
      return candidates.map(candidate => {
        const word = candidate.word.toLowerCase();
        let score = (candidate.priority || this.sourcePriority(candidate.source)) / 100;
        if (word.startsWith(lowered)) score += .7;
        else if (word.includes(lowered)) score += .4;
        else score += Math.max(0, .28 - editDistance(lowered, word) / Math.max(lowered.length, word.length, 1));
        return { ...candidate, score };
      }).filter(candidate => candidate.score >= .45)
        .sort((left, right) => right.score - left.score || left.word.length - right.word.length)
        .slice(0, 6);
    }

    rankWords(raw) {
      if (!raw) return [];
      return this.wordCandidates().map(candidate => {
        const shape = collapse(candidate.word.toLowerCase().replace(/[^a-z]/g, ""));
        const distance = editDistance(raw, shape);
        const normalizer = Math.max(raw.length, shape.length, 1);
        let score = 1 - distance / normalizer + (candidate.priority || this.sourcePriority(candidate.source)) / 180;
        if (raw[0] === shape[0]) score += .14;
        if (raw.at(-1) === shape.at(-1)) score += .1;
        return { ...candidate, score };
      }).sort((left, right) => right.score - left.score).slice(0, 6);
    }

    sourcePriority(source) {
      return { nvim: 44, env: 42, path: 35, screen: 32, english: 30, sandbox: 28 }[source] || 10;
    }

    capture(event) {
      const hit = document.elementFromPoint(event.clientX, event.clientY)?.closest("[data-swipe-key]");
      const letter = hit?.dataset.swipeKey;
      if (letter && this.path.at(-1) !== letter) this.path.push(letter);
      const bounds = this.canvas.getBoundingClientRect();
      this.points.push({ x: event.clientX - bounds.left, y: event.clientY - bounds.top });
      this.draw();
    }

    draw() {
      const scale = window.devicePixelRatio || 1;
      const bounds = this.canvas.getBoundingClientRect();
      this.canvas.width = Math.round(bounds.width * scale);
      this.canvas.height = Math.round(bounds.height * scale);
      const context = this.canvas.getContext("2d");
      context.scale(scale, scale);
      context.clearRect(0, 0, bounds.width, bounds.height);
      if (this.points.length < 2) return;
      context.strokeStyle = "rgba(137,180,250,.84)";
      context.lineWidth = 4;
      context.lineCap = "round";
      context.lineJoin = "round";
      context.shadowColor = "#89b4fa";
      context.shadowBlur = 8;
      context.beginPath();
      context.moveTo(this.points[0].x, this.points[0].y);
      for (const point of this.points.slice(1)) context.lineTo(point.x, point.y);
      context.stroke();
    }

    fadeTrace() {
      setTimeout(() => {
        this.points = [];
        this.draw();
      }, 180);
    }
  }

  function collapse(value) {
    return [...value].filter((letter, index, all) => index === 0 || letter !== all[index - 1]).join("");
  }

  function editDistance(left, right) {
    const row = Array.from({ length: right.length + 1 }, (_, index) => index);
    for (let i = 1; i <= left.length; i++) {
      let diagonal = row[0];
      row[0] = i;
      for (let j = 1; j <= right.length; j++) {
        const previous = row[j];
        row[j] = Math.min(row[j] + 1, row[j - 1] + 1, diagonal + (left[i - 1] === right[j - 1] ? 0 : 1));
        diagonal = previous;
      }
    }
    return row[right.length];
  }

  window.SwipeKeyboard = SwipeKeyboard;
})();
