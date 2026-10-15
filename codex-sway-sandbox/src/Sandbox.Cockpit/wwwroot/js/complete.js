// Shell-aware completion engine for the mobile terminal's smart bar.
//
// Runs entirely client-side: the caller reads the current input line straight
// from the xterm buffer (so it reflects real shell/nvim state) and hands the
// text-before-cursor to analyzeLine(); suggest() then returns ranked candidates
// drawn from bundled linux keywords/commands, per-command argument specs, and
// nvim ex-commands. mergeCommands() folds in the live PATH command list the
// server reports for the attached session.
(() => {
  "use strict";

  // Bash reserved words and common builtins — these lead a command line.
  const KEYWORDS = [
    "if", "then", "else", "elif", "fi", "for", "while", "until", "do", "done",
    "case", "esac", "function", "in", "select", "time", "coproc",
  ];
  const BUILTINS = [
    "cd", "echo", "printf", "pwd", "export", "unset", "alias", "unalias", "source",
    "eval", "exec", "exit", "read", "set", "shopt", "test", "type", "command",
    "history", "jobs", "kill", "wait", "trap", "umask", "ulimit", "local",
    "return", "declare", "let", "readonly", "getopts", "hash", "help",
    "pushd", "popd", "dirs", "bind", "complete", "compgen", "true", "false",
  ];
  // Broad set of everyday programs so suggestions are useful before the live
  // PATH list arrives (and on hosts where it can't be fetched).
  const BASE_COMMANDS = [
    "ls", "ll", "la", "cat", "bat", "tac", "grep", "egrep", "rg", "ag", "find", "fd",
    "sed", "awk", "cut", "tr", "sort", "uniq", "wc", "head", "tail", "tee", "xargs",
    "cp", "mv", "rm", "mkdir", "rmdir", "touch", "ln", "chmod", "chown", "chgrp",
    "stat", "file", "readlink", "realpath", "basename", "dirname", "mktemp",
    "ps", "top", "htop", "btop", "killall", "pkill", "pgrep", "nice", "renice",
    "df", "du", "free", "mount", "umount", "lsblk", "blkid", "fdisk", "mkfs", "sync",
    "tar", "gzip", "gunzip", "zip", "unzip", "xz", "zstd", "7z",
    "curl", "wget", "http", "ssh", "scp", "sftp", "rsync", "ftp", "nc", "ncat", "socat",
    "ping", "ip", "ifconfig", "ss", "netstat", "dig", "nslookup", "host", "traceroute",
    "nmap", "tcpdump", "arp", "route", "iw", "iwctl", "nmcli",
    "git", "gh", "hub", "docker", "podman", "kubectl", "helm", "docker-compose",
    "npm", "npx", "pnpm", "yarn", "bun", "deno", "node", "nvm",
    "python", "python3", "pip", "pip3", "pipx", "poetry", "uv", "ruby", "gem",
    "cargo", "rustc", "rustup", "go", "gofmt", "make", "cmake", "ninja",
    "gcc", "g++", "clang", "clang++", "ld", "gdb", "lldb", "valgrind", "strace", "ltrace",
    "vim", "nvim", "vi", "nano", "emacs", "code", "hx", "micro",
    "less", "more", "man", "info", "tldr", "whatis", "whereis", "which", "apropos", "locate",
    "watch", "timeout", "sleep", "date", "cal", "uptime", "env", "printenv", "export",
    "whoami", "who", "w", "id", "groups", "users", "last", "finger",
    "sudo", "su", "doas", "passwd", "useradd", "usermod", "userdel", "groupadd",
    "systemctl", "journalctl", "systemd-analyze", "loginctl", "hostnamectl", "timedatectl",
    "service", "apt", "apt-get", "dpkg", "pacman", "yay", "paru", "dnf", "yum", "zypper",
    "brew", "snap", "flatpak", "nix", "nix-env", "nix-shell",
    "tmux", "screen", "zellij", "fzf", "jq", "yq", "sqlite3", "psql", "mysql", "redis-cli",
    "clear", "reset", "tput", "stty", "tput", "exit", "logout", "reboot", "poweroff", "shutdown",
    "diff", "patch", "cmp", "colordiff", "delta", "xxd", "hexdump", "od", "strings",
    "base64", "sha256sum", "md5sum", "openssl", "gpg", "ssh-keygen", "ssh-add", "ssh-copy-id",
    "adb", "fastboot", "scrcpy", "wl-copy", "wl-paste", "xclip", "xdotool", "wtype",
  ];

  // Argument specs for high-value commands: subcommands are offered at the
  // first argument slot, flags whenever the token starts with '-'.
  const SPECS = {
    git: {
      subcommands: [
        "add", "am", "apply", "archive", "bisect", "blame", "branch", "bundle",
        "checkout", "cherry-pick", "clean", "clone", "commit", "config", "describe",
        "diff", "fetch", "gc", "grep", "init", "log", "merge", "mv", "pull", "push",
        "rebase", "reflog", "remote", "reset", "restore", "revert", "rm", "shortlog",
        "show", "stash", "status", "submodule", "switch", "tag", "worktree",
        "cherry", "whatchanged", "show-branch", "range-diff", "sparse-checkout",
      ],
      flags: [
        "--all", "--amend", "--no-edit", "--message", "-m", "--force", "-f",
        "--force-with-lease", "--set-upstream", "-u", "--no-verify", "--oneline",
        "--graph", "--stat", "--patch", "-p", "--cached", "--staged", "--hard",
        "--soft", "--mixed", "--dry-run", "-n", "--verbose", "-v", "--quiet", "-q",
        "--branch", "-b", "--track", "--no-ff", "--squash", "--rebase", "--abort",
        "--continue", "--skip", "--onto", "--interactive", "-i", "--depth", "--tags",
      ],
    },
    docker: {
      subcommands: [
        "run", "exec", "ps", "images", "build", "buildx", "pull", "push", "rm", "rmi",
        "stop", "start", "restart", "logs", "inspect", "volume", "network", "compose",
        "system", "attach", "cp", "commit", "tag", "login", "logout", "stats", "top",
        "kill", "pause", "unpause", "port", "rename", "save", "load", "history", "info",
      ],
      flags: [
        "-d", "--detach", "-it", "-i", "-t", "--rm", "--name", "-p", "--publish",
        "-v", "--volume", "-e", "--env", "--env-file", "--network", "--restart",
        "-w", "--workdir", "-u", "--user", "--entrypoint", "-f", "--file", "-a", "--all",
        "--no-cache", "--build-arg", "--platform", "-q", "--quiet", "--force",
      ],
    },
    "docker-compose": {
      subcommands: ["up", "down", "build", "logs", "ps", "exec", "run", "restart", "stop", "start", "pull", "config", "rm"],
      flags: ["-d", "--detach", "--build", "--no-cache", "-f", "--file", "--force-recreate", "-v", "--remove-orphans"],
    },
    npm: {
      subcommands: [
        "install", "i", "ci", "run", "run-script", "start", "test", "build", "publish",
        "init", "uninstall", "remove", "update", "outdated", "audit", "ls", "list",
        "link", "exec", "create", "pack", "version", "login", "whoami", "config", "dedupe",
      ],
      flags: ["--save", "-S", "--save-dev", "-D", "--global", "-g", "--production", "--force", "-f", "--legacy-peer-deps", "--workspace", "-w", "--silent"],
    },
    pnpm: {
      subcommands: ["install", "i", "add", "remove", "run", "test", "build", "start", "update", "publish", "exec", "dlx", "why", "list", "outdated"],
      flags: ["--save-dev", "-D", "--global", "-g", "--filter", "-r", "--recursive", "--frozen-lockfile"],
    },
    yarn: {
      subcommands: ["install", "add", "remove", "run", "test", "build", "start", "upgrade", "publish", "why", "list", "workspaces", "dlx"],
      flags: ["--dev", "-D", "--global", "--frozen-lockfile", "--production"],
    },
    cargo: {
      subcommands: [
        "build", "run", "test", "check", "bench", "doc", "new", "init", "add", "remove",
        "update", "publish", "install", "uninstall", "clean", "fmt", "clippy", "tree",
        "search", "fix", "vendor", "metadata", "generate-lockfile",
      ],
      flags: ["--release", "-r", "--all-features", "--no-default-features", "--features", "-F", "--target", "--workspace", "--bin", "--lib", "--example", "-p", "--package", "--verbose", "-v", "--quiet", "-q"],
    },
    go: {
      subcommands: ["build", "run", "test", "get", "install", "mod", "fmt", "vet", "generate", "clean", "doc", "env", "list", "tool", "work", "version"],
      flags: ["-v", "-o", "-race", "-count", "-run", "-bench", "-cover", "-tags", "-ldflags", "-mod"],
    },
    systemctl: {
      subcommands: [
        "start", "stop", "restart", "reload", "status", "enable", "disable", "mask",
        "unmask", "daemon-reload", "list-units", "list-unit-files", "is-active",
        "is-enabled", "is-failed", "cat", "show", "edit", "kill", "reset-failed",
      ],
      flags: ["--user", "--system", "--now", "--all", "--failed", "-a", "--no-pager", "--type", "-t", "--state"],
    },
    journalctl: {
      subcommands: [],
      flags: ["-u", "--unit", "--user-unit", "-f", "--follow", "-n", "--lines", "-b", "--boot", "-p", "--priority", "--since", "--until", "-k", "--dmesg", "-x", "--no-pager", "-r", "--reverse", "--user", "--system"],
    },
    kubectl: {
      subcommands: [
        "get", "describe", "apply", "delete", "create", "edit", "logs", "exec",
        "scale", "rollout", "port-forward", "config", "cluster-info", "top", "explain",
        "run", "expose", "set", "patch", "label", "annotate", "cp", "attach", "wait",
      ],
      flags: ["-n", "--namespace", "-A", "--all-namespaces", "-o", "--output", "-l", "--selector", "-f", "--filename", "-w", "--watch", "--context", "-c", "--container", "-it"],
    },
    apt: {
      subcommands: ["install", "remove", "purge", "update", "upgrade", "full-upgrade", "search", "show", "list", "autoremove", "autoclean", "clean", "policy", "depends"],
      flags: ["-y", "--yes", "-q", "--no-install-recommends", "--reinstall", "-f", "--fix-broken", "--simulate", "-s"],
    },
    "apt-get": {
      subcommands: ["install", "remove", "purge", "update", "upgrade", "dist-upgrade", "autoremove", "clean", "source", "build-dep"],
      flags: ["-y", "--yes", "-q", "--no-install-recommends", "--reinstall", "-f", "--fix-broken", "-s"],
    },
    pacman: {
      subcommands: [],
      flags: ["-S", "-Syu", "-Sy", "-Ss", "-Si", "-R", "-Rns", "-Rs", "-Q", "-Qi", "-Qs", "-Qe", "-Ql", "-U", "-Sc", "-Scc", "--noconfirm", "--needed"],
    },
    systemd: { subcommands: [], flags: [] },
    make: { subcommands: [], flags: ["-j", "-C", "-f", "-k", "-n", "--dry-run", "-B", "--always-make", "-s", "--silent"] },
    tar: { subcommands: [], flags: ["-x", "-c", "-t", "-z", "-j", "-J", "-v", "-f", "-C", "--exclude", "-a", "-r", "-u", "-p"] },
    ssh: { subcommands: [], flags: ["-i", "-p", "-L", "-R", "-D", "-N", "-f", "-t", "-T", "-v", "-A", "-X", "-Y", "-C", "-o", "-J", "-q"] },
    curl: { subcommands: [], flags: ["-X", "-H", "-d", "--data", "-F", "-o", "-O", "-L", "-s", "-S", "-i", "-I", "-k", "-u", "--json", "-A", "-b", "-c", "-v"] },
  };

  // nvim/ex commands offered when the line is a ':' command (also useful in vi).
  const EX_COMMANDS = [
    "w", "w!", "wq", "wq!", "wa", "wall", "x", "xa", "xall", "q", "q!", "qa", "qa!",
    "qall", "quit", "quitall", "write", "wqall", "e", "e!", "edit", "ene", "enew",
    "sp", "split", "vs", "vsp", "vsplit", "new", "vnew", "close", "only", "on",
    "b", "bn", "bnext", "bp", "bprevious", "bd", "bdelete", "buffer", "bfirst", "blast", "ls",
    "tabnew", "tabclose", "tabn", "tabnext", "tabp", "tabprevious", "tabo", "tabonly",
    "noh", "nohlsearch", "set", "setlocal", "syntax", "colorscheme", "colo", "highlight",
    "read", "r", "source", "so", "make", "grep", "vimgrep", "sort", "s", "substitute",
    "g", "global", "v", "normal", "norm", "terminal", "term", "help", "h",
    "diffthis", "diffoff", "diffsplit", "cd", "lcd", "pwd", "put", "delete", "move", "copy", "t", "y",
    "earlier", "later", "undo", "redo", "reg", "registers", "marks", "jumps", "changes",
    "PlugInstall", "PlugUpdate", "PlugClean", "PlugStatus", "Telescope", "Mason", "LspInfo",
    "Lazy", "TSUpdate", "TSInstall", "Format", "Git", "Gdiff", "Gblame",
  ];
  const EX_COMMON = ["w", "wq", "q", "q!", "x", "e", "vs", "sp", "bn", "bp", "noh", "wa"];

  // The live command universe: bundled names plus any PATH commands merged in.
  let commandList = [];
  const rebuild = extra => {
    const set = new Set([...KEYWORDS, ...BUILTINS, ...BASE_COMMANDS, ...Object.keys(SPECS), ...extra]);
    commandList = [...set];
  };
  rebuild([]);
  let merged = [];
  const mergeCommands = names => {
    if (!Array.isArray(names)) return;
    merged = [...new Set([...merged, ...names.filter(name => typeof name === "string" && name && !name.includes("/"))])];
    rebuild(merged);
  };

  // Locate the end of a shell prompt so we only complete what the user typed.
  const PROMPT_DELIMS = ["❯ ", "➜ ", "» ", "› ", "$ ", "# ", "% "];
  function promptEnd(before) {
    let end = -1;
    for (const delim of PROMPT_DELIMS) {
      const index = before.lastIndexOf(delim);
      if (index >= 0 && index + delim.length > end) end = index + delim.length;
    }
    return end;
  }

  // Break the text-before-cursor into a completion context, or null when the
  // line has no shell prompt and is not an ex command (nothing worth suggesting).
  function analyzeLine(before) {
    if (typeof before !== "string") return null;
    let mode, segment;
    const end = promptEnd(before);
    if (end >= 0) {
      mode = "shell";
      segment = before.slice(end);
    } else {
      const trimmed = before.replace(/^\s+/, "");
      if (!trimmed.startsWith(":")) return null;
      mode = "ex";
      segment = trimmed.slice(1);
    }
    const endsWithSpace = segment === "" || /\s$/.test(segment);
    const compact = segment.trim();
    const parts = compact.length ? compact.split(/\s+/) : [];
    const token = endsWithSpace ? "" : (parts[parts.length - 1] ?? "");
    const tokenIndex = endsWithSpace ? parts.length : Math.max(0, parts.length - 1);
    return { mode, program: parts[0] ?? "", token, tokenIndex };
  }

  function rank(candidates, token) {
    const unique = [...new Set(candidates)];
    unique.sort((a, b) => {
      const ap = a.startsWith(token) ? 0 : 1;
      const bp = b.startsWith(token) ? 0 : 1;
      if (ap !== bp) return ap - bp;
      if (a.length !== b.length) return a.length - b.length;
      return a < b ? -1 : a > b ? 1 : 0;
    });
    return unique.map(word => ({ word }));
  }

  function suggest(analysis) {
    if (!analysis) return [];
    const token = analysis.token;
    const lower = token.toLowerCase();
    const starts = list => list.filter(word => word.toLowerCase().startsWith(lower));

    if (analysis.mode === "ex") {
      if (analysis.tokenIndex > 0) return []; // arguments to an ex command
      if (!token) return EX_COMMON.map(word => ({ word }));
      return rank(starts(EX_COMMANDS), token).slice(0, 14);
    }

    // Completing the command itself.
    if (analysis.tokenIndex === 0) {
      if (token.length < 1) return [];
      return rank(starts(commandList), token).slice(0, 14);
    }

    const spec = SPECS[analysis.program];
    if (token.startsWith("-")) {
      return rank(starts(spec?.flags ?? []), token).slice(0, 14);
    }
    if (spec && analysis.tokenIndex === 1 && spec.subcommands?.length) {
      return rank(starts(spec.subcommands), token).slice(0, 14);
    }
    return [];
  }

  window.CockpitComplete = { analyzeLine, suggest, mergeCommands };
})();
