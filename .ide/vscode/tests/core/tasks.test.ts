/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { readFileSync } from 'fs'
import * as path from 'path'
import { afterEach, describe, expect, it, vi } from 'vitest'
import * as vscode from 'vscode'

import { getActivityEvents } from '../../src/core/log'
import { runCommand, waitForTask } from '../../src/core/tasks'

afterEach(() => {
  vi.restoreAllMocks()
})

function executedTask(): vscode.Task {
  return vi.mocked(vscode.tasks.executeTask).mock.calls[0][0]
}

type EndListener = (event: { execution: vscode.TaskExecution; exitCode?: number }) => void

/** Runs tasks as VS Code does in one respect: starting a task whose definition equals that of a
 *  running one hands back the running one. */
function fakeTaskSystem(): {
  end: (which: (shell: vscode.ShellExecution) => boolean, exitCode: number) => void
} {
  const running = new Map<string, vscode.TaskExecution>()
  const listeners: EndListener[] = []
  vi.spyOn(vscode.tasks, 'onDidEndTaskProcess').mockImplementation(((listener: EndListener) => {
    listeners.push(listener)
    return { dispose: () => listeners.splice(listeners.indexOf(listener), 1) }
  }) as never)
  vi.spyOn(vscode.tasks, 'executeTask').mockImplementation(async (task: vscode.Task) => {
    const key = JSON.stringify(task.definition)
    const execution = running.get(key) ?? ({ task } as vscode.TaskExecution)
    running.set(key, execution)
    return execution
  })
  return {
    end: (which, exitCode) => {
      for (const [key, execution] of running) {
        if (which(execution.task.execution as vscode.ShellExecution)) {
          running.delete(key)
          for (const listener of [...listeners]) listener({ execution, exitCode })
        }
      }
    }
  }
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

  it('reports the result of each of two commands with the same name', async () => {
    const tasks = fakeTaskSystem()

    const first = waitForTask(runCommand('Test: test_utils.py', 'bazel test //a:test_utils')!, 5000)
    const second = waitForTask(
      runCommand('Test: test_utils.py', 'bazel test //b:test_utils')!,
      5000
    )
    await new Promise((resolve) => setTimeout(resolve, 0))
    tasks.end((shell) => shell.commandLine === 'bazel test //b:test_utils', 1)
    tasks.end((shell) => shell.commandLine === 'bazel test //a:test_utils', 0)

    expect([await first, await second]).toEqual([0, 1])
  })

  it('reports the result of each of two runs of a command in different directories', async () => {
    const tasks = fakeTaskSystem()

    const first = waitForTask(runCommand('Test: test_utils.py', 'bazel test //a:test_utils')!, 5000)
    const second = waitForTask(
      runCommand('Test: test_utils.py', 'bazel test //a:test_utils', { cwd: '/other/checkout' })!,
      5000
    )
    await new Promise((resolve) => setTimeout(resolve, 0))
    tasks.end((shell) => shell.options?.cwd === '/other/checkout', 1)
    tasks.end((shell) => shell.options?.cwd === '/mock/workspace', 0)

    expect([await first, await second]).toEqual([0, 1])
  })

  it('takes a command that runs already for the running one', async () => {
    fakeTaskSystem()

    const first = await runCommand('Dev server', 'pnpm dev')
    const second = await runCommand('Dev server', 'pnpm dev')

    expect(second).toBe(first)
  })

  it('declares no cmk task type, which would drop the command from the identity of a task', () => {
    const pkg = JSON.parse(readFileSync(path.resolve(__dirname, '../../package.json'), 'utf8'))

    const declared = (pkg.contributes.taskDefinitions ?? []) as { type: string }[]

    expect(declared.map((definition) => definition.type)).not.toContain('cmk')
  })
})

describe('waitForTask', () => {
  type Listener = (event: { execution: vscode.TaskExecution; exitCode?: number }) => void

  function endEvents(): { process: Listener; task: Listener; disposed: number } {
    const listeners = { process: (() => {}) as Listener, task: (() => {}) as Listener, disposed: 0 }
    const dispose = (): void => {
      listeners.disposed++
    }
    vi.spyOn(vscode.tasks, 'onDidEndTaskProcess').mockImplementation(((listener: Listener) => {
      listeners.process = listener
      return { dispose }
    }) as never)
    vi.spyOn(vscode.tasks, 'onDidEndTask').mockImplementation(((listener: Listener) => {
      listeners.task = listener
      return { dispose }
    }) as never)
    return listeners
  }

  it('returns the exit code of a task given as runCommand returns it', async () => {
    const events = endEvents()
    const execution = {} as vscode.TaskExecution
    const waiting = waitForTask(Promise.resolve(execution), 5000)
    await new Promise((resolve) => setTimeout(resolve, 0))

    events.process({ execution, exitCode: 3 })

    expect(await waiting).toBe(3)
  })

  it('sees a task that ended before its execution was known', async () => {
    const events = endEvents()
    const execution = {} as vscode.TaskExecution
    let started: (execution: vscode.TaskExecution) => void = () => {}
    const waiting = waitForTask(new Promise((resolve) => (started = resolve)), 5000)

    events.process({ execution, exitCode: 0 })
    events.task({ execution })
    started(execution)

    expect(await waiting).toBe(0)
  })

  it('keeps waiting when another task ends after it started', async () => {
    const events = endEvents()
    const execution = {} as vscode.TaskExecution
    const waiting = waitForTask(Promise.resolve(execution), 5000)
    await new Promise((resolve) => setTimeout(resolve, 0))

    events.process({ execution: {} as vscode.TaskExecution, exitCode: 1 })
    events.process({ execution, exitCode: 0 })

    expect(await waiting).toBe(0)
  })

  it('takes the end of a task without a process', async () => {
    const events = endEvents()
    const execution = {} as vscode.TaskExecution
    const waiting = waitForTask(Promise.resolve(execution), 60000)
    await new Promise((resolve) => setTimeout(resolve, 0))

    events.task({ execution })

    expect(await waiting).toBeUndefined()
  })

  it('logs why a task could not start and gives up on it', async () => {
    endEvents()
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')

    expect(await waitForTask(Promise.reject(new Error('no shell')), 60000)).toBeUndefined()
    expect(getActivityEvents().map((event) => event.message)).toContain(
      'Task could not start: Error: no shell'
    )
    expect(showError).not.toHaveBeenCalled()
  })

  it('waits as long as the task runs if asked to', async () => {
    vi.useFakeTimers()
    try {
      const events = endEvents()
      const execution = {} as vscode.TaskExecution
      const waiting = waitForTask(execution, null)
      await vi.advanceTimersByTimeAsync(60 * 60 * 1000)

      events.process({ execution, exitCode: 0 })

      expect(await waiting).toBe(0)
    } finally {
      vi.useRealTimers()
    }
  })

  it('stops listening once the task ended', async () => {
    vi.useFakeTimers()
    try {
      const events = endEvents()
      const execution = {} as vscode.TaskExecution
      const waiting = waitForTask(execution, 5000)

      events.process({ execution, exitCode: 0 })
      await waiting

      expect(events.disposed).toBe(2)
      expect(vi.getTimerCount()).toBe(0)
    } finally {
      vi.useRealTimers()
    }
  })

  it('ignores the end of other tasks', async () => {
    const events = endEvents()
    const execution = {} as vscode.TaskExecution

    const waiting = waitForTask(execution, 50)
    events.process({ execution: {} as vscode.TaskExecution, exitCode: 0 })

    expect(await waiting).toBeUndefined()
  })
})
