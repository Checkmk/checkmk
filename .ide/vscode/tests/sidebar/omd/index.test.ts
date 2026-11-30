/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { describe, expect, it } from 'vitest'

import type { OmdStatus } from '../../../src/omd/omd'
import { render } from '../../../src/sidebar/omd'
import type { StateCache } from '../../../src/sidebar/types'

const stateWith = (status: OmdStatus) =>
  ({
    omdSites: [{ name: 's', dir: '/d', version: '', port: '', core: '', edition: '', status }],
    activeProxies: []
  }) as unknown as StateCache

describe('OMD section', () => {
  it('offers to authenticate for an unknown status', () => {
    const html = render(stateWith({ overall: -1, services: [] }))

    expect(html).toContain('data-action="omd-auth"')
  })

  it('names why the status is unavailable instead of offering to authenticate', () => {
    const html = render(stateWith({ overall: -1, services: [], unavailable: 'planted' }))

    expect(html).toContain('Service status unavailable: planted')
    expect(html).not.toContain('data-action="omd-auth"')
  })
})
