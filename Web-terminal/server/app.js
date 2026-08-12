/**
 * WebTerminal — app.js
 * Main entry point: starts Express + Socket.IO server,
 * serves static client files, and wires up terminal sessions.
 *
 * ── Dual-terminal routing ────────────────────────────────────────────────
 * Two named URL endpoints are supported:
 *
 *   GET /terminal_1  → serves the UI; client connects to Socket.IO namespace "/terminal_1"
 *   GET /terminal_2  → serves the UI; client connects to Socket.IO namespace "/terminal_2"
 *
 * Each namespace spawns PTY sessions using the shell / workingDirectory
 * configured for that terminal slot in config/config.json → "terminalPaths".
 *
 * To change which backend path a terminal uses, edit config/config.json:
 *   "terminalPaths": {
 *     "terminal_1": { "workingDirectory": "/path/to/terminal1", ... },
 *     "terminal_2": { "workingDirectory": "/path/to/terminal2", ... }
 *   }
 * ────────────────────────────────────────────────────────────────────────
 */

'use strict';

require('dotenv').config();
const fs         = require('fs');
const express    = require('express');
const http       = require('http');
const path       = require('path');
const { Server } = require('socket.io');
const chalk      = require('chalk');

const config      = require('./config');
const terminalMgr = require('./terminalManager');

// ── Bootstrap ──────────────────────────────────────────────────────────────
const app    = express();
const server = http.createServer(app);
const io     = new Server(server, {
  cors:       { origin: '*' },
  transports: ['websocket', 'polling']
});

const PORT = config.port;

// ── Static Files ───────────────────────────────────────────────────────────
app.use(express.static(path.join(__dirname, '..', 'client')));

// ── Health-check ───────────────────────────────────────────────────────────
app.get('/health', (_req, res) =>
  res.json({ status: 'ok', sessions: terminalMgr.count() })
);

// ── Client config (non-sensitive subset) ───────────────────────────────────
app.get('/api/config', (_req, res) => {
  res.json({
    theme:      config.theme,
    fontSize:   config.fontSize,
    fontFamily: config.fontFamily,
    scrollback: config.scrollback,
    title:      config.title
  });
});

// ── Terminal endpoint routes ────────────────────────────────────────────────
// Each route serves the same index.html but injects a small inline script
// that tells the client JS which Socket.IO namespace to connect to.
//
// HOW ROUTING WORKS:
//   The injected script sets window.__TERMINAL_ID__ to "terminal_1" or
//   "terminal_2". client/js/app.js reads this value and connects to the
//   matching Socket.IO namespace ("/terminal_1" or "/terminal_2").
//   Each namespace is completely independent — no shared state.
//
// TO ADD A NEW TERMINAL ENDPOINT:
//   1. Add its key to TERMINAL_IDS below.
//   2. Add a matching entry in config/config.json → "terminalPaths".
// ─────────────────────────────────────────────────────────────────────────

// ▼▼▼  CONFIGURABLE: list of terminal endpoint slugs  ▼▼▼
const TERMINAL_IDS = ['terminal_1', 'terminal_2', 'terminal_3'];
// ▲▲▲  Add more strings here to expose more endpoints  ▲▲▲

const clientDir = path.join(__dirname, '..', 'client');
const indexFile = path.join(clientDir, 'index.html');

TERMINAL_IDS.forEach((termId) => {
  const termCfg = config.terminalPaths[termId] || {};
  const label   = termCfg.label || termId;

  app.get(`/${termId}`, (_req, res) => {
    let html = fs.readFileSync(indexFile, 'utf8');

    // Inject terminal identity before </head> so app.js can read it on load
    const injection = `
  <script>
    /* Injected by server/app.js — do not edit here.
       To change which backend this terminal uses, edit config/config.json → terminalPaths.
       client/js/app.js reads window.__TERMINAL_ID__ to pick the Socket.IO namespace. */
    window.__TERMINAL_ID__    = ${JSON.stringify(termId)};
    window.__TERMINAL_LABEL__ = ${JSON.stringify(label)};
  </script>`;

    html = html.replace('</head>', injection + '\n</head>');
    res.setHeader('Content-Type', 'text/html');
    res.send(html);
  });

  const cwd = (termCfg.workingDirectory) || config.workingDirectory;
  console.log(chalk.gray(`  → Route /${termId}  [cwd: ${cwd}]`));
});

// ── Socket.IO namespace factory ────────────────────────────────────────────
// Creates one Socket.IO namespace per terminal endpoint.
// Each namespace has its own pool of PTY sessions, isolated from the other.
//
// Session keys are prefixed with the terminal ID (e.g. "terminal_1:<socketId>")
// to guarantee no collisions even if two clients happen to share the same
// socket ID across different namespaces.
// ─────────────────────────────────────────────────────────────────────────
function buildNamespace(termId) {
  // Per-terminal overrides; fall back to global config
  const termCfg   = config.terminalPaths[termId] || {};
  const shell      = termCfg.shell            || config.resolvedShell;
  const shellArgs  = termCfg.shellArgs        || config.shellArgs;
  const cwd        = termCfg.workingDirectory || config.workingDirectory;

  const nsp = io.of(`/${termId}`);  // e.g. "/terminal_1"

  nsp.on('connection', (socket) => {
    const clientIP   = socket.handshake.address;
    // Namespace-scoped key avoids collisions between terminal_1 and terminal_2
    const sessionKey = `${termId}:${socket.id}`;

    console.log(chalk.green(
      `[+] [${termId}] Client connected: ${socket.id} (${clientIP})`
    ));

    // Check global session cap
    if (terminalMgr.count() >= config.maxSessions) {
      socket.emit('error', 'Maximum concurrent sessions reached. Try again later.');
      socket.disconnect(true);
      return;
    }

    let pty = null;

    // ── Create terminal ──────────────────────────────────────────────────
    socket.on('create', (opts = {}) => {
      if (pty) return;

      try {
        pty = terminalMgr.create(sessionKey, {
          cols:      opts.cols || 80,
          rows:      opts.rows || 24,
          shell,
          shellArgs,
          cwd
        });

        pty.onData((data) => socket.emit('output', data));

        pty.onExit(({ exitCode }) => {
          console.log(chalk.yellow(
            `[~] [${termId}] PTY exited (${socket.id}), code=${exitCode}`
          ));
          socket.emit('exit', exitCode);
          terminalMgr.destroy(sessionKey);
          pty = null;
        });

        socket.emit('ready', { shell });
        console.log(chalk.cyan(
          `[T] [${termId}] Terminal created for ${socket.id} [${shell}] cwd=${cwd}`
        ));
      } catch (err) {
        console.error(chalk.red(`[!] [${termId}] PTY creation failed:`), err.message);
        socket.emit('error', `Failed to start terminal: ${err.message}`);
      }
    });

    // ── Browser → PTY input ──────────────────────────────────────────────
    socket.on('input', (data) => {
      if (!pty) return;

      if (config.blockedCommands.length && typeof data === 'string') {
        const trimmed = data.trim();
        const blocked = config.blockedCommands.some((cmd) => trimmed.includes(cmd));
        if (blocked) {
          socket.emit('output', '\r\n\x1b[31m[WebTerminal] Command blocked by policy.\x1b[0m\r\n');
          return;
        }
      }

      try { pty.write(data); } catch (e) { /* PTY may have closed */ }
    });

    // ── Terminal resize ──────────────────────────────────────────────────
    socket.on('resize', ({ cols, rows }) => {
      if (!pty) return;
      try {
        pty.resize(
          Math.max(1, Math.min(cols, 500)),
          Math.max(1, Math.min(rows, 200))
        );
      } catch (e) { /* ignore */ }
    });

    // ── Disconnect ───────────────────────────────────────────────────────
    socket.on('disconnect', () => {
      console.log(chalk.red(`[-] [${termId}] Client disconnected: ${socket.id}`));
      terminalMgr.destroy(sessionKey);
      pty = null;
    });
  });

  return nsp;
}

// Register a Socket.IO namespace for every configured terminal endpoint
TERMINAL_IDS.forEach(buildNamespace);

// ── Start Server ───────────────────────────────────────────────────────────
server.listen(PORT, () => {
  console.log(chalk.bold.green('\n  WebTerminal is running!'));
  console.log(chalk.white(`  → http://localhost:${PORT}`));
  TERMINAL_IDS.forEach((id) => {
    console.log(chalk.white(`  → http://localhost:${PORT}/${id}`));
  });
  console.log(chalk.gray(`  → Shell: ${config.resolvedShell}`));
  console.log(chalk.gray(`  → Platform: ${process.platform}\n`));
});

// Graceful shutdown
process.on('SIGINT',  () => shutdown('SIGINT'));
process.on('SIGTERM', () => shutdown('SIGTERM'));

function shutdown(signal) {
  console.log(chalk.yellow(`\n[!] ${signal} received — shutting down…`));
  terminalMgr.destroyAll();
  server.close(() => process.exit(0));
}
