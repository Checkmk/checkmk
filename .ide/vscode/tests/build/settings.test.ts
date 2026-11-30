/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as vscode from 'vscode'

import { devBrowser } from '../../src/build/devBrowser'
import {
  type SettingsEntry,
  buildEffectiveSettings,
  registerBuildCommands
} from '../../src/build/settings'
import * as profileManager from '../../src/profiles/profileManager'

vi.mock('../../src/profiles/profileManager', () => ({
  isActive: vi.fn()
}))

const mockedIsActive = vi.mocked(profileManager.isActive)

beforeEach(() => {
  mockedIsActive.mockReset()
})

describe('buildEffectiveSettings', () => {
  const baseEntry: SettingsEntry = {
    folder: { 'editor.fontSize': 14, 'python.analysis.enabled': true },
    workspace: { 'files.autoSave': 'afterDelay' },
    user: { 'editor.theme': 'dark' }
  }

  it('returns settings unchanged when extensionSets is null', () => {
    const result = buildEffectiveSettings(baseEntry, 'test')
    expect(result.folderSettings).toEqual({
      'editor.fontSize': 14,
      'python.analysis.enabled': true
    })
    expect(result.workspaceSettings).toEqual({ 'files.autoSave': 'afterDelay' })
    expect(result.userSettings).toEqual({ 'editor.theme': 'dark' })
  })

  it('preserves settings for active profiles', () => {
    mockedIsActive.mockReturnValue(true)

    const entry: SettingsEntry = {
      ...baseEntry,
      disableFolder: { 'python.analysis.enabled': false }
    }

    const result = buildEffectiveSettings(entry, 'test')
    expect(result.folderSettings['python.analysis.enabled']).toBe(true)
  })

  it('applies disableFolder for inactive profiles', () => {
    mockedIsActive.mockReturnValue(false)

    const entry: SettingsEntry = {
      ...baseEntry,
      disableFolder: { 'python.analysis.enabled': false }
    }

    const result = buildEffectiveSettings(entry, 'test')
    expect(result.folderSettings['python.analysis.enabled']).toBe(false)
  })

  it('applies disableWorkspace for inactive profiles', () => {
    mockedIsActive.mockReturnValue(false)

    const entry: SettingsEntry = {
      ...baseEntry,
      disableWorkspace: { 'files.autoSave': 'off' }
    }

    const result = buildEffectiveSettings(entry, 'test')
    expect(result.workspaceSettings['files.autoSave']).toBe('off')
  })

  it('applies disableUser for inactive profiles', () => {
    mockedIsActive.mockReturnValue(false)

    const entry: SettingsEntry = {
      ...baseEntry,
      disableUser: { 'editor.theme': 'light' }
    }

    const result = buildEffectiveSettings(entry, 'test')
    expect(result.userSettings['editor.theme']).toBe('light')
  })

  it('adds new keys from disable settings', () => {
    mockedIsActive.mockReturnValue(false)

    const entry: SettingsEntry = {
      ...baseEntry,
      disableFolder: { 'python.linting': false }
    }

    const result = buildEffectiveSettings(entry, 'test')
    expect(result.folderSettings['python.linting']).toBe(false)
  })

  it('handles empty settings entry', () => {
    const result = buildEffectiveSettings({}, 'test')
    expect(result.folderSettings).toEqual({})
    expect(result.workspaceSettings).toEqual({})
    expect(result.userSettings).toEqual({})
  })
})

describe('the build commands', () => {
  type Listener = (event: { execution: vscode.TaskExecution; exitCode?: number }) => void
  type Entry = { name: string; command: string; postAction?: string; openBrowser?: string }
  const execution = {} as vscode.TaskExecution
  let endProcess: Listener = () => {}

  function registered(entry: Entry): () => Promise<void> {
    let handler: () => Promise<void> = async () => {}
    vi.spyOn(vscode.commands, 'registerCommand').mockImplementation(((
      _id: string,
      registeredHandler: () => Promise<void>
    ) => {
      handler = registeredHandler
      return { dispose: () => {} }
    }) as never)
    registerBuildCommands({ subscriptions: [] } as never, { 'cmk.build': entry })
    return handler
  }

  beforeEach(() => {
    vi.spyOn(vscode.tasks, 'executeTask').mockResolvedValue(execution)
    vi.spyOn(vscode.tasks, 'onDidEndTaskProcess').mockImplementation(((listener: Listener) => {
      endProcess = listener
      return { dispose: () => {} }
    }) as never)
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('runs the post action of a build that ends while the browser opens', async () => {
    vi.spyOn(vscode.workspace, 'getConfiguration').mockReturnValue({
      get: (_key: string, fallback?: unknown) => fallback
    } as never)
    vi.spyOn(devBrowser, 'show').mockImplementation(async (_url, shownExecution) => {
      if (shownExecution) endProcess({ execution, exitCode: 0 })
    })
    const executeCommand = vi.spyOn(vscode.commands, 'executeCommand')

    await registered({
      name: 'Dev server',
      command: 'true',
      postAction: 'cmk.after',
      openBrowser: 'http://localhost:5173'
    })()

    expect(executeCommand).toHaveBeenCalledWith('cmk.after')
  })

  it('reports a build that cannot start', async () => {
    vi.spyOn(vscode.tasks, 'executeTask').mockRejectedValue(new Error('no shell'))
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')

    await registered({ name: 'Build venv', command: 'true', postAction: 'cmk.after' })()

    expect(showError).toHaveBeenCalledOnce()
    expect(showError).toHaveBeenCalledWith('CMK: "Build venv" could not start', {
      detail: 'Error: no shell'
    })
  })

  it('reports a failed build instead of running its post action', async () => {
    const executeCommand = vi.spyOn(vscode.commands, 'executeCommand')
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')

    const running = registered({ name: 'Build venv', command: 'false', postAction: 'cmk.after' })()
    await new Promise((resolve) => setTimeout(resolve, 0))
    endProcess({ execution, exitCode: 1 })
    await running

    expect(showError).toHaveBeenCalledWith('CMK: "Build venv" failed (exit code 1)')
    expect(executeCommand).not.toHaveBeenCalled()
  })

  it('reports a build that ends without an exit code instead of running its post action', async () => {
    let endTask: Listener = () => {}
    vi.spyOn(vscode.tasks, 'onDidEndTask').mockImplementation(((listener: Listener) => {
      endTask = listener
      return { dispose: () => {} }
    }) as never)
    const executeCommand = vi.spyOn(vscode.commands, 'executeCommand')
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')

    const running = registered({ name: 'Build venv', command: 'true', postAction: 'cmk.after' })()
    await new Promise((resolve) => setTimeout(resolve, 0))
    endTask({ execution })
    await running

    expect(showError).toHaveBeenCalledWith('CMK: "Build venv" did not run to the end')
    expect(executeCommand).not.toHaveBeenCalled()
  })

  it('waits for a build as long as it runs', async () => {
    vi.useFakeTimers()
    try {
      const executeCommand = vi.spyOn(vscode.commands, 'executeCommand')

      const running = registered({ name: 'Build venv', command: 'true', postAction: 'cmk.after' })()
      await vi.advanceTimersByTimeAsync(2 * 60 * 60 * 1000)
      endProcess({ execution, exitCode: 0 })
      await running

      expect(executeCommand).toHaveBeenCalledWith('cmk.after')
    } finally {
      vi.useRealTimers()
    }
  })
})
