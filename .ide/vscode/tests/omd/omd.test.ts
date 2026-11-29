/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import * as vscode from 'vscode'

import { createSite } from '../../src/omd/omd'

afterEach(() => {
  vi.restoreAllMocks()
})

type Listener = (event: { execution: vscode.TaskExecution; exitCode?: number }) => void

/** Lets the code start a task, and returns a function that ends it. */
function startingTask(): (exitCode: number) => void {
  const execution = {} as vscode.TaskExecution
  let ended: Listener = () => {}
  vi.spyOn(vscode.tasks, 'executeTask').mockResolvedValue(execution)
  vi.spyOn(vscode.tasks, 'onDidEndTaskProcess').mockImplementation(((listener: Listener) => {
    ended = listener
    return { dispose: () => {} }
  }) as never)
  return (exitCode) => ended({ execution, exitCode })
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
      // createSite asks git for the branch first, which takes a while on a busy machine.
      await vi.waitFor(() => expect(vscode.tasks.executeTask).toHaveBeenCalled(), {
        timeout: 60_000
      })
      await vi.advanceTimersByTimeAsync(2 * 60 * 60 * 1000)
      const createdBeforeTheEnd = created
      end(0)
      await creating

      expect(createdBeforeTheEnd).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  }, 70_000) // more than the wait for the task to start
})
