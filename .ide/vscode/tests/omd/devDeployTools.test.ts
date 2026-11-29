/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import * as vscode from 'vscode'

import { deployToSite } from '../../src/omd/devDeployTools'

afterEach(() => {
  vi.restoreAllMocks()
})

describe('deployToSite', () => {
  it('reports a watching deployment that cannot start', async () => {
    vi.spyOn(vscode.window, 'showQuickPick').mockResolvedValue({ mode: 'watch' } as never)
    vi.spyOn(vscode.tasks, 'executeTask').mockRejectedValue(new Error('no shell'))
    const showError = vi.spyOn(vscode.window, 'showErrorMessage')

    await deployToSite('mysite')
    await new Promise((resolve) => setTimeout(resolve, 0))

    expect(showError).toHaveBeenCalledWith('CMK: Deployment to mysite could not start', {
      detail: 'Error: no shell'
    })
  })
})
