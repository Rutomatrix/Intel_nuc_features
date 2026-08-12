/**
 * WebTerminal — terminalManager.js
 * Manages a map of active PTY sessions keyed by a namespaced session ID.
 * Handles creation, lookup, and cleanup of node-pty instances.
 *
 * Session keys follow the pattern:  "<terminalId>:<socketId>"
 * e.g. "terminal_1:abc123"  and  "terminal_2:abc123"
 * This ensures sessions from different namespaces never collide, even if
 * two sockets happen to share the same socket ID.
 */

'use strict';

const fs     = require('fs');
const path   = require('path');
const pty    = require('node-pty');
const chalk  = require('chalk');
const config = require('./config');
const sandbox    = require('./sandbox');
const shellGuard = require('./shellGuard');

// Active sessions: sessionKey → pty instance
const sessions = new Map();

// Warn loudly, once, if we're going to be running unconfined on Linux.
let _warnedNoJail = false;

/**
 * Create a new PTY session.
 *
 * @param {string} sessionKey   - Namespaced key, e.g. "terminal_1:<socketId>"
 * @param {object} opts
 * @param {number}   opts.cols       - Terminal columns (default 80)
 * @param {number}   opts.rows       - Terminal rows (default 24)
 * @param {string}   opts.shell      - Shell binary to spawn (overrides global config)
 * @param {string[]} opts.shellArgs  - Args to pass to the shell
 * @param {string}   opts.cwd        - Working directory for this session
 * @returns {pty.IPty}
 */
function create(sessionKey, { cols = 80, rows = 24, shell, shellArgs, cwd } = {}) {
  if (sessions.has(sessionKey)) {
    throw new Error(`Session already exists for ${sessionKey}`);
  }

  // Use caller-supplied overrides first, then fall back to global config
  const resolvedShell     = shell     || config.resolvedShell;
  const resolvedShellArgs = shellArgs || config.shellArgs;
  const resolvedCwd       = cwd       || config.workingDirectory;

  if (!resolvedCwd || !fs.existsSync(resolvedCwd)) {
    throw new Error(`Configured working directory does not exist: ${resolvedCwd}`);
  }
  const realWorkspace = fs.realpathSync(resolvedCwd);

  // ── Workspace confinement ────────────────────────────────────────────────
  // Layer 1 (real security boundary): sandbox.jail() spawns the shell inside
  //   a Linux mount namespace (via bubblewrap) that contains ONLY this
  //   workspace and a minimal read-only set of system directories. Nothing
  //   else on the host exists inside it, so no traversal technique can
  //   reach it — this is enforced by the kernel, not by string-matching.
  // Layer 2 (UX): shellGuard writes an rc file / profile that overrides
  //   `cd` so ordinary navigation attempts outside the workspace fail with
  //   the friendly "Access denied" message instead of a raw filesystem
  //   error, and so the shell's cwd never actually changes.
  const isWindows = process.platform === 'win32';
  const isBash    = !isWindows && /(^|\/)(bash)$/i.test(resolvedShell);
  const isPwsh    = isWindows && /powershell(\.exe)?$/i.test(resolvedShell);

  let launchArgs = resolvedShellArgs;
  let guardRcPath = null;
  if (isBash) {
    guardRcPath = shellGuard.writeBashGuardRcFile(realWorkspace, sessionKey);
    launchArgs = ['--rcfile', guardRcPath, '-i'];
  } else if (isPwsh) {
    guardRcPath = shellGuard.writePowerShellGuardProfile(realWorkspace, sessionKey);
    launchArgs = ['-NoExit', '-NoLogo', '-File', guardRcPath];
  }

  // The rcfile lives under the host's real /tmp, but the sandbox mounts a
  // fresh, empty tmpfs at /tmp — so it must be explicitly bound in, or bash
  // won't be able to read it at all.
  const extraRoBinds = guardRcPath ? [path.dirname(guardRcPath)] : [];

  const { command, args, cwd: jailCwd, sandboxed } =
    sandbox.jail(resolvedShell, launchArgs, realWorkspace, extraRoBinds);

  if (!sandboxed && !isWindows && !_warnedNoJail) {
    _warnedNoJail = true;
    console.warn(chalk.yellow(
      '[!] bubblewrap (bwrap) not found — running WITHOUT the kernel-level ' +
      'workspace jail. Only the shell-level "cd" guard is active, which can ' +
      'be bypassed by non-shell escapes (e.g. a Python script calling ' +
      'os.chdir()). Install bubblewrap for full protection: ' +
      '`sudo apt install bubblewrap` (Debian/Raspberry Pi OS/Ubuntu).'
    ));
  }

  // Build a clean environment for the PTY. HOME/PWD are pinned to the
  // workspace and OLDPWD is stripped so `cd ~`, `cd $HOME`, and `cd -`
  // can never resolve outside it — even before the guard/jail get involved.
  const env = Object.assign({}, process.env, {
    TERM:      'xterm-256color',
    COLORTERM: 'truecolor',
    LANG:      process.env.LANG || 'en_US.UTF-8',
    HOME:      realWorkspace,
    PWD:       realWorkspace
  });
  delete env.OLDPWD;

  if (isWindows) {
    delete env.TERM; // Windows terminals don't use TERM
  }

  const instance = pty.spawn(command, args, {
    name:      'xterm-256color',
    cols,
    rows,
    cwd:       jailCwd,
    env,
    useConpty: isWindows
  });

  sessions.set(sessionKey, instance);
  return instance;
}

/**
 * Retrieve an existing PTY session.
 * @param {string} sessionKey
 * @returns {pty.IPty | undefined}
 */
function get(sessionKey) {
  return sessions.get(sessionKey);
}

/**
 * Destroy a PTY session and clean up.
 * @param {string} sessionKey
 */
function destroy(sessionKey) {
  const instance = sessions.get(sessionKey);
  if (!instance) return;

  try { instance.kill(); } catch (e) { /* Already dead — ignore */ }
  sessions.delete(sessionKey);
}

/**
 * Destroy all active sessions (called on shutdown).
 */
function destroyAll() {
  for (const [id] of sessions) {
    destroy(id);
  }
}

/**
 * Number of active sessions across all namespaces.
 * @returns {number}
 */
function count() {
  return sessions.size;
}

module.exports = { create, get, destroy, destroyAll, count };
