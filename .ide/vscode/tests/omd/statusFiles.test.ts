/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { execFileSync } from 'child_process'
import * as crypto from 'crypto'
import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as vscode from 'vscode'

import {
  forceRefreshOmdStatusFiles,
  getOmdStatus,
  omdServiceCommand,
  registerOmd,
  statusDumpCommand
} from '../../src/omd/omd'
import {
  ensurePrivateDir,
  privateDirPath,
  privateDirProblem,
  usablePrivateDir
} from '../../src/omd/privateDir'
import { KEEPALIVE_READY, runInKeepaliveTerminal } from '../../src/omd/sudoBridge'

// The status files of the site "mysite", in a directory of the test's own
vi.mock('fs', async (importOriginal) => {
  const actual = await importOriginal<typeof import('fs')>()
  return {
    ...actual,
    existsSync: (p: fs.PathLike) => p === '/omd/sites' || actual.existsSync(p),
    readdirSync: ((p: fs.PathLike, options: never) =>
      p === '/omd/sites' ? ['mysite'] : actual.readdirSync(p, options)) as never,
    statSync: ((p: fs.PathLike, options: never) =>
      p === '/omd/sites/mysite'
        ? { isDirectory: () => true }
        : actual.statSync(p, options)) as never
  }
})

vi.mock('../../src/omd/privateDir', async (importOriginal) => {
  const os = await import('os')
  const path = await import('path')
  const actual = await importOriginal<typeof import('../../src/omd/privateDir')>()
  return {
    ...actual,
    privateDirPath: (name: string) => path.join(os.tmpdir(), `${name}-files-test-${process.pid}`),
    ensurePrivateDir: vi.fn(actual.ensurePrivateDir),
    privateDirProblem: vi.fn(actual.privateDirProblem),
    usablePrivateDir: vi.fn(actual.usablePrivateDir)
  }
})

// An authenticated keepalive terminal, whose commands succeed
vi.mock('../../src/omd/sudoBridge', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/omd/sudoBridge')>()),
  hasKeepalive: vi.fn(() => true),
  runInKeepaliveTerminal: vi.fn(async () => ({ output: '', exitCode: 0 }))
}))

vi.mock('../../src/core/shell', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/core/shell')>()),
  safeExecAsync: vi.fn(async () => '')
}))

const STATUS_DIR = privateDirPath('cmk-omd-status')
const STATUS_FILE = path.join(STATUS_DIR, 'mysite.status')

const UID = process.getuid?.() ?? -1

// sudo records its arguments in $SUDO_ARGS, and runs its command as is, or fails as without a
// ticket. With $SUDO_PROMPTS, it needs a password: sudo -n fails then, and sudo asks for one, as
// noted in $SUDO_PROMPTS, and gets it. omd prints a status, with $OMD_STATE for that of a site that
// isn't running, or exits with $OMD_EXIT for an action. sleep ends at once, and fails, so that the
// keepalive loop has nothing to do.
const BIN = fs.mkdtempSync(path.join(os.tmpdir(), 'fake-sudo-'))
fs.writeFileSync(
  path.join(BIN, 'sudo'),
  '#!/bin/sh\n' +
    '[ -n "$SUDO_ARGS" ] && printf "%s\\n" "$@" >> "$SUDO_ARGS"\n' +
    'if [ -n "$SUDO_FAILS" ]; then echo "sudo: a password is required" >&2; exit 1; fi\n' +
    'if [ "$1" = -n ]; then\n' +
    '  shift\n' +
    '  if [ -n "$SUDO_PROMPTS" ]; then echo "sudo: a password is required" >&2; exit 1; fi\n' +
    'elif [ -n "$SUDO_PROMPTS" ]; then\n' +
    '  echo "$*" >> "$SUDO_PROMPTS"\n' +
    'fi\n' +
    '[ "$1" = -v ] && exit 0\n' +
    'exec "$@"\n',
  { mode: 0o755 }
)
fs.writeFileSync(
  path.join(BIN, 'omd'),
  '#!/bin/sh\n' +
    '[ "$1 $2" = "status --bare" ] && echo "apache ${OMD_STATE:-0}" && exit "${OMD_STATE:-0}"\n' +
    'exit "${OMD_EXIT:-0}"\n',
  { mode: 0o755 }
)
fs.writeFileSync(path.join(BIN, 'sleep'), '#!/bin/sh\nexit 1\n', { mode: 0o755 })

/** Runs a command as a shell of the user would, and returns its exit code. */
function runInShell(
  command: string,
  env: Record<string, string> = {},
  options: string[] = []
): number {
  try {
    execFileSync('sh', [...options, '-c', command], {
      env: { ...process.env, PATH: `${BIN}:${process.env.PATH}`, ...env },
      stdio: 'ignore'
    })
    return 0
  } catch (err) {
    return (err as { status: number }).status
  }
}

async function statusRefreshCommand(): Promise<{ root: string; user: string }> {
  vi.mocked(runInKeepaliveTerminal).mockClear()
  await forceRefreshOmdStatusFiles()
  const [root, , user] = vi.mocked(runInKeepaliveTerminal).mock.calls[0]
  return { root, user: user ?? '' }
}

/** A file of the test's own for a fake command to write to */
function scratchFile(name: string): string {
  return path.join(BIN, `${name}-${crypto.randomUUID()}`)
}

function lines(file: string): string[] {
  return fs.existsSync(file) ? fs.readFileSync(file, 'utf8').trim().split('\n') : []
}

type Listener = (event: { execution: vscode.TaskExecution; exitCode?: number }) => void

/** Lets the code start a task, and returns its command line and a function that ends it. */
function startingTask(): { command: () => string; end: (exitCode: number) => void } {
  const execution = {} as vscode.TaskExecution
  let command = ''
  let ended: Listener = () => {}
  vi.spyOn(vscode.tasks, 'executeTask').mockImplementation(async (task: vscode.Task) => {
    command = (task.execution as vscode.ShellExecution).commandLine ?? ''
    return execution
  })
  vi.spyOn(vscode.tasks, 'onDidEndTaskProcess').mockImplementation(((listener: Listener) => {
    ended = listener
    return { dispose: () => {} }
  }) as never)
  return { command: () => command, end: (exitCode) => ended({ execution, exitCode }) }
}

/** The command that cmk.omdAuth types into its keepalive terminal */
function keepaliveCommand(): string {
  const registerCommand = vi.spyOn(vscode.commands, 'registerCommand')
  const sendText = vi.fn()
  vi.spyOn(vscode.window, 'createTerminal').mockReturnValue({
    show: () => {},
    sendText,
    dispose: () => {}
  } as never)
  const context = { subscriptions: [] as { dispose: () => void }[] }
  vi.useFakeTimers()
  try {
    registerOmd(context as unknown as vscode.ExtensionContext, () => {})
    const auth = registerCommand.mock.calls.find(([name]) => name === 'cmk.omdAuth')?.[1]
    auth?.()
  } finally {
    context.subscriptions.forEach((subscription) => subscription.dispose())
    vi.useRealTimers()
  }
  return sendText.mock.calls[0]?.[0] ?? ''
}

beforeEach(() => {
  fs.rmSync(STATUS_DIR, { recursive: true, force: true })
})

afterEach(() => {
  vi.restoreAllMocks()
})

afterAll(() => {
  fs.rmSync(STATUS_DIR, { recursive: true, force: true })
  fs.rmSync(privateDirPath('cmk-omd-bridge'), { recursive: true, force: true })
  fs.rmSync(BIN, { recursive: true, force: true })
})

describe('the status refresh', () => {
  it('lets only omd run as root, and the user write the status', async () => {
    const { root, user } = await statusRefreshCommand()
    const sudoArgs = scratchFile('sudo-args')

    runInShell(user, { SUDO_ARGS: sudoArgs })

    expect(root).toBe('true')
    expect(lines(sudoArgs)).not.toContain(STATUS_FILE)
    expect(fs.readFileSync(STATUS_FILE, 'utf8')).toBe('apache 0\n')
  })

  it('asks for no password through the keepalive terminal', async () => {
    const { user } = await statusRefreshCommand()
    const prompts = scratchFile('prompts')

    runInShell(user, { SUDO_PROMPTS: prompts })

    expect(lines(prompts)).toEqual([])
  })

  it('asks for the password in a task of its own without a keepalive terminal', async () => {
    vi.mocked(runInKeepaliveTerminal).mockResolvedValueOnce(null)
    const task = startingTask()

    const refreshing = forceRefreshOmdStatusFiles()
    await vi.waitFor(() => expect(task.command()).not.toBe(''))
    task.end(runInShell(task.command(), { SUDO_PROMPTS: scratchFile('prompts') }))
    await refreshing

    expect(fs.readFileSync(STATUS_FILE, 'utf8')).toBe('apache 0\n')
  })

  it('writes no status while sudo fails', async () => {
    const { user } = await statusRefreshCommand()
    fs.writeFileSync(STATUS_FILE, 'old\n')

    runInShell(user, { SUDO_FAILS: '1' })

    expect(fs.readFileSync(STATUS_FILE, 'utf8')).toBe('old\n')
  })

  it('overwrites a status also in a shell with noclobber', async () => {
    const { user } = await statusRefreshCommand()
    fs.writeFileSync(STATUS_FILE, 'old\n')

    runInShell(user, {}, ['-C'])

    expect(fs.readFileSync(STATUS_FILE, 'utf8')).toBe('apache 0\n')
  })

  it('writes no status into a directory replaced by a symlink', async () => {
    const { user } = await statusRefreshCommand()
    const elsewhere = fs.mkdtempSync(path.join(os.tmpdir(), 'elsewhere-'))
    try {
      fs.rmSync(STATUS_DIR, { recursive: true })
      fs.symlinkSync(elsewhere, STATUS_DIR)

      runInShell(user)

      expect(fs.readdirSync(elsewhere)).toEqual([])
    } finally {
      fs.rmSync(elsewhere, { recursive: true })
    }
  })

  // As root, the directory of another user, as one recreated by them, would be root's own.
  it.skipIf(UID === 0)('tries nothing in a status directory of another user', () => {
    const sudoArgs = scratchFile('sudo-args')

    runInShell(statusDumpCommand(['mysite'], 'sudo -n', '/'), { SUDO_ARGS: sudoArgs })

    expect(lines(sudoArgs)).toEqual([])
  })
})

describe('the keepalive terminal', () => {
  it('starts also while a site is stopped', () => {
    const command = keepaliveCommand()

    runInShell(command, { OMD_STATE: '1' })

    expect(fs.existsSync(KEEPALIVE_READY)).toBe(true)
  })

  it('asks for the password only to authenticate', () => {
    const command = keepaliveCommand()
    const prompts = scratchFile('prompts')

    runInShell(command, { SUDO_PROMPTS: prompts })

    expect(lines(prompts)).toEqual(['-v'])
  })

  it('lets only omd run as root, and the user write the status', () => {
    const command = keepaliveCommand()
    const sudoArgs = scratchFile('sudo-args')

    runInShell(command, { SUDO_ARGS: sudoArgs })

    expect(lines(sudoArgs)).not.toContain(STATUS_FILE)
    expect(fs.readFileSync(STATUS_FILE, 'utf8')).toBe('apache 0\n')
  })

  it('writes no status without a status directory of its own', () => {
    vi.mocked(usablePrivateDir).mockReturnValueOnce(false)

    expect(keepaliveCommand()).not.toContain('omd status')
  })
})

describe('omdServiceCommand', () => {
  it('returns the exit code of the action also after writing the status', async () => {
    vi.mocked(runInKeepaliveTerminal).mockResolvedValueOnce(null)
    const task = startingTask()

    const running = omdServiceCommand('start', 'mysite', '')
    await vi.waitFor(() => expect(task.command()).not.toBe(''))
    task.end(runInShell(task.command(), { OMD_EXIT: '3' }))

    expect(await running).toBe(3)
    expect(fs.readFileSync(STATUS_FILE, 'utf8')).toBe('apache 0\n')
  })
})

describe('getOmdStatus', () => {
  it('reads no status from a directory that is not private, and says why', () => {
    ensurePrivateDir(STATUS_DIR)
    fs.writeFileSync(STATUS_FILE, 'apache 0\n')
    vi.mocked(privateDirProblem).mockReturnValueOnce('planted')

    expect(getOmdStatus('mysite')).toEqual({ overall: -1, services: [], unavailable: 'planted' })
  })
})
