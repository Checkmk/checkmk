/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 *
 * Sudo bridge — reuses the `cmk.omdAuth` keepalive terminal's authenticated
 * sudo session for subsequent OMD queries. Avoids re-prompting the user for
 * every sudo-requiring operation when `tty_tickets` is enforced.
 *
 * Mechanism:
 * 1. `cmk.omdAuth` is redesigned so its shell returns to an interactive prompt
 *    after auth (keepalive runs as a backgrounded subshell).
 * 2. We send commands via `Terminal.sendText()`. The shell reads them as if
 *    typed by the user — no new TTY, no new sudo prompt.
 * 3. Output can't be captured directly from a VS Code terminal, so the shell
 *    writes each command's stdout/stderr + exit code to files in the bridge
 *    directory (see `privateDirPath`). Only the command itself runs as root, the
 *    files are the user's. We poll for `<id>.done` and read the files.
 */
import * as crypto from 'crypto'
import * as fs from 'fs'
import * as path from 'path'
import * as vscode from 'vscode'

import { shellEscape } from '../core/config'
import { log, notifyError } from '../core/log'
import { privateDirPath, usablePrivateDir } from './privateDir'

export const BRIDGE_DIR = privateDirPath('cmk-omd-bridge')
export const KEEPALIVE_READY = path.join(BRIDGE_DIR, 'keepalive.ready')

let _keepaliveTerm: vscode.Terminal | null = null

/**
 * Tail of the bridge command queue. The keepalive shell is a single shared
 * TTY, so two `sendText()` commands dispatched concurrently end up queued in
 * the pty input buffer — the shell still runs them one after another, but each
 * `runInKeepaliveTerminal()` call polls for its own sentinel with its own
 * deadline. A command stuck behind a slow one (e.g. the OMD section refresh
 * behind a long `omd start`/`rm`) sees its short deadline elapse while it is
 * still buffered, the bridge reports a spurious timeout, and the caller falls
 * back to a fresh `sudo` task in a new TTY — which re-prompts for the password
 * under tty_tickets (CMK-35796). Chaining each command onto the previous one
 * keeps a single command driving the shell at a time and starts each
 * command's deadline only once it is actually dispatched.
 */
let _bridgeChain: Promise<unknown> = Promise.resolve()

export function setKeepaliveTerminal(term: vscode.Terminal | null): void {
  _keepaliveTerm = term
}

export function getKeepaliveTerminal(): vscode.Terminal | null {
  return _keepaliveTerm
}

export function hasKeepalive(): boolean {
  return _keepaliveTerm !== null && fs.existsSync(KEEPALIVE_READY)
}

/**
 * Send `inner` (executed as `sudo sh -c "…"`) to the keepalive terminal, and
 * then `after`, which runs as the user, e.g. to write a file.
 * Waits for completion via a sentinel file; returns captured output + rc of `inner`.
 * Returns null if there's no keepalive or the command times out.
 *
 * Bridge commands are serialized: each call is chained onto the previous one
 * so only a single command drives the shared keepalive shell at a time (see
 * `_bridgeChain`).
 */
export function runInKeepaliveTerminal(
  inner: string,
  timeoutMs = 30_000,
  after = ''
): Promise<{ output: string; exitCode: number } | null> {
  const result = _bridgeChain.then(() => dispatchBridgeCommand(inner, timeoutMs, after))
  // Keep the chain alive even if this command rejects, so a single failure
  // doesn't wedge every subsequent bridge command.
  _bridgeChain = result.catch(() => undefined)
  return result
}

async function dispatchBridgeCommand(
  inner: string,
  timeoutMs: number,
  after: string
): Promise<{ output: string; exitCode: number } | null> {
  const term = _keepaliveTerm
  if (!term) return null
  if (!fs.existsSync(KEEPALIVE_READY)) return null

  if (!usablePrivateDir(BRIDGE_DIR)) return null
  const id = crypto.randomUUID()
  const outPath = path.join(BRIDGE_DIR, `${id}.out`)
  const rcPath = path.join(BRIDGE_DIR, `${id}.rc`)
  const donePath = path.join(BRIDGE_DIR, `${id}.done`)

  // Escape for inclusion inside `sudo sh -c "…"`. Only that part runs as root: the user's shell
  // writes the files, so that root opens none in a directory that could be another user's.
  const escaped = inner.replace(/\\/g, '\\\\').replace(/"/g, '\\"').replace(/\$/g, '\\$')
  const wrapped = [
    `sudo sh -c "{ ${escaped}; }" > ${shellEscape(outPath)} 2>&1`,
    `echo $? > ${shellEscape(rcPath)}`,
    ...(after ? [after] : []),
    `touch ${shellEscape(donePath)}`
  ].join('; ')
  term.sendText(wrapped)

  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    if (fs.existsSync(donePath)) {
      let output = ''
      let exitCode: number
      try {
        output = fs.readFileSync(outPath, 'utf-8')
      } catch {
        /* file may have been removed or unreadable */
      }
      try {
        exitCode = parseInt(fs.readFileSync(rcPath, 'utf-8').trim(), 10) || 0
      } catch {
        exitCode = -1
      }
      try {
        fs.unlinkSync(outPath)
        fs.unlinkSync(rcPath)
        fs.unlinkSync(donePath)
      } catch {
        /* ignore */
      }
      return { output, exitCode }
    }
    await new Promise((r) => setTimeout(r, 150))
  }
  log(`sudoBridge: timeout after ${timeoutMs}ms for inner=${inner.substring(0, 60)}…`)
  return null
}

export function runInteractiveInKeepaliveTerminal(command: string): Promise<number | null> {
  const result = _bridgeChain.then(() => dispatchInteractiveCommand(command))
  _bridgeChain = result.catch(() => undefined)
  return result
}

async function dispatchInteractiveCommand(command: string): Promise<number | null> {
  const term = _keepaliveTerm
  if (!term) return null
  if (!fs.existsSync(KEEPALIVE_READY)) return null

  if (!usablePrivateDir(BRIDGE_DIR)) return null
  const id = crypto.randomUUID()
  const rcPath = path.join(BRIDGE_DIR, `${id}.rc`)
  const donePath = path.join(BRIDGE_DIR, `${id}.done`)

  term.show()
  term.sendText(`${command}; echo $? > ${shellEscape(rcPath)}; touch ${shellEscape(donePath)}`)

  while (_keepaliveTerm === term) {
    if (fs.existsSync(donePath)) {
      let exitCode: number
      try {
        exitCode = parseInt(fs.readFileSync(rcPath, 'utf-8').trim(), 10)
      } catch {
        exitCode = NaN
      }
      try {
        fs.unlinkSync(rcPath)
        fs.unlinkSync(donePath)
      } catch {
        /* ignore */
      }
      return Number.isNaN(exitCode) ? -1 : exitCode
    }
    await new Promise((r) => setTimeout(r, 500))
  }
  log(`sudoBridge: keepalive terminal closed during ${command.substring(0, 60)}…`)
  return null
}

/** Wait for the keepalive terminal's ready sentinel. */
export async function waitForKeepaliveReady(timeoutMs = 60_000): Promise<boolean> {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    if (fs.existsSync(KEEPALIVE_READY)) return true
    await new Promise((r) => setTimeout(r, 250))
  }
  return false
}

/**
 * Ensure the keepalive is active. If not, trigger cmk.omdAuth and wait for
 * the ready sentinel. Returns true if a usable bridge is available afterwards,
 * and otherwise says why, unless the user declined to authenticate.
 */
export async function ensureKeepaliveAuth(): Promise<boolean> {
  if (hasKeepalive()) return true
  const pick = await vscode.window.showInformationMessage(
    'This OMD action needs sudo. Authenticate once to reuse the session for all OMD commands for the next hour.',
    'Authenticate'
  )
  if (pick !== 'Authenticate') return false
  // cmk.omdAuth says whether it started the keepalive, and if not, why: not without a directory of
  // its own.
  if (!(await vscode.commands.executeCommand<boolean>('cmk.omdAuth'))) return false
  if (await waitForKeepaliveReady()) return true
  void notifyError('CMK: The sudo authentication did not complete within a minute, so nothing ran.')
  return false
}

/** Clear the ready sentinel. Called when the keepalive terminal closes or a new auth starts. */
export function clearKeepaliveReady(): void {
  try {
    fs.unlinkSync(KEEPALIVE_READY)
  } catch {
    /* ignore */
  }
}
