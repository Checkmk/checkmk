/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import * as vscode from 'vscode'

import { runCommand } from '../../src/core/tasks'

afterEach(() => {
  vi.restoreAllMocks()
})

function executedTask(): vscode.Task {
  return vi.mocked(vscode.tasks.executeTask).mock.calls[0][0]
}

describe('runCommand', () => {
  it('runs the command in the first workspace folder', () => {
    vi.spyOn(vscode.tasks, 'executeTask')

    runCommand('Test', 'true')

    expect((executedTask().execution as vscode.ShellExecution).options?.cwd).toBe('/mock/workspace')
  })

  it('runs the command in the given directory', () => {
    vi.spyOn(vscode.tasks, 'executeTask')

    runCommand('Test', 'true', { cwd: '/other/checkout' })

    expect((executedTask().execution as vscode.ShellExecution).options?.cwd).toBe('/other/checkout')
  })
})
