/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as vscode from 'vscode'

import {
  type BazelQuery,
  bazelQuery,
  bazelTestCommand,
  findTestTargets,
  locateInWorkspace,
  registerBazelTestRunner,
  runFileTests,
  srcsPattern,
  testAtLine,
  testTargetOrNotify
} from '../../src/testing/bazelTest'

let wsPath: string

beforeEach(() => {
  // The real path, as the extension resolves symlinks, e.g. of macOS's /var.
  wsPath = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'cmk-bazel-test-')))
})

afterEach(() => {
  fs.rmSync(wsPath, { recursive: true, force: true })
  vi.restoreAllMocks()
})

function write(relPath: string, content = ''): string {
  const file = path.join(wsPath, relPath)
  fs.mkdirSync(path.dirname(file), { recursive: true })
  fs.writeFileSync(file, content)
  return file
}

interface Run {
  name: string
  command?: string
  cwd?: string
}

/** Collects the tasks that run, each of which ends with the exit code after it ran for a while. */
function runningTasks(exitCode = 0, runningMs = 0): Run[] {
  const runs: Run[] = []
  type Listener = (event: { execution: vscode.TaskExecution; exitCode?: number }) => void
  let ended: Listener = () => {}
  vi.spyOn(vscode.tasks, 'onDidEndTaskProcess').mockImplementation(((listener: Listener) => {
    ended = listener
    return { dispose: () => {} }
  }) as never)
  vi.spyOn(vscode.tasks, 'executeTask').mockImplementation(async (task: vscode.Task) => {
    const shell = task.execution as vscode.ShellExecution
    runs.push({ name: task.name, command: shell.commandLine, cwd: shell.options?.cwd })
    const execution = { task } as vscode.TaskExecution
    setTimeout(() => ended({ execution, exitCode }), runningMs)
    return execution
  })
  return runs
}

/** Answers exactly the given queries, or fails with the given error, and fails on any other. */
function fakeQuery(answers: Record<string, string[] | undefined | Error>): BazelQuery {
  return async (expression, output, keepGoing) => {
    const key = `${output}${keepGoing ? ' --keep_going' : ''}: ${expression}`
    if (!(key in answers)) throw new Error(`unexpected query: ${key}`)
    const answer = answers[key]
    if (answer instanceof Error) throw answer
    return answer
  }
}

describe('findTestTargets', () => {
  it('finds the tests of the package that list the file', async () => {
    write('pkg/BUILD')
    const file = write('pkg/sub/test_x.py')
    const query = fakeQuery({
      'label_kind: same_pkg_direct_rdeps("//pkg:sub/test_x.py")': [
        'py_test rule //pkg:b',
        'pytest_paths rule //pkg:b.pytest_paths',
        '_py_venv_binary rule //pkg:b.venv'
      ]
    })

    expect(await findTestTargets(file, wsPath, query)).toEqual(['//pkg:b'])
  })

  it('finds the package of a BUILD.bazel file', async () => {
    write('pkg/BUILD.bazel')
    const file = write('pkg/test_x.py')
    const query = fakeQuery({
      'label_kind: same_pkg_direct_rdeps("//pkg:test_x.py")': ['py_test rule //pkg:unit']
    })

    expect(await findTestTargets(file, wsPath, query)).toEqual(['//pkg:unit'])
  })

  it('finds the tests below the top directory that get the file through their srcs', async () => {
    write('tests/common/BUILD')
    const file = write('tests/common/test_x.py')
    const query = fakeQuery({
      'label_kind: same_pkg_direct_rdeps("//tests/common:test_x.py")': [
        'filegroup rule //tests/common:tests.all',
        'py_library rule //tests/common:common',
        'py_test rule //tests/common:unit'
      ],
      "label --keep_going: kind('^py_test rule$', attr(srcs, '(\\[|, )//tests/common:tests\\.all(,|\\])|(\\[|, )//tests/common:common(,|\\])|(\\[|, )//tests/common:test_x\\.py(,|\\])', //tests/...))":
        ['//tests/common:unit', '//tests/edition:edition']
    })

    expect(await findTestTargets(file, wsPath, query)).toEqual([
      '//tests/common:unit',
      '//tests/edition:edition'
    ])
  })

  it('finds the tests of the whole workspace for a file of the root package', async () => {
    write('BUILD')
    const file = write('test_x.py')
    const query = fakeQuery({
      'label_kind: same_pkg_direct_rdeps("//:test_x.py")': ['filegroup rule //:tests'],
      "label --keep_going: kind('^py_test rule$', attr(srcs, '(\\[|, )//:tests(,|\\])|(\\[|, )//:test_x\\.py(,|\\])', //...))":
        ['//tests:root']
    })

    expect(await findTestTargets(file, wsPath, query)).toEqual(['//tests:root'])
  })

  it('fails if the search beyond the package fails, even if the package has tests', async () => {
    write('pkg/BUILD')
    const file = write('pkg/test_x.py')
    const query = fakeQuery({
      'label_kind: same_pkg_direct_rdeps("//pkg:test_x.py")': [
        'filegroup rule //pkg:tests',
        'py_test rule //pkg:unit'
      ],
      "label --keep_going: kind('^py_test rule$', attr(srcs, '(\\[|, )//pkg:tests(,|\\])|(\\[|, )//pkg:test_x\\.py(,|\\])', //pkg/...))":
        new Error('Command failed: bazel query')
    })

    await expect(findTestTargets(file, wsPath, query)).rejects.toThrow('Command failed')
  })

  it('finds the package past a BUILD file it cannot read, e.g. a symlink loop', async () => {
    write('pkg/BUILD')
    const file = write('pkg/sub/test_x.py')
    fs.symlinkSync('BUILD', path.join(wsPath, 'pkg', 'sub', 'BUILD'))
    const query = fakeQuery({
      'label_kind: same_pkg_direct_rdeps("//pkg:sub/test_x.py")': ['py_test rule //pkg:unit']
    })

    expect(await findTestTargets(file, wsPath, query)).toEqual(['//pkg:unit'])
  })

  it('finds no test if only other rules list the file', async () => {
    write('pkg/BUILD')
    const file = write('pkg/tool.py')
    const query = fakeQuery({
      'label_kind: same_pkg_direct_rdeps("//pkg:tool.py")': ['py_binary rule //pkg:tool']
    })

    expect(await findTestTargets(file, wsPath, query)).toEqual([])
  })

  it('stops when the user cancels a query', async () => {
    write('tests/common/BUILD')
    const file = write('tests/common/test_x.py')
    const query = fakeQuery({
      'label_kind: same_pkg_direct_rdeps("//tests/common:test_x.py")': [
        'filegroup rule //tests/common:tests'
      ],
      "label --keep_going: kind('^py_test rule$', attr(srcs, '(\\[|, )//tests/common:tests(,|\\])|(\\[|, )//tests/common:test_x\\.py(,|\\])', //tests/...))":
        undefined
    })

    expect(await findTestTargets(file, wsPath, query)).toBeUndefined()
  })

  it('finds no test for a file next to the workspace', async () => {
    write('pkg/BUILD')
    const sibling = `${wsPath}-other`
    fs.mkdirSync(path.join(sibling, 'pkg'), { recursive: true })
    fs.writeFileSync(path.join(sibling, 'pkg', 'BUILD'), '')

    try {
      const targets = await findTestTargets(
        path.join(sibling, 'pkg', 'test_x.py'),
        wsPath,
        fakeQuery({})
      )

      expect(targets).toEqual([])
    } finally {
      fs.rmSync(sibling, { recursive: true, force: true })
    }
  })
})

describe('locateInWorkspace', () => {
  it('finds the workspace of a file in any of the open folders', () => {
    const other = path.join(wsPath, 'other')
    write('first/MODULE.bazel')
    write('other/MODULE.bazel')
    const file = write('other/pkg/test_x.py')

    expect(locateInWorkspace(file, [path.join(wsPath, 'first'), other])).toEqual({
      filePath: file,
      wsPath: other
    })
  })

  it('finds the file through a symlinked workspace folder', () => {
    write('checkout/MODULE.bazel')
    const file = write('checkout/pkg/test_x.py')
    const link = path.join(wsPath, 'link')
    fs.symlinkSync(path.join(wsPath, 'checkout'), link)

    expect(locateInWorkspace(file, [link])).toEqual({
      filePath: file,
      wsPath: path.join(wsPath, 'checkout')
    })
  })

  it('finds the file opened through a symlink, e.g. in the runfiles', () => {
    write('checkout/MODULE.bazel')
    const file = write('checkout/pkg/test_x.py')
    const runfile = path.join(wsPath, 'runfiles_test_x.py')
    fs.symlinkSync(file, runfile)

    expect(locateInWorkspace(runfile, [path.join(wsPath, 'checkout')])).toEqual({
      filePath: file,
      wsPath: path.join(wsPath, 'checkout')
    })
  })

  it('looks past a subdirectory opened as a folder of its own', () => {
    write('checkout/MODULE.bazel')
    const file = write('checkout/sub/pkg/test_x.py')
    const checkout = path.join(wsPath, 'checkout')

    expect(locateInWorkspace(file, [path.join(checkout, 'sub'), checkout])?.wsPath).toBe(checkout)
  })

  it('takes the nearest workspace above the file, as Bazel does', () => {
    write('checkout/MODULE.bazel')
    write('checkout/worktree/MODULE.bazel')
    const file = write('checkout/worktree/pkg/test_x.py')

    expect(locateInWorkspace(file, [path.join(wsPath, 'checkout')])?.wsPath).toBe(
      path.join(wsPath, 'checkout', 'worktree')
    )
  })

  it('also takes a workspace without a MODULE.bazel', () => {
    write('checkout/WORKSPACE')
    const file = write('checkout/pkg/test_x.py')

    expect(locateInWorkspace(file, [path.join(wsPath, 'checkout')])?.wsPath).toBe(
      path.join(wsPath, 'checkout')
    )
  })

  it('keeps the paths of a folder opened through a symlink', () => {
    write('checkout/MODULE.bazel')
    write('checkout/pkg/test_x.py')
    const link = path.join(wsPath, 'link')
    fs.symlinkSync(path.join(wsPath, 'checkout'), link)
    const file = path.join(link, 'pkg', 'test_x.py')

    expect(locateInWorkspace(file, [link])).toEqual({ filePath: file, wsPath: link })
  })

  it('keeps the path of a symlinked source, which Bazel names by it', () => {
    write('checkout/MODULE.bazel')
    write('checkout/pkg/target.py')
    const source = path.join(wsPath, 'checkout', 'pkg', 'test_x.py')
    fs.symlinkSync('target.py', source)

    expect(locateInWorkspace(source, [path.join(wsPath, 'checkout')])?.filePath).toBe(source)
  })

  it('finds a deleted file through a symlinked folder', () => {
    write('checkout/MODULE.bazel')
    write('checkout/pkg/BUILD')
    const link = path.join(wsPath, 'link')
    fs.symlinkSync(path.join(wsPath, 'checkout'), link)

    expect(locateInWorkspace(path.join(wsPath, 'checkout', 'pkg', 'gone.py'), [link])).toEqual({
      filePath: path.join(wsPath, 'checkout', 'pkg', 'gone.py'),
      wsPath: path.join(wsPath, 'checkout')
    })
  })

  it("takes the checkout for a file opened through Bazel's execroot", () => {
    write('checkout/MODULE.bazel')
    const file = write('checkout/tests/test_x.py')
    const checkout = path.join(wsPath, 'checkout')
    // The execroot links the checkout's top-level entries, also MODULE.bazel.
    fs.mkdirSync(path.join(wsPath, 'execroot'))
    fs.symlinkSync(
      path.join(checkout, 'MODULE.bazel'),
      path.join(wsPath, 'execroot', 'MODULE.bazel')
    )
    fs.symlinkSync(path.join(checkout, 'tests'), path.join(wsPath, 'execroot', 'tests'))
    fs.symlinkSync(path.join(wsPath, 'execroot'), path.join(checkout, 'bazel-checkout'))
    const opened = path.join(checkout, 'bazel-checkout', 'tests', 'test_x.py')

    expect(locateInWorkspace(opened, [checkout])).toEqual({ filePath: file, wsPath: checkout })
  })

  it("takes the checkout for a file in the runfiles below Bazel's execroot", () => {
    write('checkout/MODULE.bazel')
    const file = write('checkout/tests/test_x.py')
    const checkout = path.join(wsPath, 'checkout')
    // The execroot holds bazel-out as a real directory, next to its links into the checkout.
    const runfiles = path.join(wsPath, 'execroot', 'bazel-out', 't.runfiles', '_main', 'tests')
    fs.mkdirSync(runfiles, { recursive: true })
    fs.symlinkSync(file, path.join(runfiles, 'test_x.py'))
    fs.symlinkSync(
      path.join(checkout, 'MODULE.bazel'),
      path.join(wsPath, 'execroot', 'MODULE.bazel')
    )
    fs.symlinkSync(path.join(wsPath, 'execroot'), path.join(checkout, 'bazel-checkout'))
    const opened = path.join(
      checkout,
      'bazel-checkout',
      'bazel-out',
      't.runfiles',
      '_main',
      'tests',
      'test_x.py'
    )

    expect(locateInWorkspace(opened, [checkout])).toEqual({ filePath: file, wsPath: checkout })
  })

  it("takes the source for a file opened from Bazel's runfiles", () => {
    write('checkout/MODULE.bazel')
    const file = write('checkout/tests/test_x.py')
    const checkout = path.join(wsPath, 'checkout')
    const runfiles = path.join(wsPath, 'bin', 't.runfiles', '_main', 'tests')
    fs.mkdirSync(runfiles, { recursive: true })
    fs.symlinkSync(file, path.join(runfiles, 'test_x.py'))
    fs.symlinkSync(path.join(wsPath, 'bin'), path.join(checkout, 'bazel-bin'))
    const opened = path.join(checkout, 'bazel-bin', 't.runfiles', '_main', 'tests', 'test_x.py')

    expect(locateInWorkspace(opened, [checkout])).toEqual({ filePath: file, wsPath: checkout })
  })

  it('skips a workspace file it cannot read, e.g. a symlink loop', () => {
    write('checkout/MODULE.bazel')
    const file = write('checkout/pkg/test_x.py')
    fs.symlinkSync('MODULE.bazel', path.join(wsPath, 'checkout', 'pkg', 'MODULE.bazel'))

    expect(locateInWorkspace(file, [path.join(wsPath, 'checkout')])?.wsPath).toBe(
      path.join(wsPath, 'checkout')
    )
  })

  it('finds no workspace above the open folders', () => {
    write('checkout/MODULE.bazel')
    const file = write('checkout/sub/pkg/test_x.py')

    expect(locateInWorkspace(file, [path.join(wsPath, 'checkout', 'sub')])).toBeUndefined()
  })

  it('finds no workspace for a file outside them', () => {
    write('checkout/MODULE.bazel')
    write('plain/README.md')
    const file = write('plain/test_x.py')

    expect(
      locateInWorkspace(file, [path.join(wsPath, 'checkout'), path.join(wsPath, 'plain')])
    ).toBeUndefined()
  })
})

describe('srcsPattern', () => {
  it('matches the srcs that list one of the holders', () => {
    const pattern = new RegExp(srcsPattern(['//pkg:tests', '//pkg:a.b']))

    expect(pattern.test('[//x:y.py, //pkg:tests]')).toBe(true)
    expect(pattern.test('[//pkg:a.b, //x:y.py]')).toBe(true)
  })

  it('matches no label that only starts like a holder', () => {
    const pattern = new RegExp(srcsPattern(['//pkg:tests', '//pkg:a.b']))

    expect(pattern.test('[//pkg:tests_slow]')).toBe(false)
    expect(pattern.test('[//pkg:axb]')).toBe(false)
  })

  it('matches no label that only ends like a holder', () => {
    const pattern = new RegExp(srcsPattern(['//pkg:tests']))

    expect(pattern.test('[@other//pkg:tests]')).toBe(false)
    expect(pattern.test('[//x:y.py, @other//pkg:tests]')).toBe(false)
  })
})

describe('bazelQuery', () => {
  function fakeBazel(script: string): string {
    const file = write('bin/bazel', `#!/bin/sh\n${script}\n`)
    fs.chmodSync(file, 0o755)
    return file
  }

  it('hands the expression and the output format to Bazel', async () => {
    const query = bazelQuery(wsPath, new AbortController().signal, fakeBazel('printf "%s\\n" "$@"'))

    expect(await query("kind('x', //...)", 'label_kind')).toEqual([
      'query',
      '--color=no',
      '--noshow_timestamps',
      '--curses=no',
      '--output=label_kind',
      "kind('x', //...)"
    ])
  })

  it('passes --keep_going if asked to', async () => {
    const query = bazelQuery(wsPath, new AbortController().signal, fakeBazel('printf "%s\\n" "$@"'))

    expect(await query('//x/...', 'label', true)).toEqual([
      'query',
      '--color=no',
      '--noshow_timestamps',
      '--curses=no',
      '--output=label',
      '--keep_going',
      '//x/...'
    ])
  })

  it('answers without the packages with errors and warns about them', async () => {
    const showWarning = vi.spyOn(vscode.window, 'showWarningMessage')
    const bazel = fakeBazel(
      'echo //pkg:unit\necho "ERROR: package contains errors: broken" >&2\nexit 3'
    )
    const query = bazelQuery(wsPath, new AbortController().signal, bazel)

    expect(await query('//...', 'label', true)).toEqual(['//pkg:unit'])
    expect(showWarning).toHaveBeenCalledWith(
      'CMK: Some test targets may be missing: ERROR: package contains errors: broken',
      expect.anything(),
      'Show Output'
    )
  })

  it('warns also if the packages with errors leave no answer', async () => {
    const showWarning = vi.spyOn(vscode.window, 'showWarningMessage')
    const bazel = fakeBazel('echo "ERROR: package contains errors: broken" >&2\nexit 3')
    const query = bazelQuery(wsPath, new AbortController().signal, bazel)

    expect(await query('//...', 'label', true)).toEqual([])
    expect(showWarning).toHaveBeenCalledOnce()
  })

  it('finds no rule for a file that no rule lists', async () => {
    const bazel = fakeBazel(
      "echo \"ERROR: no such target '//pkg:x.py': target 'x.py' not declared in package 'pkg'\" >&2\nexit 7"
    )
    const query = bazelQuery(wsPath, new AbortController().signal, bazel)

    expect(await query('same_pkg_direct_rdeps("//pkg:x.py")', 'label_kind')).toEqual([])
  })

  it('fails with the errors of the BUILD file that should list the file', async () => {
    const bazel = fakeBazel(
      [
        'echo "ERROR: /ws/pkg/BUILD:3:1: syntax error at \'newline\'" >&2',
        "echo \"ERROR: no such target '//pkg:x.py': target 'x.py' not declared in package 'pkg'\" >&2",
        'exit 7'
      ].join('\n')
    )
    const query = bazelQuery(wsPath, new AbortController().signal, bazel)

    await expect(query('same_pkg_direct_rdeps("//pkg:x.py")', 'label_kind')).rejects.toMatchObject({
      stderr: expect.stringContaining('syntax error')
    })
  })

  it('fails with the other errors of Bazel', async () => {
    const bazel = fakeBazel('echo "ERROR: no such package \'nope\'" >&2\nexit 7')
    const query = bazelQuery(wsPath, new AbortController().signal, bazel)

    await expect(query('//nope/...', 'label')).rejects.toMatchObject({
      stderr: expect.stringContaining("no such package 'nope'")
    })
  })

  it('runs Bazel in the workspace', async () => {
    const query = bazelQuery(wsPath, new AbortController().signal, fakeBazel('pwd -P'))

    expect(await query('//...', 'label')).toEqual([fs.realpathSync(wsPath)])
  })

  it('gives up when the user cancels', async () => {
    const controller = new AbortController()
    const running = bazelQuery(
      wsPath,
      controller.signal,
      fakeBazel('exec sleep 60')
    )('//...', 'label')

    controller.abort()

    expect(await running).toBeUndefined()
  })
})

describe('testTargetOrNotify', () => {
  function testFile(): string {
    write('pkg/BUILD')
    return write('pkg/test_x.py')
  }

  function answering(lines: string[] | undefined): () => BazelQuery {
    return () => fakeQuery({ 'label_kind: same_pkg_direct_rdeps("//pkg:test_x.py")': lines })
  }

  function failing(err: object): () => BazelQuery {
    return () => async () => {
      throw Object.assign(new Error('Command failed: bazel query'), err)
    }
  }

  it('takes the only test target without asking', async () => {
    const pick = vi.spyOn(vscode.window, 'showQuickPick')

    const target = await testTargetOrNotify(
      testFile(),
      wsPath,
      answering(['py_test rule //pkg:unit'])
    )

    expect(target).toBe('//pkg:unit')
    expect(pick).not.toHaveBeenCalled()
  })

  it('lets the user choose among several test targets', async () => {
    const pick = vi.spyOn(vscode.window, 'showQuickPick').mockResolvedValue('//pkg:b' as never)

    const target = await testTargetOrNotify(
      testFile(),
      wsPath,
      answering(['py_test rule //pkg:a', 'py_test rule //pkg:b'])
    )

    expect(target).toBe('//pkg:b')
    expect(pick).toHaveBeenCalledWith(['//pkg:a', '//pkg:b'], expect.anything())
  })

  it('reports a file that no test runs', async () => {
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')

    const target = await testTargetOrNotify(testFile(), wsPath, answering([]))

    expect(target).toBeUndefined()
    expect(showError).toHaveBeenCalledWith(
      'CMK: Could not find a Bazel test target for pkg/test_x.py'
    )
  })

  it('reports a query that got no answer in time', async () => {
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')

    await testTargetOrNotify(testFile(), wsPath, failing({ killed: true }))

    expect(showError).toHaveBeenCalledWith(
      'CMK: Bazel query failed: no answer within 10 minutes',
      expect.anything(),
      'Show Output'
    )
  })

  it('reports what kept Bazel busy when the query timed out', async () => {
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')
    const stderr = 'Another command (pid=1) is running. Waiting for it to complete on the server...'

    await testTargetOrNotify(testFile(), wsPath, failing({ killed: true, stderr }))

    expect(showError).toHaveBeenCalledWith(
      `CMK: Bazel query failed: no answer within 10 minutes (${stderr})`,
      expect.anything(),
      'Show Output'
    )
  })

  it('reports an answer too long to take', async () => {
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')

    await testTargetOrNotify(
      testFile(),
      wsPath,
      failing({ code: 'ERR_CHILD_PROCESS_STDIO_MAXBUFFER', killed: true })
    )

    expect(showError).toHaveBeenCalledWith(
      'CMK: Bazel query failed: its answer is too long',
      expect.anything(),
      'Show Output'
    )
  })

  it('reports the first error of a failed query and passes all of stderr on', async () => {
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')
    const loading = Array.from({ length: 6 }, (_, i) => `Loading: ${i} packages loaded`)
    const errors = ['ERROR: pkg/BUILD:3:1: syntax error', "ERROR: no such target '//pkg:x.py'"]
    const stderr = [...loading, ...errors].join('\n')

    await testTargetOrNotify(testFile(), wsPath, failing({ stderr }))

    expect(showError).toHaveBeenCalledWith(
      'CMK: Bazel query failed: ERROR: pkg/BUILD:3:1: syntax error',
      { detail: stderr },
      'Show Output'
    )
  })

  it('cancels the query when the user cancels its progress notification', async () => {
    let cancel = () => {}
    vi.spyOn(vscode.window, 'withProgress').mockImplementation((async (
      _options: unknown,
      task: (progress: unknown, token: unknown) => Promise<unknown>
    ) =>
      task(
        { report: () => {} },
        {
          onCancellationRequested: (listener: () => void) => {
            cancel = listener
            return { dispose: () => {} }
          }
        }
      )) as never)
    let querySignal: AbortSignal | undefined

    const target = await testTargetOrNotify(testFile(), wsPath, (signal) => {
      querySignal = signal
      return async () => {
        cancel()
        return signal.aborted ? undefined : ['py_test rule //pkg:unit']
      }
    })

    expect(querySignal?.aborted).toBe(true)
    expect(target).toBeUndefined()
  })

  it('reports a missing Bazel', async () => {
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')

    await testTargetOrNotify(testFile(), wsPath, (signal) =>
      bazelQuery(wsPath, signal, path.join(wsPath, 'no-bazel'))
    )

    expect(showError).toHaveBeenCalledWith(
      expect.stringContaining('ENOENT'),
      expect.anything(),
      'Show Output'
    )
  })

  it('stops quietly when the user cancels', async () => {
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')

    const target = await testTargetOrNotify(testFile(), wsPath, answering(undefined))

    expect(target).toBeUndefined()
    expect(showError).not.toHaveBeenCalled()
  })
})

describe('bazelTestCommand', () => {
  it('passes the Bazel args first and then each test arg on its own', () => {
    expect(
      bazelTestCommand('//pkg:unit', ['--cmk_edition=pro'], ['pkg/test_x.py', '-k', 'y'])
    ).toBe(
      "bazel test '//pkg:unit' --cmk_edition=pro --test_output=streamed" +
        " --test_arg='pkg/test_x.py' --test_arg='-k' --test_arg='y'"
    )
  })
})

describe('testAtLine', () => {
  it('finds the test function around a line', () => {
    const lines = ['def test_a() -> None:', '    x = 1', '    assert x']

    expect(testAtLine(lines, 2)).toEqual(['test_a'])
  })

  it('names the test classes of a test method', () => {
    const lines = [
      'class TestA:',
      '    class TestB:',
      '        def test_c(self) -> None:',
      '            pass'
    ]

    expect(testAtLine(lines, 3)).toEqual(['TestA', 'TestB', 'test_c'])
  })

  it('takes the test that a nested function belongs to', () => {
    const lines = ['def test_a() -> None:', '    def inner() -> int:', '        return 1']

    expect(testAtLine(lines, 2)).toEqual(['test_a'])
  })

  it('finds no test in a helper below a test', () => {
    const lines = ['def test_a() -> None:', '    pass', '', 'def helper() -> int:', '    return 1']

    expect(testAtLine(lines, 4)).toBeUndefined()
  })

  it('finds the test whose signature spans the line', () => {
    const lines = ['def test_a(', '    x: int,', ') -> None:', '    pass']

    expect(testAtLine(lines, 1)).toEqual(['test_a'])
  })

  it('finds the test whose signature ends at the line', () => {
    const lines = ['def test_a(', '    x: int,', ') -> None:', '    pass']

    expect(testAtLine(lines, 2)).toEqual(['test_a'])
  })

  it('finds the test that starts at the line', () => {
    const lines = ['class TestA:', '    async def test_b(self) -> None:', '        pass']

    expect(testAtLine(lines, 1)).toEqual(['TestA', 'test_b'])
  })

  it('finds no test at a class line', () => {
    const lines = ['class TestA:', '    def test_b(self) -> None:', '        pass']

    expect(testAtLine(lines, 0)).toBeUndefined()
  })

  it('finds no test in a statement below a test', () => {
    const lines = ['def test_a() -> None:', '    pass', '', 'CASES = [', '    1,', ']']

    expect(testAtLine(lines, 4)).toBeUndefined()
  })

  it('finds no test in a class attribute below a test method', () => {
    const lines = [
      'class TestA:',
      '    def test_b(self) -> None:',
      '        pass',
      '',
      '    data = {',
      '        "k": 1,',
      '    }'
    ]

    expect(testAtLine(lines, 5)).toBeUndefined()
  })

  it('takes the test below a decorator', () => {
    const lines = [
      'def test_a() -> None:',
      '    pass',
      '',
      '@pytest.mark.parametrize(',
      '    "x", [1, 2]',
      ')',
      'def test_b(x: int) -> None:',
      '    pass'
    ]

    expect(testAtLine(lines, 3)).toEqual(['test_b'])
  })

  it('takes the test below a decorator whose arguments span the line', () => {
    const lines = [
      'def test_a() -> None:',
      '    pass',
      '',
      '@pytest.mark.parametrize(',
      '    "x", [1, 2]',
      ')',
      'def test_b(x: int) -> None:',
      '    pass'
    ]

    expect(testAtLine(lines, 4)).toEqual(['test_b'])
    expect(testAtLine(lines, 5)).toEqual(['test_b'])
  })

  it('takes the test method below a decorator whose nested arguments span the line', () => {
    const lines = [
      'class TestX:',
      '    @pytest.mark.parametrize(',
      '        "x",',
      '        [',
      '            1,',
      '        ],',
      '    )',
      '    def test_y(self, x: int) -> None:',
      '        pass'
    ]

    expect(testAtLine(lines, 4)).toEqual(['TestX', 'test_y'])
  })

  it('takes the test below a decorator with several bracketed arguments', () => {
    const lines = [
      '@pytest.mark.parametrize(',
      '    "x",',
      '    [',
      '        1,',
      '    ],',
      '    ids=[',
      '        "one",',
      '    ],',
      ')',
      'def test_b(x: int) -> None:',
      '    pass'
    ]

    expect(testAtLine(lines, 0)).toEqual(['test_b'])
  })

  it('finds no test in a string with an @ line indented less than the test', () => {
    const lines = [
      'def test_css() -> None:',
      '    css = """',
      '@media print {',
      '  body { color: black; }',
      '}"""',
      '    assert render(css)',
      '',
      '',
      'def test_other() -> None:',
      '    pass'
    ]

    expect(testAtLine(lines, 2)).toBeUndefined()
    expect(testAtLine(lines, 5)).toBeUndefined()
  })

  it('finds no test in a string with an @ line before more indented lines', () => {
    const lines = [
      'def test_css() -> None:',
      '    css = """',
      '@media print {',
      '    body { color: black; }',
      '    }',
      '    """',
      '    assert render(css)',
      '',
      '',
      '@pytest.mark.slow',
      'def test_other() -> None:',
      '    pass'
    ]

    expect(testAtLine(lines, 2)).toBeUndefined()
    expect(testAtLine(lines, 6)).toBeUndefined()
  })

  it('takes the test below a decorator whose arguments close and open brackets on one line', () => {
    const lines = [
      '@pytest.mark.parametrize(',
      '    "config",',
      '    [',
      '        {',
      '            Location(',
      '                "a",',
      '            ): Config(',
      '                name="b",',
      '            ),',
      '        },',
      '    ],',
      ')',
      'def test_b(config: dict[Location, Config]) -> None:',
      '    pass'
    ]

    expect(testAtLine(lines, 0)).toEqual(['test_b'])
    expect(testAtLine(lines, 7)).toEqual(['test_b'])
  })

  it('takes the test below a decorator with a line separator in its arguments', () => {
    const lines = [
      '@pytest.mark.parametrize("c", ["\u2028"])',
      'def test_b(c: str) -> None:',
      '    pass'
    ]

    expect(testAtLine(lines, 0)).toEqual(['test_b'])
  })

  it('finds no test below a class attribute indented less than its methods', () => {
    const lines = [
      'class TestA:',
      '    KEY = """',
      '-----BEGIN KEY-----',
      '"""',
      '',
      '    def test_b(self) -> None:',
      '        pass'
    ]

    expect(testAtLine(lines, 6)).toBeUndefined()
  })

  it('takes a test whose name has letters beyond ASCII', () => {
    expect(testAtLine(['def test_größe() -> None:', '    pass'], 1)).toEqual(['test_größe'])
  })

  it('skips a comment indented less than the test', () => {
    const lines = ['def test_a() -> None:', '    x = 1', '# y = 2', '    assert x']

    expect(testAtLine(lines, 3)).toEqual(['test_a'])
  })

  it('takes the test below stacked decorators', () => {
    const lines = [
      'def test_a() -> None:',
      '    pass',
      '',
      '@a',
      '@b',
      'def test_b() -> None:',
      '    pass'
    ]

    expect(testAtLine(lines, 3)).toEqual(['test_b'])
  })

  it('finds the test whose signature closes a list', () => {
    const lines = ['def test_a(x: list[int] = [', '    1,', ']) -> None:', '    pass']

    expect(testAtLine(lines, 3)).toEqual(['test_a'])
  })

  it('finds the test whose signature closes a dict', () => {
    const lines = ['def test_a(x: dict[str, int] = {', '    "k": 1,', '}) -> None:', '    pass']

    expect(testAtLine(lines, 3)).toEqual(['test_a'])
  })

  it('takes an @ line in a docstring for no decorator', () => {
    const lines = [
      'class TestA:',
      '    def test_b(self) -> None:',
      '        """Does b.',
      '',
      '        @param x: nothing',
      '        """',
      '',
      '    def test_c(self) -> None:',
      '        def helper() -> None:',
      '            pass'
    ]

    expect(testAtLine(lines, 4)).toEqual(['TestA', 'test_b'])
  })
})

describe('runFileTests', () => {
  function unitTest(): BazelQuery {
    return fakeQuery({
      'label_kind: same_pkg_direct_rdeps("//pkg:test_x.py")': ['py_test rule //pkg:unit']
    })
  }

  function testFile(): string {
    write('pkg/BUILD')
    return write('pkg/test_x.py')
  }

  let runs: Run[]

  beforeEach(() => {
    runs = runningTasks()
  })

  it('runs the test target with the file and the edition of the Test Explorer', async () => {
    write('bazel/rc/checkmk.rc', 'common --flag_alias=cmk_edition=@cmk//edition\n')
    fs.mkdirSync(path.join(wsPath, 'non-free'))

    await runFileTests(testFile(), wsPath, 'test_x.py', [], unitTest)

    expect(runs).toEqual([
      {
        name: 'Test: test_x.py',
        command:
          "bazel test '//pkg:unit' --cmk_edition=pro --test_output=streamed --test_arg='pkg/test_x.py'",
        cwd: wsPath
      }
    ])
  })

  it('reports tests that passed', async () => {
    const showInfo = vi.spyOn(vscode.window, 'showInformationMessage')

    await runFileTests(testFile(), wsPath, 'test_x.py', [], unitTest)

    expect(showInfo).toHaveBeenCalledWith('CMK: Tests passed for test_x.py', {
      detail: '//pkg:unit'
    })
  })

  it('reports tests that failed', async () => {
    runningTasks(1)
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')

    await runFileTests(testFile(), wsPath, 'test_x.py', [], unitTest)

    expect(showError).toHaveBeenCalledWith('CMK: Tests failed for test_x.py', {
      detail: '//pkg:unit — exit code 1'
    })
  })

  it('reports tests that could not start once', async () => {
    vi.spyOn(vscode.tasks, 'executeTask').mockRejectedValue(new Error('no shell'))
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')

    await runFileTests(testFile(), wsPath, 'test_x.py', [], unitTest)

    expect(showError).toHaveBeenCalledOnce()
    expect(showError).toHaveBeenCalledWith('CMK: Tests for test_x.py did not run to the end', {
      detail: '//pkg:unit'
    })
  })

  it('waits for the tests as long as they run', async () => {
    vi.useFakeTimers()
    try {
      runningTasks(0, 2 * 60 * 60 * 1000)
      const showInfo = vi.spyOn(vscode.window, 'showInformationMessage')

      const running = runFileTests(testFile(), wsPath, 'test_x.py', [], unitTest)
      await vi.advanceTimersByTimeAsync(2 * 60 * 60 * 1000)
      await running

      expect(showInfo).toHaveBeenCalledWith('CMK: Tests passed for test_x.py', {
        detail: '//pkg:unit'
      })
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('the test commands', () => {
  const folders = vscode.workspace.workspaceFolders

  function unitTest(): BazelQuery {
    return fakeQuery({
      'label_kind: same_pkg_direct_rdeps("//pkg:test_x.py")': ['py_test rule //pkg:unit']
    })
  }

  function registered(): Record<string, () => Promise<void>> {
    const handlers: Record<string, () => Promise<void>> = {}
    vi.spyOn(vscode.commands, 'registerCommand').mockImplementation(((
      id: string,
      handler: () => Promise<void>
    ) => {
      handlers[id] = handler
      return { dispose: () => {} }
    }) as never)
    registerBazelTestRunner(() => unitTest())
    return handlers
  }

  function editing(
    relPath: string,
    lines: string[],
    cursorLine: number,
    openFolders: string[] = [wsPath]
  ): void {
    const file = write(relPath, lines.join('\n'))
    const editor = {
      document: {
        uri: { fsPath: file },
        lineCount: lines.length,
        lineAt: (i: number) => ({ text: lines[i] })
      },
      selection: { active: { line: cursorLine } }
    }
    Object.defineProperty(vscode.window, 'activeTextEditor', { value: editor, configurable: true })
    Object.defineProperty(vscode.workspace, 'workspaceFolders', {
      value: openFolders.map((folder, index) => ({ uri: { fsPath: folder }, name: 'ws', index })),
      configurable: true
    })
  }

  let runs: Run[]

  beforeEach(() => {
    runs = runningTasks()
    write('MODULE.bazel')
    write('pkg/BUILD')
  })

  afterEach(() => {
    Object.defineProperty(vscode.window, 'activeTextEditor', {
      value: undefined,
      configurable: true
    })
    Object.defineProperty(vscode.workspace, 'workspaceFolders', {
      value: folders,
      configurable: true
    })
  })

  it('runs the tests of the file', async () => {
    editing('pkg/test_x.py', ['def test_y() -> None:'], 0)

    await registered()['cmk.bazelTestFile']()

    expect(runs).toEqual([
      {
        name: 'Test: test_x.py',
        command: expect.stringMatching(/ --test_arg='pkg\/test_x\.py'$/),
        cwd: wsPath
      }
    ])
  })

  it('runs the tests in the open folder that holds the file', async () => {
    const otherCheckout = path.join(wsPath, '..', `${path.basename(wsPath)}-other`)
    fs.mkdirSync(otherCheckout)
    fs.writeFileSync(path.join(otherCheckout, 'MODULE.bazel'), '')
    try {
      editing('pkg/test_x.py', ['def test_y() -> None:'], 0, [otherCheckout, wsPath])

      await registered()['cmk.bazelTestFile']()

      expect(runs).toEqual([expect.objectContaining({ cwd: wsPath })])
    } finally {
      fs.rmSync(otherCheckout, { recursive: true, force: true })
    }
  })

  it('runs the test function at the cursor', async () => {
    editing('pkg/test_x.py', ['class TestX:', '    def test_y(self) -> None:', '        pass'], 2)

    await registered()['cmk.bazelTestFunction']()

    expect(runs).toEqual([
      {
        name: 'Test: TestX::test_y',
        command: expect.stringMatching(/ --test_arg='pkg\/test_x\.py::TestX::test_y'$/),
        cwd: wsPath
      }
    ])
  })

  it('reports a file in no Bazel workspace', async () => {
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')
    fs.rmSync(path.join(wsPath, 'MODULE.bazel'))
    editing('pkg/test_x.py', ['def test_y() -> None:'], 0)

    await registered()['cmk.bazelTestFile']()

    expect(showError).toHaveBeenCalledWith(
      'CMK: test_x.py is in no Bazel workspace of the open folders.'
    )
    expect(runs).toEqual([])
  })

  it('warns if no test function is at the cursor', async () => {
    const showWarning = vi.spyOn(vscode.window, 'showWarningMessage')
    editing('pkg/test_x.py', ['import os', 'def test_y() -> None:'], 0)

    await registered()['cmk.bazelTestFunction']()

    expect(showWarning).toHaveBeenCalledWith('CMK: No test function at the cursor.')
    expect(runs).toEqual([])
  })

  it('warns about a test in a class that pytest collects no tests of', async () => {
    const showWarning = vi.spyOn(vscode.window, 'showWarningMessage')
    editing(
      'pkg/test_x.py',
      ['class ABCTestX:', '    def test_y(self) -> None:', '        pass'],
      2
    )

    await registered()['cmk.bazelTestFunction']()

    expect(showWarning).toHaveBeenCalledWith(
      "CMK: pytest collects no tests from class ABCTestX, as its name doesn't start with Test and its bases name no TestCase."
    )
    expect(runs).toEqual([])
  })

  it('runs a test of a TestCase subclass whatever its name', async () => {
    editing(
      'pkg/test_x.py',
      [
        'class XTests(',
        '    unittest.TestCase,',
        '):',
        '    def test_y(self) -> None:',
        '        pass'
      ],
      4
    )

    await registered()['cmk.bazelTestFunction']()

    expect(runs).toEqual([
      {
        name: 'Test: XTests::test_y',
        command: expect.stringMatching(/ --test_arg='pkg\/test_x\.py::XTests::test_y'$/),
        cwd: wsPath
      }
    ])
  })

  it('warns about a file that is no Python file', async () => {
    const showWarning = vi.spyOn(vscode.window, 'showWarningMessage')
    editing('pkg/notes.txt', ['def test_y() -> None:'], 0)

    await registered()['cmk.bazelTestFile']()

    expect(showWarning).toHaveBeenCalledWith('CMK: Not a Python file.')
    expect(runs).toEqual([])
  })
})
