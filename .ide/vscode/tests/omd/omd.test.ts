/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import * as fs from 'fs'
import { afterAll, afterEach, describe, expect, it, vi } from 'vitest'
import * as vscode from 'vscode'

import { createSite, omdServiceCommand, registerOmd } from '../../src/omd/omd'
import { ensurePrivateDir, privateDirPath, usablePrivateDir } from '../../src/omd/privateDir'
import { hasKeepalive, runInKeepaliveTerminal } from '../../src/omd/sudoBridge'

// Directories of the test's own instead of the user's real ones
vi.mock('../../src/omd/privateDir', async (importOriginal) => {
  const os = await import('os')
  const path = await import('path')
  const actual = await importOriginal<typeof import('../../src/omd/privateDir')>()
  return {
    ...actual,
    privateDirPath: (name: string) => path.join(os.tmpdir(), `${name}-test-${process.pid}`),
    ensurePrivateDir: vi.fn(actual.ensurePrivateDir),
    usablePrivateDir: vi.fn(actual.usablePrivateDir)
  }
})

// An authenticated keepalive terminal, whose commands succeed
vi.mock('../../src/omd/sudoBridge', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/omd/sudoBridge')>()),
  hasKeepalive: vi.fn(() => true),
  ensureKeepaliveAuth: vi.fn(async () => false),
  runInKeepaliveTerminal: vi.fn(async () => ({ output: '', exitCode: 0 }))
}))

// No git subprocess for the branch, whose duration would vary with the load
vi.mock('../../src/core/shell', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/core/shell')>()),
  safeExecAsync: vi.fn(async () => '')
}))

afterAll(() => {
  for (const name of ['cmk-omd-status', 'cmk-omd-bridge']) {
    fs.rmSync(privateDirPath(name), { recursive: true, force: true })
  }
})

afterEach(() => {
  vi.restoreAllMocks()
})

type Listener = (event: { execution: vscode.TaskExecution; exitCode?: number }) => void

/** Lets the code start a task, and returns a function that ends it, without an exit code if none. */
function startingTask(): (exitCode?: number) => void {
  const execution = {} as vscode.TaskExecution
  const listeners: Listener[] = []
  vi.spyOn(vscode.tasks, 'executeTask').mockResolvedValue(execution)
  for (const event of ['onDidEndTaskProcess', 'onDidEndTask'] as const) {
    vi.spyOn(vscode.tasks, event).mockImplementation(((listener: Listener) => {
      listeners.push(listener)
      return { dispose: () => {} }
    }) as never)
  }
  return (exitCode) => listeners.forEach((listener) => listener({ execution, exitCode }))
}

/** Answers the prompts of createSite: version 2.5, the first edition, no name, no remote sites. */
function answerSitePrompts(): void {
  vi.spyOn(vscode.window, 'showInputBox').mockResolvedValueOnce('2.5').mockResolvedValueOnce('')
  vi.spyOn(vscode.window, 'showQuickPick').mockImplementation(
    (async (items: readonly vscode.QuickPickItem[]) => items[0]) as never
  )
}

describe('createSite', () => {
  it('waits for the site creation as long as it runs', async () => {
    vi.useFakeTimers()
    try {
      const end = startingTask()
      vi.spyOn(vscode.window, 'showInputBox').mockResolvedValueOnce('2.5').mockResolvedValueOnce('')
      vi.spyOn(vscode.window, 'showQuickPick').mockImplementation(
        (async (items: readonly vscode.QuickPickItem[]) => items[0]) as never
      )
      let created = false

      const creating = createSite().then(() => (created = true))
      await vi.waitFor(() => expect(vscode.tasks.executeTask).toHaveBeenCalled())
      await vi.advanceTimersByTimeAsync(2 * 60 * 60 * 1000)
      const createdBeforeTheEnd = created
      end(0)
      await creating

      expect(createdBeforeTheEnd).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })

  it('shows no error for a site creation that succeeds', async () => {
    const end = startingTask()
    answerSitePrompts()
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')

    const creating = createSite()
    await vi.waitFor(() => expect(vscode.tasks.executeTask).toHaveBeenCalled())
    end(0)
    await creating

    expect(showError).not.toHaveBeenCalled()
  })

  it('reports a site creation that fails', async () => {
    const end = startingTask()
    answerSitePrompts()
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')

    const creating = createSite()
    await vi.waitFor(() => expect(vscode.tasks.executeTask).toHaveBeenCalled())
    end(1)
    await creating

    expect(showError).toHaveBeenCalledWith(
      expect.stringMatching(/^CMK: Creating a site \(2\.5, \w+\) failed \(exit code 1\)$/)
    )
  })

  it('names the site and its remote sites in its report', async () => {
    const end = startingTask()
    vi.spyOn(vscode.window, 'showInputBox')
      .mockResolvedValueOnce('2.5')
      .mockResolvedValueOnce('mysite')
    vi.spyOn(vscode.window, 'showQuickPick').mockImplementation((async (
      items: readonly vscode.QuickPickItem[],
      options: vscode.QuickPickOptions
    ) => (options.placeHolder === 'Distributed monitoring sites' ? items[1] : items[0])) as never)
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')

    const creating = createSite()
    await vi.waitFor(() => expect(vscode.tasks.executeTask).toHaveBeenCalled())
    end(1)
    await creating

    expect(showError).toHaveBeenCalledWith(
      expect.stringMatching(/^CMK: Creating site mysite \(2\.5, \w+, 1 remote\) failed/)
    )
  })

  it('reports a site creation that does not run to the end', async () => {
    const end = startingTask()
    answerSitePrompts()
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')

    const creating = createSite()
    await vi.waitFor(() => expect(vscode.tasks.executeTask).toHaveBeenCalled())
    end()
    await creating

    expect(showError).toHaveBeenCalledWith(
      expect.stringMatching(/^CMK: Creating a site \(2\.5, \w+\) did not run to the end$/)
    )
  })

  it('reports a site creation whose task could not start', async () => {
    vi.spyOn(vscode.tasks, 'executeTask').mockRejectedValue(new Error('The task is not valid'))
    answerSitePrompts()
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')

    await createSite()

    expect(showError).toHaveBeenCalledWith(
      expect.stringMatching(/^CMK: Creating a site \(2\.5, \w+\) could not start$/),
      { detail: 'Error: The task is not valid' }
    )
  })
})

describe('omdServiceCommand', () => {
  it('runs the action without writing a status when the status directory is not private', async () => {
    vi.mocked(usablePrivateDir).mockReturnValueOnce(false)
    vi.mocked(runInKeepaliveTerminal).mockClear()

    await omdServiceCommand('start', 'mysite', '')

    expect(runInKeepaliveTerminal).toHaveBeenCalledWith('omd start mysite', 300_000, '')
  })

  it('reports nothing more when the user does not authenticate', async () => {
    vi.mocked(hasKeepalive).mockReturnValueOnce(false)
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')

    expect(await omdServiceCommand('start', 'mysite', '')).toBe(-1)
    expect(showError).not.toHaveBeenCalled()
  })

  it('lets only the action run as root, and the user write the new status', async () => {
    vi.mocked(runInKeepaliveTerminal).mockClear()

    await omdServiceCommand('start', 'mysite', '')

    const [inner, , after] = vi.mocked(runInKeepaliveTerminal).mock.calls[0]
    expect(inner).toBe('omd start mysite')
    expect(after).toMatch(/sudo -n omd status --bare mysite >\| '[^']*\/mysite\.status' 2>&1/)
  })
})

describe('cmk.omdAuth', () => {
  function registeredOmdCommand(id: string): () => unknown {
    const registerCommand = vi.spyOn(vscode.commands, 'registerCommand')
    const context = { subscriptions: [] as { dispose: () => void }[] }
    registerOmd(context as unknown as vscode.ExtensionContext, () => {})
    // Stops the refresh interval it starts
    context.subscriptions.forEach((subscription) => subscription.dispose())
    const handler = registerCommand.mock.calls.find(([name]) => name === id)?.[1]
    if (!handler) throw new Error(`${id} is not registered`)
    return handler as () => unknown
  }

  it('starts no keepalive without a bridge directory of its own', () => {
    vi.mocked(ensurePrivateDir).mockImplementationOnce(() => {
      throw new Error('planted')
    })
    const createTerminal = vi.spyOn(vscode.window, 'createTerminal')
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')

    expect(registeredOmdCommand('cmk.omdAuth')()).toBe(false)
    expect(createTerminal).not.toHaveBeenCalled()
    expect(showError).toHaveBeenCalledWith('CMK: OMD authentication not started: planted')
  })
})
