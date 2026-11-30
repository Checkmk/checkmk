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

import { clearActivityEvents, getActivityEvents } from '../../src/core/log'
import { ensurePrivateDir, privateDirPath, usablePrivateDir } from '../../src/omd/privateDir'

const UID = process.getuid?.() ?? -1

let base: string

beforeEach(() => {
  base = fs.mkdtempSync(path.join(os.tmpdir(), 'private-dir-test-'))
})

afterEach(() => {
  fs.rmSync(base, { recursive: true, force: true })
  vi.restoreAllMocks()
  vi.unstubAllEnvs()
})

function directory(mode: number): string {
  const dir = path.join(base, 'status')
  fs.mkdirSync(dir)
  fs.chmodSync(dir, mode)
  return dir
}

describe('ensurePrivateDir', () => {
  it('creates a directory that only its user can enter', () => {
    const dir = path.join(base, 'status')

    ensurePrivateDir(dir)

    expect(fs.statSync(dir).mode & 0o777).toBe(0o700)
  })

  it('accepts a directory of its own that only it can enter', () => {
    const dir = directory(0o700)

    expect(() => ensurePrivateDir(dir)).not.toThrow()
  })

  it('refuses a directory that its group can read', () => {
    const dir = directory(0o750)

    expect(() => ensurePrivateDir(dir)).toThrow(`${dir} is open to other users`)
  })

  it('refuses a directory that others can enter', () => {
    const dir = directory(0o701)

    expect(() => ensurePrivateDir(dir)).toThrow(`${dir} is open to other users`)
  })

  it('refuses a directory of another user', () => {
    // A directory of root, in a directory of root, for a user other than the test's and root
    expect(() => ensurePrivateDir('/proc', UID + 1)).toThrow('/proc belongs to another user')
  })

  // As root, the test's directories are root's, which the check trusts.
  it.skipIf(UID === 0)('refuses a directory in a parent of another user', () => {
    expect(() => ensurePrivateDir(path.join(base, 'status'), UID + 1)).toThrow(
      `${base} belongs to another user`
    )
  })

  it('refuses a symlink in place of the directory', () => {
    const dir = path.join(base, 'status')
    fs.mkdirSync(path.join(base, 'elsewhere'), { mode: 0o700 })
    fs.symlinkSync(path.join(base, 'elsewhere'), dir)

    expect(() => ensurePrivateDir(dir)).toThrow(`${dir} is a symbolic link`)
  })

  it('refuses a directory in a parent where others could replace it', () => {
    fs.chmodSync(base, 0o777)
    const dir = path.join(base, 'status')

    expect(() => ensurePrivateDir(dir)).toThrow(`${base} lets other users replace ${dir}`)
  })

  it('refuses a directory in a parent where a group could replace it', () => {
    fs.chmodSync(base, 0o770)
    const dir = path.join(base, 'status')

    expect(() => ensurePrivateDir(dir)).toThrow(`${base} lets other users replace ${dir}`)
  })

  it('accepts a directory in a sticky parent, as the temp directory is', () => {
    fs.chmodSync(base, 0o1777)

    expect(() => ensurePrivateDir(path.join(base, 'status'))).not.toThrow()
  })

  it('refuses a directory that it cannot create', () => {
    const dir = path.join(base, 'missing', 'status')

    expect(() => ensurePrivateDir(dir)).toThrow('no such file or directory')
  })

  it('refuses a file in place of the directory', () => {
    const dir = path.join(base, 'status')
    fs.writeFileSync(dir, '', { mode: 0o600 })

    expect(() => ensurePrivateDir(dir)).toThrow(`${dir} is not a directory`)
  })
})

describe('privateDirPath', () => {
  it('puts the directory into XDG_RUNTIME_DIR, which only its user can enter', () => {
    const runtimeDir = directory(0o700)
    vi.stubEnv('XDG_RUNTIME_DIR', runtimeDir)

    expect(privateDirPath('cmk-omd-status')).toBe(path.join(runtimeDir, `cmk-omd-status-${UID}`))
  })

  it.each([
    ['unset', () => ''],
    ['missing', () => path.join(base, 'missing')],
    ['open to others', () => directory(0o755)],
    ['relative', () => path.relative(process.cwd(), directory(0o700))]
  ])('puts the directory into the temp directory with XDG_RUNTIME_DIR %s', (_how, runtimeDir) => {
    vi.stubEnv('XDG_RUNTIME_DIR', runtimeDir())

    expect(privateDirPath('cmk-omd-status')).toBe(
      path.join(path.resolve(os.tmpdir()), `cmk-omd-status-${UID}`)
    )
  })
})

describe('privateDirPath and ensurePrivateDir', () => {
  it('puts no directory into an XDG_RUNTIME_DIR of another user', () => {
    vi.stubEnv('XDG_RUNTIME_DIR', directory(0o700))
    vi.spyOn(process, 'getuid').mockReturnValue(UID + 1)

    expect(privateDirPath('cmk-omd-status')).toBe(
      path.join(path.resolve(os.tmpdir()), `cmk-omd-status-${UID + 1}`)
    )
  })

  it('advises only to remove what is in the way in XDG_RUNTIME_DIR', () => {
    const runtimeDir = directory(0o700)
    vi.stubEnv('XDG_RUNTIME_DIR', `${runtimeDir}/`)
    const dir = privateDirPath('cmk-omd-status')
    fs.writeFileSync(dir, '', { mode: 0o600 })

    expect(() => ensurePrivateDir(dir)).toThrow(/ is not a directory, .* Have it removed\.$/)
  })
})

describe('usablePrivateDir', () => {
  it('says once why a directory is not usable', () => {
    const dir = directory(0o755)
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')

    const usable = [usablePrivateDir(dir), usablePrivateDir(dir)]

    expect(usable).toEqual([false, false])
    expect(showError).toHaveBeenCalledOnce()
    expect(showError).toHaveBeenCalledWith(expect.stringContaining(`${dir} is open to other users`))
  })

  it('logs once why a directory is not usable', () => {
    const dir = directory(0o755)
    clearActivityEvents()

    usablePrivateDir(dir)
    usablePrivateDir(dir)

    const logged = getActivityEvents().filter((event) => event.message.includes(dir))
    expect(logged).toHaveLength(1)
  })

  it('says again why a directory is not usable after it was', () => {
    const dir = directory(0o755)
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')

    usablePrivateDir(dir)
    fs.chmodSync(dir, 0o700)
    usablePrivateDir(dir)
    fs.chmodSync(dir, 0o755)
    usablePrivateDir(dir)

    expect(showError).toHaveBeenCalledTimes(2)
  })
})
