/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import * as path from 'path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// In-memory set of paths the mocked fs reports as existing. Tests add the
// per-command sentinel files to it to "complete" a bridged command.
const existing = new Set<string>()
const fileContents = new Map<string, string>()
// The mode the mocked fs reports for the bridge directory
let bridgeDirMode = 0o40700

vi.mock('fs', () => ({
  existsSync: (p: string) => existing.has(p),
  mkdirSync: () => undefined,
  // The parent of the bridge directory, which only its user can write to
  statSync: () => ({ uid: process.getuid?.(), mode: 0o40755 }),
  lstatSync: () => ({
    isSymbolicLink: () => false,
    isDirectory: () => true,
    uid: process.getuid?.(),
    mode: bridgeDirMode
  }),
  readFileSync: (p: string) => fileContents.get(p) ?? '',
  unlinkSync: (p: string) => {
    existing.delete(p)
    fileContents.delete(p)
  }
}))

function extractId(wrapped: string): string {
  const m = wrapped.match(/> '?([^' ]+\.out)'? 2>&1/)
  if (!m) throw new Error(`could not parse out-path from: ${wrapped}`)
  return path.basename(m[1], '.out')
}

/** Mark a bridged command's sentinel files present so its poll loop completes. */
function completeCommand(bridgeDir: string, id: string, rc: number, output = ''): void {
  const outPath = path.join(bridgeDir, `${id}.out`)
  const rcPath = path.join(bridgeDir, `${id}.rc`)
  const donePath = path.join(bridgeDir, `${id}.done`)
  fileContents.set(outPath, output)
  fileContents.set(rcPath, String(rc))
  existing.add(outPath)
  existing.add(rcPath)
  existing.add(donePath)
}

const tick = () => new Promise((r) => setTimeout(r, 200))

describe('runInKeepaliveTerminal serialization', () => {
  let bridge: typeof import('../../src/omd/sudoBridge')
  let sent: string[]

  beforeEach(async () => {
    existing.clear()
    fileContents.clear()
    bridgeDirMode = 0o40700
    vi.resetModules()
    bridge = await import('../../src/omd/sudoBridge')
    existing.add(bridge.KEEPALIVE_READY)
    sent = []
    bridge.setKeepaliveTerminal({
      sendText: (t: string) => sent.push(t),
      show: () => {},
      dispose: () => {}
    } as never)
  })

  afterEach(() => {
    bridge.setKeepaliveTerminal(null)
  })

  it('does not dispatch a second command until the first completes', async () => {
    const p1 = bridge.runInKeepaliveTerminal('omd start mysite', 5000)
    const p2 = bridge.runInKeepaliveTerminal('omd status mysite', 5000)

    // Let both promises get a chance to run; only the first should have been
    // sent to the shared shell.
    await tick()
    expect(sent).toHaveLength(1)

    // Completing the first lets the chain advance to the second.
    completeCommand(bridge.BRIDGE_DIR, extractId(sent[0]), 0, 'started')
    const r1 = await p1
    expect(r1).toEqual({ output: 'started', exitCode: 0 })

    await tick()
    expect(sent).toHaveLength(2)

    completeCommand(bridge.BRIDGE_DIR, extractId(sent[1]), 0, 'running')
    const r2 = await p2
    expect(r2).toEqual({ output: 'running', exitCode: 0 })
  })

  it('advances the chain even when a command times out', async () => {
    const p1 = bridge.runInKeepaliveTerminal('hangs forever', 300)
    const p2 = bridge.runInKeepaliveTerminal('omd status mysite', 5000)

    // First command never gets its sentinel → times out and resolves null.
    const r1 = await p1
    expect(r1).toBeNull()

    await tick()
    expect(sent).toHaveLength(2)
    completeCommand(bridge.BRIDGE_DIR, extractId(sent[1]), 0, 'ok')
    expect(await p2).toEqual({ output: 'ok', exitCode: 0 })
  })

  it('lets only the command run as root, and the user write its files', async () => {
    const running = bridge.runInKeepaliveTerminal('omd status mysite', 5000)
    await tick()

    expect(sent[0].match(/^sudo sh -c "(.*?)" > /)?.[1]).toBe('{ omd status mysite; }')
    completeCommand(bridge.BRIDGE_DIR, extractId(sent[0]), 0)
    await running
  })

  it('runs the command after as the user, once the root command is done', async () => {
    const running = bridge.runInKeepaliveTerminal('omd start mysite', 5000, 'write-status')
    await tick()

    expect(sent[0]).toMatch(/^sudo sh -c "[^"]*" > [^;]+; echo \$\? > [^;]+; write-status; touch /)
    completeCommand(bridge.BRIDGE_DIR, extractId(sent[0]), 0)
    await running
  })

  it('dispatches nothing into a bridge directory that others can enter', async () => {
    bridgeDirMode = 0o40701

    expect(await bridge.runInKeepaliveTerminal('omd status mysite', 5000)).toBeNull()
    expect(sent).toHaveLength(0)
  })

  it('returns null without dispatching when no keepalive terminal is set', async () => {
    bridge.setKeepaliveTerminal(null)
    const r = await bridge.runInKeepaliveTerminal('omd status mysite', 5000)
    expect(r).toBeNull()
    expect(sent).toHaveLength(0)
  })
})

describe('runInteractiveInKeepaliveTerminal', () => {
  let bridge: typeof import('../../src/omd/sudoBridge')
  let sent: string[]

  const finishInteractive = (wrapped: string, rc: number): void => {
    const m = wrapped.match(/echo \$\? > '?([^';]+)\.rc'?;/)
    if (!m) throw new Error(`could not parse rc-path from: ${wrapped}`)
    fileContents.set(`${m[1]}.rc`, String(rc))
    existing.add(`${m[1]}.rc`)
    existing.add(`${m[1]}.done`)
  }
  const poll = () => new Promise((r) => setTimeout(r, 600))

  beforeEach(async () => {
    existing.clear()
    fileContents.clear()
    bridgeDirMode = 0o40700
    vi.resetModules()
    bridge = await import('../../src/omd/sudoBridge')
    existing.add(bridge.KEEPALIVE_READY)
    sent = []
    bridge.setKeepaliveTerminal({
      sendText: (t: string) => sent.push(t),
      show: () => {},
      dispose: () => {}
    } as never)
  })

  afterEach(() => {
    bridge.setKeepaliveTerminal(null)
  })

  it('runs the command unwrapped and holds bridge commands until it exits', async () => {
    const run = bridge.runInteractiveInKeepaliveTerminal('cmk-up 01-minimal --keep')
    const status = bridge.runInKeepaliveTerminal('omd status mysite', 5000)

    await poll()
    expect(sent).toHaveLength(1)
    expect(sent[0]).toMatch(/^cmk-up 01-minimal --keep; /)

    finishInteractive(sent[0], 3)
    expect(await run).toBe(3)

    await tick()
    expect(sent).toHaveLength(2)
    completeCommand(bridge.BRIDGE_DIR, extractId(sent[1]), 0, 'ok')
    expect(await status).toEqual({ output: 'ok', exitCode: 0 })
  })

  it('dispatches no command into a bridge directory that others can enter', async () => {
    bridgeDirMode = 0o40701

    expect(await bridge.runInteractiveInKeepaliveTerminal('cmk-up 01-minimal')).toBeNull()
    expect(sent).toHaveLength(0)
  })

  it('resolves null when the keepalive terminal closes during the run', async () => {
    const run = bridge.runInteractiveInKeepaliveTerminal('cmk-up 01-minimal')
    await tick()
    bridge.setKeepaliveTerminal(null)
    expect(await run).toBeNull()
  })
})

describe('ensureKeepaliveAuth', () => {
  it('says when the authentication does not complete in time', async () => {
    existing.clear()
    vi.resetModules()
    const vscode = await import('vscode')
    const bridge = await import('../../src/omd/sudoBridge')
    vi.spyOn(vscode.window, 'showInformationMessage').mockResolvedValue('Authenticate' as never)
    vi.spyOn(vscode.commands, 'executeCommand').mockResolvedValue(true)
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')
    vi.useFakeTimers()
    try {
      const authed = bridge.ensureKeepaliveAuth()
      await vi.advanceTimersByTimeAsync(60_000)

      expect(await authed).toBe(false)
      expect(showError).toHaveBeenCalledWith(
        'CMK: The sudo authentication did not complete within a minute, so nothing ran.'
      )
    } finally {
      vi.useRealTimers()
    }
  })

  it('gives up at once when the authentication does not start', async () => {
    existing.clear()
    vi.resetModules()
    const vscode = await import('vscode')
    const bridge = await import('../../src/omd/sudoBridge')
    vi.spyOn(vscode.window, 'showInformationMessage').mockResolvedValue('Authenticate' as never)
    vi.spyOn(vscode.commands, 'executeCommand').mockResolvedValue(false)
    vi.useFakeTimers()
    try {
      let result: boolean | undefined
      void bridge.ensureKeepaliveAuth().then((authed) => (result = authed))

      // No time passes, so it must not wait for the keepalive.
      await vi.advanceTimersByTimeAsync(0)

      expect(result).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })
})
