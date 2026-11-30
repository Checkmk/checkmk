/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import * as vscode from 'vscode'

import { notifyError, warn } from './log'

export function getExtendedPath(): string {
  const home = os.homedir()
  const candidatePaths = [
    '/home/linuxbrew/.linuxbrew/bin',
    '/home/linuxbrew/.linuxbrew/sbin',
    path.join(home, 'go', 'bin'),
    path.join(home, '.local', 'bin'),
    path.join(home, '.pyenv', 'bin'),
    path.join(home, '.pyenv', 'shims'),
    // NVM current version bin (resolved via default alias symlink)
    ...(() => {
      try {
        const defaultPath = path.join(home, '.nvm', 'alias', 'default')
        const ver = fs.readFileSync(defaultPath, 'utf-8').trim()
        const binPath = path.join(home, '.nvm', 'versions', 'node', `v${ver}`, 'bin')
        if (fs.existsSync(binPath)) return [binPath]
      } catch {
        /* ignore */
      }
      return []
    })(),
    '/usr/local/go/bin'
  ]
  const currentPath = process.env.PATH || ''
  const missing = candidatePaths.filter((p) => !currentPath.includes(p) && fs.existsSync(p))
  return missing.length > 0 ? `${missing.join(':')}:${currentPath}` : currentPath
}

export interface RunCommandOptions {
  // Force commands (e.g. the long-running UCL dev server) run in their own
  // reusable terminal and force-restart on re-run: any live instance is
  // terminated first so a fresh run always launches in place. Without this,
  // commands keep VS Code's default shared-panel behaviour.
  force?: boolean
  // The working directory, by default the first workspace folder.
  cwd?: string
}

/** Starts a command as a task; waitForTask takes what it returns, also before it resolves. */
export function runCommand(
  name: string,
  command: string,
  options: RunCommandOptions = {}
): Thenable<vscode.TaskExecution> | undefined {
  const workspaceFolder = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath
  if (!workspaceFolder) {
    notifyError('No workspace folder found')
    return
  }

  if (options.force) {
    // A forced task restarts: end its live runs, matched by name, so also those of another
    // command or directory, which VS Code would keep running beside the new one. An active run of
    // the same task would also keep executeTask() below from starting a new one.
    for (const active of vscode.tasks.taskExecutions) {
      if (active.task.source === 'CMK' && active.task.name === name) {
        active.terminate()
      }
    }
  }

  const cwd = options.cwd ?? workspaceFolder
  // VS Code takes tasks with equal definitions for one and the same, so the command and its
  // directory belong in it: the tests of two test_utils.py files must not share a task. That holds
  // as long as package.json declares no task type `cmk`, whose identity would then consist of the
  // declared properties only.
  const task = new vscode.Task(
    { type: 'cmk', task: name, command, cwd },
    vscode.TaskScope.Workspace,
    name,
    'CMK',
    new vscode.ShellExecution(command, { cwd, env: { PATH: getExtendedPath() } })
  )
  // Dedicated panel: the command reuses its own terminal across runs, so a
  // restart replaces the previous output in place instead of leaking terminals.
  task.presentationOptions = {
    reveal: vscode.TaskRevealKind.Always,
    ...(options.force ? { panel: vscode.TaskPanelKind.Dedicated } : {})
  }

  return vscode.tasks.executeTask(task)
}

/**
 * The exit code of a task, or undefined if it didn't start, had no process or outlived timeoutMs;
 * null waits as long as the task runs.
 */
export function waitForTask(
  execution: vscode.TaskExecution | Thenable<vscode.TaskExecution>,
  timeoutMs: number | null = 600000
): Promise<number | undefined> {
  return new Promise((resolve) => {
    // Listening before the execution is known, so that a quick task can't end unseen.
    const ended = new Map<vscode.TaskExecution, number | undefined>()
    let started: vscode.TaskExecution | undefined
    const onEnd = (ending: vscode.TaskExecution, exitCode: number | undefined): void => {
      if (started === undefined) {
        // The end of the process comes first, with the exit code.
        if (!ended.has(ending)) ended.set(ending, exitCode)
      } else if (ending === started) {
        finish(exitCode)
      }
    }
    const disposable = vscode.tasks.onDidEndTaskProcess((e) => onEnd(e.execution, e.exitCode))
    const fallback = vscode.tasks.onDidEndTask((e) => onEnd(e.execution, undefined))
    const timer = timeoutMs === null ? undefined : setTimeout(() => finish(undefined), timeoutMs)
    function finish(exitCode: number | undefined): void {
      disposable.dispose()
      fallback.dispose()
      clearTimeout(timer)
      resolve(exitCode)
    }
    Promise.resolve(execution).then(
      (known) => {
        started = known
        if (ended.has(known)) finish(ended.get(known))
      },
      (reason: unknown) => {
        // The caller reports the missing exit code in its own words.
        warn(`Task could not start: ${String(reason)}`)
        finish(undefined)
      }
    )
  })
}
