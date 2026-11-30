/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import { afterEach, describe, expect, it, vi } from 'vitest'
import * as vscode from 'vscode'

import { rebuildExtension } from '../../src/core/versionCheck'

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

describe('rebuildExtension', () => {
  it('waits for the rebuild as long as it runs', async () => {
    vi.useFakeTimers()
    try {
      const end = startingTask()
      const showInfo = vi.spyOn(vscode.window, 'showInformationMessage')
      const context = { globalStorageUri: { fsPath: '/nowhere/User/globalStorage/cmk' } }

      const rebuilding = rebuildExtension(context as vscode.ExtensionContext)
      await vi.advanceTimersByTimeAsync(2 * 60 * 60 * 1000)
      end(0)
      await rebuilding

      expect(showInfo).toHaveBeenCalledWith(
        'CMK Extension installed. Reload window to activate the new version.',
        expect.anything(),
        'Reload Window'
      )
    } finally {
      vi.useRealTimers()
    }
  })

  it('passes the profile name to the shell as it is', async () => {
    const end = startingTask()
    const userDir = fs.mkdtempSync(path.join(os.tmpdir(), 'cmk-profile-'))
    try {
      fs.mkdirSync(path.join(userDir, 'globalStorage'))
      fs.writeFileSync(
        path.join(userDir, 'globalStorage', 'storage.json'),
        JSON.stringify({ userDataProfiles: [{ location: 'p1', name: `Joe's "$(x)\` $HOME` }] })
      )
      const globalStorage = path.join(userDir, 'profiles', 'p1', 'globalStorage', 'cmk')
      const context = { globalStorageUri: { fsPath: globalStorage } }

      const rebuilding = rebuildExtension(context as vscode.ExtensionContext)
      await new Promise((resolve) => setTimeout(resolve, 0))
      end(1)
      await rebuilding

      const task = vi.mocked(vscode.tasks.executeTask).mock.calls[0][0]
      expect((task.execution as vscode.ShellExecution).commandLine).toContain(
        `code --profile 'Joe'\\''s "$(x)\` $HOME' --install-extension`
      )
    } finally {
      fs.rmSync(userDir, { recursive: true, force: true })
    }
  })
})
