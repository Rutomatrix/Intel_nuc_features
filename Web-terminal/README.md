# WebTerminal

A production-ready, browser-based terminal access system built with Node.js, xterm.js, and Socket.IO. Works on **Windows**, **Linux**, and **Raspberry Pi (ARM)** with zero configuration.

---

## ✨ Features

| Feature | Details |
|---|---|
| **Real PTY sessions** | `node-pty` spawns a genuine shell (bash / zsh / cmd / PowerShell) |
| **Multi-tab** | Open unlimited terminal tabs, each with its own session |
| **xterm.js rendering** | Full 256-colour, Unicode, hyperlink support |
| **Dark / light themes** | Toggle at runtime, full xterm palette swap |
| **Font-size control** | Adjust in-browser, fits terminal to new size |
| **Fullscreen mode** | One click or F11 |
| **Search** | Built-in xterm search addon (Ctrl+F) |
| **Resize handling** | Terminal reflows perfectly on window resize |
| **WebSocket comms** | Low-latency Socket.IO transport |
| **Reconnect** | Reconnect button on session exit / disconnect |
| **Config file** | `config/config.json` + `.env` overrides |
| **Command blocking** | Optional list of blocked command strings |
| **Session cap** | Configurable max concurrent sessions |
| **Cross-platform** | Windows (ConPTY), Linux, macOS, Raspberry Pi |

---

## 📦 Project Structure

```
webterminal/
├── client/
│   ├── index.html          # Single-page application shell
│   ├── css/
│   │   └── style.css       # Full UI stylesheet with dark/light themes
│   └── js/
│       └── app.js          # Frontend logic (tabs, xterm, socket, shortcuts)
├── config/
│   └── config.json         # Main configuration file
├── server/
│   ├── app.js              # Express + Socket.IO entry point
│   ├── config.js           # Config loader (JSON + .env merge)
│   └── terminalManager.js  # PTY session lifecycle manager
├── .env.example            # Example environment variables
├── package.json
└── README.md
```

---

## 🚀 Quick Start

### Prerequisites

- **Node.js ≥ 14** (LTS recommended)
- On Linux/macOS: `python3` and `make` (for `node-pty` native build)
- On Windows: [windows-build-tools](https://www.npmjs.com/package/windows-build-tools) or Visual Studio Build Tools
- **On Linux (Raspberry Pi / Linux laptop) — required for full workspace
  sandboxing:** `bubblewrap`
  ```bash
  sudo apt update && sudo apt install -y bubblewrap
  ```
  Without it, terminals still work, but only the weaker shell-level `cd`
  guard is active (see [Security Notes](#-security-notes)) — the server
  will log a warning at startup if this is the case.

### Install & Run

```bash
# 1. Clone or extract the project
cd webterminal

# 2. Install dependencies (run this fresh on the target machine — node-pty
#    is a native module and a node_modules folder built on one OS/arch
#    will NOT work on another, e.g. Windows dev machine → Raspberry Pi)
npm install

# 3. Start the server
npm start
```

Open your browser at **http://localhost:3000**

---

## ⚙️ Configuration

### `config/config.json`

```jsonc
{
  "port": 3000,              // Listening port
  "shell": "",               // Shell binary — blank = auto-detect
  "shellArgs": [],           // Extra args passed to shell
  "workingDirectory": "",    // Starting directory — blank = user home
  "theme": "dark",           // "dark" | "light"
  "fontSize": 14,            // Default terminal font size (px)
  "fontFamily": "'JetBrains Mono', monospace",
  "scrollback": 5000,        // Lines of scrollback
  "blockedCommands": [       // Strings that trigger a block (best-effort)
    "rm -rf /",
    "mkfs"
  ],
  "maxSessions": 10,         // Max concurrent PTY sessions
  "sessionTimeout": 3600000, // ms — for future idle timeout support
  "title": "WebTerminal"     // Browser tab title
}
```

### Environment Variables (`.env`)

Copy `.env.example` to `.env` and edit as needed:

```bash
PORT=3000
SHELL_PATH=           # e.g. /bin/zsh or powershell.exe
WORKING_DIR=          # e.g. /home/pi
THEME=dark
FONT_SIZE=14
APP_TITLE=WebTerminal
MAX_SESSIONS=10
```

Environment variables override `config.json` values.

---

## 🖥️ Platform Notes

### Linux / Raspberry Pi

Works out of the box. The server auto-detects `/bin/bash` or falls back to `/bin/sh`.

```bash
# Raspberry Pi: ensure build tools are present
sudo apt-get install -y python3 make g++
npm install
npm start
```

### Windows

The server spawns PowerShell by default. To use cmd:

```json
{ "shell": "cmd.exe" }
```

node-pty uses ConPTY on modern Windows 10/11 for full compatibility.

### macOS

Auto-detects `$SHELL` (usually `/bin/zsh`). Works without any extra config.

---

## ⌨️ Keyboard Shortcuts

| Shortcut | Action |
|---|---|
| `Ctrl+Shift+T` | New terminal tab |
| `Ctrl+W` | Close active tab |
| `Ctrl+F` | Open search bar |
| `F11` | Toggle fullscreen |

---

## 🔒 Security Notes

- **No authentication** is included by default. For production use, place behind a reverse proxy (nginx, Caddy) with HTTP Basic Auth or OAuth.
- `blockedCommands` is a best-effort, substring-based input filter — not a security boundary on its own.
- Bind to `127.0.0.1` if you only need local access by setting the host in `app.js`.
- Consider running the Node process under a restricted user account.

### Workspace sandboxing (directory-escape protection)

Every terminal session is confined to its configured `workingDirectory`
(`config/config.json` → `terminalPaths.<id>.workingDirectory`) using two
layers, implemented in `server/sandbox.js` and `server/shellGuard.js`:

1. **Kernel-level jail (the real security boundary, Linux only).**
   Each PTY is spawned inside a fresh Linux mount namespace via
   [`bubblewrap`](https://github.com/containers/bubblewrap) (`bwrap`). That
   namespace contains **only**:
   - the configured workspace directory, bound read-write at its own real
     (symlink-resolved) path, and
   - a small read-only set of system directories (`/usr`, `/bin`, `/sbin`,
     `/lib`, `/lib64`, `/etc`, `/opt`) needed for ordinary tools (bash,
     coreutils, python, git, …) to keep working.

   No other path on the host — other users' home directories, `/root`,
   the real `/tmp`, other terminals' workspaces, project source living
   elsewhere — exists inside that namespace. This isn't a permission
   check that can be reasoned around; those paths are simply absent from
   the filesystem the sandboxed shell can see. That's what makes it
   effective against `cd ..`, absolute paths, `~`, environment-variable
   tricks, chained `../../..`, and symlinks that point outside the bound
   paths — including from non-shell escapes like a Python script calling
   `os.chdir()`, which no amount of string-matching on shell input could
   ever catch.

   **Requires:** `bubblewrap` installed on the host (`sudo apt install
   bubblewrap` on Debian/Ubuntu/Raspberry Pi OS) and unprivileged user
   namespaces enabled (the default on current kernels; some hardened
   configs disable them via `kernel.unprivileged_userns_clone=0`). At
   startup, `sandbox.js` actually *runs* a trivial sandbox once to verify
   this works — it doesn't just check that the `bwrap` binary exists — so
   it never silently assumes protection it doesn't have.

   If `bwrap` isn't available or the preflight check fails, the server
   logs a clear warning and falls back to running unconfined, relying on
   layer 2 alone.

2. **Shell-level guard (friendly UX, bash today).** For bash sessions, a
   generated rc file (`server/shellGuard.js`) redefines `cd` to resolve
   the target with `realpath -m` (collapsing any `../` chain, symlinks,
   `~`, `$VARS`, …) and only allow the move if the result is the
   workspace root or a descendant of it. Anything else prints:

   ```
   Access denied: Navigation outside the allowed workspace is not permitted.
   ```

   and the shell's directory never actually changes. `HOME`, `PWD`, and
   `OLDPWD` are also pinned/cleared so `cd ~`, `cd $HOME`, and `cd -`
   can't be used to escape either. This layer is what produces the exact
   message above — the kernel jail alone would just report a raw
   "No such file or directory" for paths that don't exist in the
   namespace, or (for `/usr`, `/etc`, etc., which *do* exist read-only
   inside the jail so tools keep working) would otherwise let `cd`
   silently succeed into them without this guard in place.

   A best-effort equivalent (`writePowerShellGuardProfile`) is generated
   for PowerShell sessions on Windows, since bubblewrap/mount namespaces
   are Linux-only. **On Windows there is currently no kernel-level
   equivalent wired up**, so treat the Windows guard as UX-only, not a
   hard security boundary — if you need enforced isolation on Windows,
   run the terminal's target inside a container or Windows Sandbox
   instead of directly on the host.

**Net effect:** on Linux with `bubblewrap` installed (the expected setup
for Raspberry Pi / Linux laptop targets described in this project), a
user genuinely cannot read or reach anything outside the configured
workspace directory — not by `cd`, not by absolute paths, not by
symlinks, not by spawning Python/other interpreters, not by environment
variables — because those paths don't exist in the process's view of the
filesystem at all.

---

## 🛠️ Development

```bash
# Install nodemon for auto-restart
npm install -g nodemon

# Dev mode
npm run dev
```

---

## 📚 Tech Stack

| Layer | Library |
|---|---|
| Server | Node.js + Express 4 |
| Real-time | Socket.IO 4 |
| Terminal PTY | node-pty 1.x |
| Terminal UI | xterm.js 5 |
| Fit / Search | xterm-addon-fit, xterm-addon-search |
| Config | dotenv |

---

## 🐛 Troubleshooting

**`node-pty` fails to build**
```bash
# Linux
sudo apt-get install -y python3 make g++

# macOS
xcode-select --install

# Windows — run as Administrator
npm install --global windows-build-tools
```

**Port already in use**
```bash
PORT=3001 npm start
# or edit config/config.json → "port": 3001
```

**Terminal appears blank**
- Hard-refresh the browser (Ctrl+Shift+R)
- Check browser console for Socket.IO errors
- Ensure the server is running (`npm start`)

---

## License

MIT
