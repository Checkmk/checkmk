/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import * as vscode from 'vscode'

import { createSite } from '../../src/omd/omd'

// No git subprocess for the branch, whose duration would vary with the load
vi.mock('../../src/core/shell', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/core/shell')>()),
  safeExecAsync: vi.fn(async () => '')
}))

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
