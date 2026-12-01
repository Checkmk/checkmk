/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import * as vscode from 'vscode'

import { registerSandboxBranch } from '../../src/scm/sandboxBranch'

// Lists no branches without a git subprocess, whose duration would vary with the load
vi.mock('../../src/scm/git', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/scm/git')>()),
  gitAsync: vi.fn(async () => null)
}))

afterEach(() => {
  vi.restoreAllMocks()
})

function registeredCommand(id: string): () => Promise<void> {
  const registerCommand = vi.spyOn(vscode.commands, 'registerCommand')
  registerSandboxBranch({ subscriptions: [] } as unknown as vscode.ExtensionContext)
  const handler = registerCommand.mock.calls.find(([name]) => name === id)?.[1]
  if (!handler) throw new Error(`${id} is not registered`)
  return handler as () => Promise<void>
}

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

function answerWorkonPrompts(): void {
  vi.spyOn(vscode.window, 'showQuickPick').mockResolvedValue('master' as never)
  vi.spyOn(vscode.window, 'showInputBox').mockResolvedValue('my-topic')
}

describe('cmk.createSandboxBranch', () => {
  it.each([
    ['ends', 0],
    ['loses its terminal', undefined]
  ])('runs git workon only in its task when the task %s', async (_how, exitCode) => {
    const end = startingTask()
    answerWorkonPrompts()
    const createTerminal = vi.spyOn(vscode.window, 'createTerminal')

    const running = registeredCommand('cmk.createSandboxBranch')()
    await vi.waitFor(() => expect(vscode.tasks.executeTask).toHaveBeenCalled())
    end(exitCode)
    await running

    expect(createTerminal).not.toHaveBeenCalled()
  })

  it('runs git workon in a terminal when its task cannot start', async () => {
    vi.spyOn(vscode.tasks, 'executeTask').mockRejectedValue(new Error('The task is not valid'))
    answerWorkonPrompts()
    const sendText = vi.fn()
    vi.spyOn(vscode.window, 'createTerminal').mockReturnValue({ show: () => {}, sendText } as never)

    await registeredCommand('cmk.createSandboxBranch')()

    expect(sendText).toHaveBeenCalledWith('git workon master my-topic')
  })

  it('refreshes nothing when git workon falls back to a terminal', async () => {
    vi.spyOn(vscode.tasks, 'executeTask').mockRejectedValue(new Error('The task is not valid'))
    answerWorkonPrompts()
    vi.spyOn(vscode.window, 'createTerminal').mockReturnValue({
      show: () => {},
      sendText: () => {}
    } as never)
    const executeCommand = vi.spyOn(vscode.commands, 'executeCommand')

    await registeredCommand('cmk.createSandboxBranch')()

    expect(executeCommand).not.toHaveBeenCalledWith('git.refresh')
  })
})
