/**
 * WebTerminal — sandbox.js
 * -------------------------------------------------------------------------
 * Kernel-enforced confinement for terminal sessions.
 *
 * This is the PRIMARY security boundary. It does not try to parse or block
 * individual shell commands (string-matching "cd .." etc. can always be
 * defeated — subshells, `python -c "import os; os.chdir('..')"`, aliases,
 * `eval`, symlinks, `$IFS` tricks, and so on). Instead, on Linux, every PTY
 * is spawned inside a fresh mount namespace (via `bubblewrap` / `bwrap`)
 * that simply does not contain any path other than:
 *
 *   - the configured workspace directory itself (bound read-write at its
 *     own real, symlink-resolved absolute path), and
 *   - a small read-only set of system directories (/usr, /bin, /sbin,
 *     /lib, /lib64, /etc, /opt) needed so ordinary tools (bash, coreutils,
 *     python, git, ...) keep working.
 *
 * Nothing else — no other user's home directory, no other terminal's
 * workspace, no /root, no real /tmp contents, no project source living
 * elsewhere on the host — exists inside that namespace. It is not merely
 * hidden or denied by policy; it is absent from the filesystem the
 * sandboxed process can see, so no traversal technique (relative paths,
 * absolute paths, environment variables, `~`, symlinks that resolve
 * outside the bound paths, etc.) can reach it. This is enforced by the
 * kernel, not by JavaScript.
 *
 * If `bwrap` isn't available (non-Linux platforms, or a Linux host where
 * it isn't installed), we fall back to running the shell unconfined and
 * rely solely on the shell-level guard in shellGuard.js. That fallback is
 * clearly reported to the caller (and logged) so it's never silently weak.
 * -------------------------------------------------------------------------
 */

'use strict';

const fs = require('fs');
const path = require('path');
const { execSync, execFileSync } = require('child_process');

// Read-only system paths bound into the sandbox so normal tools still work.
// These contain no project data — only OS binaries/libraries/config.
const RO_SYSTEM_PATHS = ['/usr', '/bin', '/sbin', '/lib', '/lib32', '/lib64', '/etc', '/opt'];

let _bwrapPath; // undefined = not checked yet, null = checked & not found

function locateBwrapBinary() {
  const candidates = ['/usr/bin/bwrap', '/bin/bwrap', '/usr/local/bin/bwrap'];
  for (const c of candidates) {
    if (fs.existsSync(c)) return c;
  }
  try {
    const found = execSync('command -v bwrap 2>/dev/null', { encoding: 'utf8' }).trim();
    return found || null;
  } catch (e) {
    return null;
  }
}

/**
 * Binary presence alone isn't enough — some hosts (notably some hardened
 * or older Raspberry Pi OS images) ship bwrap but have unprivileged user
 * namespaces disabled via `kernel.unprivileged_userns_clone=0` /
 * `user.max_user_namespaces=0`, which makes bwrap fail at runtime. Run a
 * trivial real sandbox once at startup and cache the result so we never
 * silently believe we're confined when we aren't.
 */
function findBwrap() {
  if (_bwrapPath !== undefined) return _bwrapPath;

  const binary = locateBwrapBinary();
  if (!binary) {
    _bwrapPath = null;
    return _bwrapPath;
  }

  try {
    const preflightArgs = ['--unshare-all', '--die-with-parent', '--proc', '/proc', '--dev', '/dev'];
    for (const p of RO_SYSTEM_PATHS) {
      if (fs.existsSync(p)) preflightArgs.push('--ro-bind', p, p);
    }
    preflightArgs.push('--', '/bin/true');
    execFileSync(binary, preflightArgs, { stdio: 'ignore', timeout: 5000 });
    _bwrapPath = binary;
  } catch (e) {
    _bwrapPath = null;
  }
  return _bwrapPath;
}

function buildBwrapArgs(realWorkspace, shell, shellArgs, extraRoBinds) {
  const args = [
    '--unshare-all',   // new mount/PID/UTS/IPC/user namespace
    '--share-net',     // keep networking usable (ssh/curl/apt/git inside the jail)
    '--die-with-parent',
    '--proc', '/proc',
    '--dev', '/dev',
    '--tmpfs', '/tmp', // fresh, empty /tmp — real host /tmp is never exposed
  ];

  for (const p of RO_SYSTEM_PATHS) {
    if (fs.existsSync(p)) args.push('--ro-bind', p, p);
  }

  // Bind any extra individual files (e.g. the generated shell-guard rcfile)
  // AFTER --tmpfs /tmp above, since bwrap applies mounts in argument order
  // and a later bind at the same path wins — otherwise the rcfile would be
  // invisible inside the fresh, empty /tmp we just created.
  for (const p of (extraRoBinds || [])) {
    if (fs.existsSync(p)) args.push('--ro-bind', p, p);
  }

  // Bind the workspace at its OWN real path (read-write) so `pwd`, absolute
  // paths inside the workspace, and any tooling that expects the real path
  // to match the configured one keep working exactly as before.
  args.push('--bind', realWorkspace, realWorkspace);
  args.push('--chdir', realWorkspace);
  args.push('--setenv', 'HOME', realWorkspace);
  args.push('--setenv', 'PWD', realWorkspace);
  args.push('--unsetenv', 'OLDPWD');

  args.push('--');
  args.push(shell, ...shellArgs);
  return args;
}

/**
 * Confine `shell`/`shellArgs` to `workspaceDir`.
 *
 * @param {string} shell
 * @param {string[]} shellArgs
 * @param {string} workspaceDir
 * @param {string[]} [extraRoBinds] - extra individual files/dirs (e.g. a
 *   generated rcfile) to bind read-only into the sandbox, in addition to
 *   the workspace and the standard read-only system directories. Needed
 *   because /tmp inside the sandbox is a fresh, empty tmpfs — anything
 *   written to the host's real /tmp (like shellGuard's rcfile) would
 *   otherwise be invisible inside the jail.
 * @returns {{command:string, args:string[], cwd:string, sandboxed:boolean, realWorkspace:string}}
 */
function jail(shell, shellArgs, workspaceDir, extraRoBinds) {
  if (!fs.existsSync(workspaceDir)) {
    throw new Error(`Configured working directory does not exist: ${workspaceDir}`);
  }
  const realWorkspace = fs.realpathSync(workspaceDir);

  const bwrapPath = process.platform === 'linux' ? findBwrap() : null;

  if (!bwrapPath) {
    return {
      command: shell,
      args: shellArgs,
      cwd: realWorkspace,
      sandboxed: false,
      realWorkspace
    };
  }

  return {
    command: bwrapPath,
    args: buildBwrapArgs(realWorkspace, shell, shellArgs, extraRoBinds),
    cwd: realWorkspace,
    sandboxed: true,
    realWorkspace
  };
}

module.exports = { jail, findBwrap, RO_SYSTEM_PATHS };
