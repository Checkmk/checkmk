/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { execFile } from 'child_process'
import * as fs from 'fs'
import * as path from 'path'
import { promisify } from 'util'
import * as vscode from 'vscode'

import { shellEscape } from '../core/config'
import { editionArgs, effectiveEdition } from '../core/editions'
import { notifyError, notifyInfo, notifyWarn, showOutputChannel } from '../core/log'
import { runCommand, waitForTask } from '../core/tasks'
import { spawnEnv } from './process'

const execFileAsync = promisify(execFile)

const QUERY_TIMEOUT_MINUTES = 10

/**
 * Runs a bazel query with the given output format; undefined if the user cancelled it. With
 * keepGoing, packages with errors drop out of the answer, and a warning names the first error.
 */
export type BazelQuery = (
  expression: string,
  output: 'label' | 'label_kind',
  keepGoing?: boolean
) => Promise<string[] | undefined>

/** The real path of a file, or, if it is gone, the one its directory gives it. */
function realPath(file: string): string {
  try {
    return fs.realpathSync(file)
  } catch {
    const dir = path.dirname(file)
    return dir === file ? file : path.join(realPath(dir), path.basename(file))
  }
}

function isWithin(file: string, dir: string): boolean {
  return file === dir || file.startsWith(dir + path.sep)
}

const WORKSPACE_FILES = ['MODULE.bazel', 'REPO.bazel', 'WORKSPACE.bazel', 'WORKSPACE']

/**
 * A file and its Bazel workspace, which, as for Bazel, is the nearest directory above it with one
 * of the WORKSPACE_FILES, within the open folders. The file keeps the path it was opened with, as
 * Bazel names a symlinked source by its own path, if its directory and the workspace really lie
 * in an open folder. Otherwise its real path decides: Bazel's execroot links the checkout's
 * MODULE.bazel and looks like a workspace of its own, and runfiles lie outside the checkout.
 */
export function locateInWorkspace(
  filePath: string,
  folders: readonly string[]
): { filePath: string; wsPath: string } | undefined {
  const opened = locateWithin(filePath, folders)
  if (opened) {
    const realWorkspace = realPath(opened.wsPath)
    if (
      isWithin(realPath(path.dirname(opened.filePath)), realWorkspace) &&
      folders.some((folder) => isWithin(realWorkspace, realPath(folder)))
    ) {
      return opened
    }
  }
  return locateWithin(realPath(filePath), folders.map(realPath))
}

function locateWithin(
  file: string,
  folders: readonly string[]
): { filePath: string; wsPath: string } | undefined {
  const outermost = folders
    .filter((folder) => file.startsWith(folder + path.sep))
    .sort((a, b) => a.length - b.length)[0]
  if (outermost === undefined) return undefined
  for (let dir = path.dirname(file); isWithin(dir, outermost); dir = path.dirname(dir)) {
    if (hasFile(dir, WORKSPACE_FILES)) return { filePath: file, wsPath: dir }
    if (dir === outermost) break
  }
  return undefined
}

/** Bazel separates the parts of labels and test paths with slashes on every platform. */
function toBazelPath(relPath: string): string {
  return relPath.split(path.sep).join('/')
}

function hasFile(dir: string, names: string[]): boolean {
  return names.some((name) => {
    try {
      return fs.statSync(path.join(dir, name), { throwIfNoEntry: false })?.isFile() ?? false
    } catch {
      return false // e.g. no permission or a symlink loop
    }
  })
}

function findBazelPackage(filePath: string, wsPath: string): string | null {
  for (
    let dir = path.dirname(filePath);
    dir === wsPath || dir.startsWith(wsPath + path.sep);
    dir = path.dirname(dir)
  ) {
    if (hasFile(dir, ['BUILD.bazel', 'BUILD'])) return toBazelPath(path.relative(wsPath, dir))
    if (dir === wsPath) break
  }
  return null
}

export function bazelQuery(wsPath: string, signal: AbortSignal, bazel = 'bazel'): BazelQuery {
  return async (expression, output, keepGoing = false) => {
    // Plain output, also if a user's bazelrc asks for color or timestamps, so that error lines
    // start with "ERROR:".
    const args = [
      'query',
      '--color=no',
      '--noshow_timestamps',
      '--curses=no',
      `--output=${output}`,
      ...(keepGoing ? ['--keep_going'] : []),
      expression
    ]
    try {
      const { stdout } = await execFileAsync(bazel, args, {
        cwd: wsPath,
        env: spawnEnv(),
        encoding: 'utf-8',
        maxBuffer: 64 * 1024 * 1024,
        timeout: QUERY_TIMEOUT_MINUTES * 60 * 1000,
        signal
      })
      return stdout.split('\n').filter(Boolean)
    } catch (err) {
      if (signal.aborted) return undefined
      const { code, stdout, stderr } = err as { code?: number; stdout?: string; stderr?: string }
      const errors = (stderr ?? '').split('\n').filter((line) => line.startsWith('ERROR:'))
      // Exit code 3: the answer lacks the packages with errors, and with them maybe some tests.
      if (keepGoing && code === 3) {
        const cause = errors[0] ?? 'Bazel skipped packages with errors'
        void notifyWarn(
          `CMK: Some test targets may be missing: ${cause}`,
          stderr?.trim(),
          'Show Output'
        ).then((pick) => {
          if (pick === 'Show Output') showOutputChannel()
        })
        return (stdout ?? '').split('\n').filter(Boolean)
      }
      // A file that no rule lists is no target, so nothing depends on it. Bazel says the same
      // after any error in the BUILD file, which must show instead.
      if (errors.length > 0 && errors.every((line) => line.includes('not declared in package'))) {
        return []
      }
      throw err
    }
  }
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/** The regex for attr(srcs, …) that finds the rules listing one of the holders in their srcs. */
export function srcsPattern(holders: string[]): string {
  // attr() matches against srcs rendered as "[//a:b, //c:d]", where each label starts after the
  // bracket or a comma and a space, and ends with a comma or the bracket.
  return holders.map((holder) => `(\\[|, )${escapeRegExp(holder)}(,|\\])`).join('|')
}

/** The test targets that run a file; undefined if the user cancelled. */
export async function findTestTargets(
  filePath: string,
  wsPath: string,
  query: BazelQuery
): Promise<string[] | undefined> {
  const pkg = findBazelPackage(filePath, wsPath)
  if (pkg === null) return []
  const label = `//${pkg}:${toBazelPath(path.relative(path.join(wsPath, pkg), filePath))}`
  // Only the rules of its own package: this loads no other package, so it is quick.
  const lines = await query(`same_pkg_direct_rdeps("${label}")`, 'label_kind')
  if (lines === undefined) return undefined
  const rules = lines.map((line) => {
    const [kind, , ruleLabel] = line.split(' ')
    return { kind, label: ruleLabel }
  })
  const tests = rules.filter((rule) => rule.kind === 'py_test').map((rule) => rule.label)
  const holders = rules
    .filter((rule) => rule.kind === 'filegroup' || rule.kind === 'py_library')
    .map((rule) => rule.label)
  if (holders.length === 0) return tests

  // A filegroup or library in their srcs can hand the file to tests, also to those of other
  // packages below the same top directory, which may also list the file itself. A broken BUILD
  // file there must not hide the others.
  const universe = pkg ? `//${pkg.split('/')[0]}/...` : '//...'
  const pattern = srcsPattern([...holders, label])
  const more = await query(
    `kind('^py_test rule$', attr(srcs, '${pattern}', ${universe}))`,
    'label',
    true
  )
  if (more === undefined) return undefined
  return [...new Set([...tests, ...more])]
}

export async function testTargetOrNotify(
  filePath: string,
  wsPath: string,
  makeQuery: (signal: AbortSignal) => BazelQuery = (signal) => bazelQuery(wsPath, signal)
): Promise<string | undefined> {
  let targets: string[] | undefined
  try {
    targets = await vscode.window.withProgress(
      {
        location: vscode.ProgressLocation.Notification,
        title: 'CMK: Asking Bazel which tests run this file…',
        cancellable: true
      },
      (_progress, token) => {
        const controller = new AbortController()
        token.onCancellationRequested(() => controller.abort())
        return findTestTargets(filePath, wsPath, makeQuery(controller.signal))
      }
    )
  } catch (err) {
    // VS Code shows the detail of a notification only in modal dialogs, so the reason goes into
    // the message, and the output channel gets all of stderr. The first error is the cause, and
    // after a timeout the last line says what Bazel was waiting for, e.g. another command.
    const { code, killed, stderr } = err as { code?: string; killed?: boolean; stderr?: string }
    const output = stderr?.trim() ?? ''
    const lines = output.split('\n')
    const last = lines.at(-1)
    const reason =
      code === 'ERR_CHILD_PROCESS_STDIO_MAXBUFFER'
        ? 'its answer is too long'
        : killed
          ? `no answer within ${QUERY_TIMEOUT_MINUTES} minutes${last ? ` (${last})` : ''}`
          : lines.find((line) => line.startsWith('ERROR:')) || last || String(err)
    void notifyError(`CMK: Bazel query failed: ${reason}`, output || reason, 'Show Output').then(
      (pick) => {
        if (pick === 'Show Output') showOutputChannel()
      }
    )
    return undefined
  }
  if (targets === undefined) return undefined
  if (targets.length === 0) {
    const relPath = toBazelPath(path.relative(wsPath, filePath))
    notifyError(`CMK: Could not find a Bazel test target for ${relPath}`)
    return undefined
  }
  if (targets.length === 1) return targets[0]
  return vscode.window.showQuickPick(targets, {
    placeHolder: 'Choose the test target to run this file with'
  })
}

export function bazelTestCommand(target: string, bazelArgs: string[], testArgs: string[]): string {
  return [
    `bazel test ${shellEscape(target)}`,
    ...bazelArgs,
    '--test_output=streamed',
    ...testArgs.map((arg) => `--test_arg=${shellEscape(arg)}`)
  ].join(' ')
}

function indentOf(line: string): number {
  return line.length - line.trimStart().length
}

/**
 * The pytest names of the test function around a line, e.g. ['TestX', 'test_y'], found by
 * indentation: the line if it starts a def or class, and each def or class above it that is
 * indented less than every line in between. Blank lines, comments and lines that close a bracket
 * don't count, but a multi-line string indented less hides the test. A decorator, @ and a dotted
 * name, also a line of its arguments, belongs to the def or class below it. pytest collects the
 * outermost def, inside test classes.
 */
export function testAtLine(lines: readonly string[], line: number): string[] | undefined {
  const header = /^(\s*)(class|(?:async\s+)?def)\s+([\p{L}\p{M}\p{N}\p{Pc}]+)/u
  const decorator = /^\s*@[\w.]+\s*(\(.*|#.*)?$/s
  const tellsNoBlock = (text: string): boolean => /^\s*([)\]}#]|$)/.test(text)
  // A line in the arguments of a decorator counts as the decorator: the first decorator or header
  // above the line that is indented less than every line in between tells.
  let floor = tellsNoBlock(lines[line] ?? '') ? Infinity : indentOf(lines[line])
  for (let i = line - 1; i >= 0 && floor > 0; i--) {
    const text = lines[i]
    if (tellsNoBlock(text) || indentOf(text) >= floor) continue
    if (decorator.test(text)) line = i
    if (decorator.test(text) || header.test(text)) break
    floor = indentOf(text)
  }
  if (decorator.test(lines[line] ?? '')) {
    const depth = indentOf(lines[line])
    for (let i = line + 1; i < lines.length; i++) {
      const text = lines[i]
      if (tellsNoBlock(text) || indentOf(text) > depth || decorator.test(text)) continue
      if (indentOf(text) === depth && header.test(text)) line = i
      break
    }
  }
  const enclosing: { isClass: boolean; name: string }[] = []
  let depth = Infinity
  for (let i = line; i >= 0; i--) {
    const text = lines[i]
    const match = text.match(header)
    if (match && (i === line || match[1].length < depth)) {
      enclosing.unshift({ isClass: match[2] === 'class', name: match[3] })
      depth = match[1].length
    } else if (!tellsNoBlock(text)) {
      // Above a def, a line indented less that opens no block is in a string, which hides the test.
      const opensBlock = /[:([{]\s*(#.*)?$/.test(text)
      if (indentOf(text) < depth && !opensBlock && enclosing.some((block) => !block.isClass)) {
        return undefined
      }
      depth = Math.min(depth, indentOf(text))
    }
  }
  const outermostDef = enclosing.findIndex((block) => !block.isClass)
  if (outermostDef < 0 || !enclosing[outermostDef].name.startsWith('test')) return undefined
  return enclosing.slice(0, outermostDef + 1).map((block) => block.name)
}

/** Whether the bases of the file's class of that name name a TestCase, e.g. unittest.TestCase. */
function derivesFromTestCase(lines: readonly string[], name: string): boolean {
  const header = new RegExp(`^\\s*class\\s+${name}\\s*\\(([^)]*)\\)`)
  // The bases can span lines.
  return lines.some((_, i) =>
    /TestCase\b/.test(
      lines
        .slice(i, i + 10)
        .join(' ')
        .match(header)?.[1] ?? ''
    )
  )
}

/** Runs the tests of a file, or the test the given names lead to within it. */
export async function runFileTests(
  filePath: string,
  wsPath: string,
  label: string,
  testPath: string[],
  makeQuery?: (signal: AbortSignal) => BazelQuery
): Promise<void> {
  const target = await testTargetOrNotify(filePath, wsPath, makeQuery)
  if (!target) return

  // A pytest node ID, e.g. pkg/test_x.py::TestX::test_y, selects exactly that test.
  const nodeId = [toBazelPath(path.relative(wsPath, filePath)), ...testPath].join('::')
  const edition = editionArgs(effectiveEdition(wsPath), wsPath)
  const cmd = bazelTestCommand(target, edition, [nodeId])

  const started = runCommand(`Test: ${label}`, cmd, { cwd: wsPath })
  if (!started) return

  // Waiting starts with the task, and tests can take longer than any fixed limit.
  const exitCode = await waitForTask(started, null)
  if (exitCode === 0) {
    notifyInfo(`CMK: Tests passed for ${label}`, target)
  } else if (exitCode === undefined) {
    // The task didn't start, or it ended without an exit code, e.g. when its terminal was killed.
    notifyError(`CMK: Tests for ${label} did not run to the end`, target)
  } else {
    notifyError(`CMK: Tests failed for ${label}`, `${target} — exit code ${exitCode}`)
  }
}

function locateOrNotify(uri: vscode.Uri): { filePath: string; wsPath: string } | undefined {
  const folders = vscode.workspace.workspaceFolders?.map((folder) => folder.uri.fsPath) ?? []
  const located = locateInWorkspace(uri.fsPath, folders)
  if (!located) {
    notifyError(`CMK: ${path.basename(uri.fsPath)} is in no Bazel workspace of the open folders.`)
  }
  return located
}

export function registerBazelTestRunner(
  makeQuery?: (signal: AbortSignal) => BazelQuery
): vscode.Disposable[] {
  const disposables: vscode.Disposable[] = []

  disposables.push(
    vscode.commands.registerCommand('cmk.bazelTestFile', async () => {
      const editor = vscode.window.activeTextEditor
      if (!editor) {
        notifyWarn('CMK: No active editor.')
        return
      }

      if (!editor.document.uri.fsPath.endsWith('.py')) {
        notifyWarn('CMK: Not a Python file.')
        return
      }

      const located = locateOrNotify(editor.document.uri)
      if (!located) return
      const { filePath, wsPath } = located

      await runFileTests(filePath, wsPath, path.basename(filePath), [], makeQuery)
    })
  )

  disposables.push(
    vscode.commands.registerCommand('cmk.bazelTestFunction', async () => {
      const editor = vscode.window.activeTextEditor
      if (!editor) {
        notifyWarn('CMK: No active editor.')
        return
      }

      if (!editor.document.uri.fsPath.endsWith('.py')) {
        notifyWarn('CMK: Not a Python file.')
        return
      }

      const located = locateOrNotify(editor.document.uri)
      if (!located) return
      const { filePath, wsPath } = located

      const doc = editor.document
      const lines = Array.from({ length: doc.lineCount }, (_, i) => doc.lineAt(i).text)
      const test = testAtLine(lines, editor.selection.active.line)
      if (!test) {
        notifyWarn('CMK: No test function at the cursor.')
        return
      }
      // pytest collects tests only from classes named Test... and from unittest.TestCase subclasses,
      // the others through subclasses.
      const uncollected = test
        .slice(0, -1)
        .find((name) => !name.startsWith('Test') && !derivesFromTestCase(lines, name))
      if (uncollected) {
        notifyWarn(
          `CMK: pytest collects no tests from class ${uncollected}, as its name doesn't start with Test and its bases name no TestCase.`
        )
        return
      }

      await runFileTests(filePath, wsPath, test.join('::'), test, makeQuery)
    })
  )

  return disposables
}
