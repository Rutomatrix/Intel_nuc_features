/**
 * WebTerminal — config.js
 * Merges config.json with .env overrides and resolves the shell binary.
 */

'use strict';

const os   = require('os');
const path = require('path');
const fs   = require('fs');

// Load base config from JSON
const configPath = path.join(__dirname, '..', 'config', 'config.json');
let base = {};
try {
  base = JSON.parse(fs.readFileSync(configPath, 'utf8'));
} catch (e) {
  console.warn('[config] config.json not found, using defaults.');
}

// ── Resolve shell ───────────────────────────────────────────────────────────
function resolveShell() {
  // 1. Explicit override via env or config
  if (process.env.SHELL_PATH) return process.env.SHELL_PATH;
  if (base.shell)             return base.shell;

  const platform = process.platform;

  if (platform === 'win32') {
    // Prefer PowerShell, fall back to cmd
    const ps = 'powershell.exe';
    const cmd = 'cmd.exe';
    return ps; // powershell is available on all modern Windows
  }

  // Linux / macOS / Raspberry Pi
  // Honour $SHELL env if set on the system
  if (process.env.SHELL) return process.env.SHELL;

  // Common fallback chain
  const candidates = ['/bin/bash', '/usr/bin/bash', '/bin/sh'];
  for (const c of candidates) {
    if (fs.existsSync(c)) return c;
  }
  return '/bin/sh';
}

// ── Resolve working directory ───────────────────────────────────────────────
function resolveWorkingDir() {
  const dir = process.env.WORKING_DIR || base.workingDirectory || os.homedir();
  // Ensure it exists; fall back to home
  if (dir && fs.existsSync(dir)) return dir;
  return os.homedir();
}

// ── Resolve shell args ──────────────────────────────────────────────────────
function resolveShellArgs(shell) {
  if (base.shellArgs && base.shellArgs.length) return base.shellArgs;
  if (process.platform === 'win32') {
    if (shell.toLowerCase().includes('powershell')) return [];
    return []; // cmd.exe needs no args
  }
  return []; // bash / zsh: no args needed for interactive login
}

const resolvedShell = resolveShell();

// ── Resolve per-terminal overrides ──────────────────────────────────────────
// Each entry in terminalPaths can override shell/shellArgs/workingDirectory
// for its specific endpoint. Missing keys fall back to global defaults.
const rawTerminalPaths = base.terminalPaths || {};
const terminalPaths = {};
for (const [key, cfg] of Object.entries(rawTerminalPaths)) {
  const tShell = cfg.shell || resolvedShell;
  const configuredDir = cfg.workingDirectory;
  const dirIsValid = configuredDir && fs.existsSync(configuredDir);

  if (configuredDir && !dirIsValid) {
    // Do NOT silently substitute the home directory here — that would
    // widen a misconfigured terminal's scope instead of narrowing it.
    console.warn(
      `[config] WARNING: terminalPaths.${key}.workingDirectory ` +
      `"${configuredDir}" does not exist. This terminal will fall back to ` +
      `${resolveWorkingDir()} until the path is fixed in config/config.json.`
    );
  }

  terminalPaths[key] = {
    label:            cfg.label || key,
    shell:            tShell,
    shellArgs:        cfg.shellArgs || resolveShellArgs(tShell),
    workingDirectory: dirIsValid ? configuredDir : resolveWorkingDir()
  };
}

module.exports = {
  port:            parseInt(process.env.PORT || base.port || 3000, 10),
  shell:           resolvedShell,
  resolvedShell,
  shellArgs:       resolveShellArgs(resolvedShell),
  workingDirectory: resolveWorkingDir(),
  theme:           process.env.THEME     || base.theme      || 'dark',
  fontSize:        parseInt(process.env.FONT_SIZE || base.fontSize || 14, 10),
  fontFamily:      base.fontFamily       || "'JetBrains Mono', 'Fira Code', monospace",
  scrollback:      base.scrollback       || 5000,
  allowedCommands: base.allowedCommands  || [],
  blockedCommands: base.blockedCommands  || [],
  maxSessions:     parseInt(process.env.MAX_SESSIONS || base.maxSessions || 10, 10),
  sessionTimeout:  base.sessionTimeout   || 3600000,
  title:           process.env.APP_TITLE || base.title || 'WebTerminal',

  // ── Per-terminal path configuration ──────────────────────────────────────
  // Keys must match the URL slugs: terminal_1, terminal_2
  // Each entry defines label, shell, shellArgs, and workingDirectory for
  // that endpoint's backend connection.
  terminalPaths
};
