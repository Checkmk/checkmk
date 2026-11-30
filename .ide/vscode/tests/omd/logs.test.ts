/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { execFileSync } from 'child_process'
import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import { afterAll, describe, expect, it, vi } from 'vitest'

import { runCommand, waitForTask } from '../../src/core/tasks'
import { resolveLogsForSite } from '../../src/omd/logs'
import { ensurePrivateDir, privateDirPath } from '../../src/omd/privateDir'
import { ensureKeepaliveAuth, hasKeepalive } from '../../src/omd/sudoBridge'

vi.mock('../../src/core/shell', () => ({ safeExecAsync: vi.fn(async () => '') }))

vi.mock('../../src/omd/sudoBridge', () => ({
  hasKeepalive: vi.fn(() => true),
  ensureKeepaliveAuth: vi.fn(async () => true),
  runInKeepaliveTerminal: vi.fn(async () => undefined)
}))

// A directory of the test's own instead of the user's real one
vi.mock('../../src/omd/privateDir', async (importOriginal) => {
  const os = await import('os')
  const path = await import('path')
  return {
    ...(await importOriginal<typeof import('../../src/omd/privateDir')>()),
    privateDirPath: (name: string) => path.join(os.tmpdir(), `${name}-test-${process.pid}`),
    ensurePrivateDir: vi.fn()
  }
})

vi.mock('../../src/core/tasks', () => ({
  runCommand: vi.fn(() => ({})),
  waitForTask: vi.fn()
}))

afterAll(() => {
  fs.rmSync(privateDirPath('cmk-omd-logs'), { recursive: true, force: true })
})

describe('resolveLogsForSite', () => {
  it('shows the list that the listing task wrote', async () => {
    const site = `fresh${process.pid}`
    const listFile = path.join(privateDirPath('cmk-omd-logs'), `${site}.list`)
    fs.mkdirSync(path.dirname(listFile), { recursive: true })
    fs.writeFileSync(listFile, `/omd/sites/${site}/var/log/cmc.log\n`)
    vi.mocked(waitForTask).mockResolvedValue(0)
    try {
      await expect(resolveLogsForSite(site)).resolves.toEqual({
        logs: [{ source: 'cmc.log', service: 'cmc', file: `/omd/sites/${site}/var/log/cmc.log` }],
        failed: false
      })
    } finally {
      fs.rmSync(listFile, { force: true })
    }
  })

  it('shows no list of an earlier run when the listing task fails', async () => {
    const site = `stale${process.pid}`
    const listFile = path.join(privateDirPath('cmk-omd-logs'), `${site}.list`)
    fs.mkdirSync(path.dirname(listFile), { recursive: true })
    fs.writeFileSync(listFile, `/omd/sites/${site}/var/log/cmc.log\n`)
    vi.mocked(waitForTask).mockResolvedValue(1)
    try {
      await expect(resolveLogsForSite(site)).resolves.toEqual({ logs: [], failed: true })
    } finally {
      fs.rmSync(listFile, { force: true })
    }
  })

  it('lets root write no list into a directory that is not private', async () => {
    vi.mocked(ensurePrivateDir).mockImplementationOnce(() => {
      throw new Error('planted')
    })
    vi.mocked(runCommand).mockClear()

    await expect(resolveLogsForSite(`planted${process.pid}`)).resolves.toEqual({
      logs: [],
      failed: true,
      reason: 'planted'
    })
    expect(runCommand).not.toHaveBeenCalled()
  })

  it('lets only find run as root, and the user write the list', async () => {
    vi.mocked(waitForTask).mockResolvedValue(1)
    vi.mocked(runCommand).mockClear()
    const site = `rooted${process.pid}`
    const bin = fs.mkdtempSync(path.join(os.tmpdir(), 'fake-sudo-'))
    fs.writeFileSync(
      path.join(bin, 'sudo'),
      '#!/bin/sh\nprintf "%s\\n" "$@" > "$SUDO_ARGS"\nexec "$@"\n',
      { mode: 0o755 }
    )
    const sudoArgs = path.join(bin, 'args')
    const listFile = path.join(privateDirPath('cmk-omd-logs'), `${site}.list`)
    fs.mkdirSync(path.dirname(listFile), { recursive: true })
    try {
      await resolveLogsForSite(site)
      execFileSync('sh', ['-c', vi.mocked(runCommand).mock.calls[0][1]], {
        env: { ...process.env, PATH: `${bin}:${process.env.PATH}`, SUDO_ARGS: sudoArgs }
      })

      expect(fs.readFileSync(sudoArgs, 'utf8')).not.toContain(listFile)
      expect(fs.existsSync(listFile)).toBe(true)
    } finally {
      fs.rmSync(bin, { recursive: true })
    }
  })

  it('names a failed authentication as the reason', async () => {
    vi.mocked(hasKeepalive).mockReturnValueOnce(false)
    vi.mocked(ensureKeepaliveAuth).mockResolvedValueOnce(false)

    await expect(resolveLogsForSite(`unauthenticated${process.pid}`)).resolves.toEqual({
      logs: [],
      failed: true,
      reason: 'OMD authentication did not complete.'
    })
  })
})
