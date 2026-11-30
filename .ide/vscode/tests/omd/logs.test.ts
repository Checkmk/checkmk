/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import { describe, expect, it, vi } from 'vitest'

import { waitForTask } from '../../src/core/tasks'
import { resolveLogsForSite } from '../../src/omd/logs'

vi.mock('../../src/core/shell', () => ({ safeExecAsync: vi.fn(async () => '') }))

vi.mock('../../src/omd/sudoBridge', () => ({
  hasKeepalive: vi.fn(() => true),
  ensureKeepaliveAuth: vi.fn(async () => true),
  runInKeepaliveTerminal: vi.fn(async () => undefined)
}))

vi.mock('../../src/core/tasks', () => ({
  runCommand: vi.fn(() => ({})),
  waitForTask: vi.fn()
}))

describe('resolveLogsForSite', () => {
  it('shows the list that the listing task wrote', async () => {
    const site = `fresh${process.pid}`
    const listFile = path.join(os.tmpdir(), 'cmk-omd-logs', `${site}.list`)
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
    const listFile = path.join(os.tmpdir(), 'cmk-omd-logs', `${site}.list`)
    fs.mkdirSync(path.dirname(listFile), { recursive: true })
    fs.writeFileSync(listFile, `/omd/sites/${site}/var/log/cmc.log\n`)
    vi.mocked(waitForTask).mockResolvedValue(1)
    try {
      await expect(resolveLogsForSite(site)).resolves.toEqual({ logs: [], failed: true })
    } finally {
      fs.rmSync(listFile, { force: true })
    }
  })
})
