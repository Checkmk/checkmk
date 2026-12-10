/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { describe, expect, it } from 'vitest'

import { PipxUpdateCheck } from '../../src/core/pipxUpdate'

describe('PipxUpdateCheck', () => {
  it('reads the version of exactly the named package from pipx list --short', () => {
    const listing = 'cmk-dev-site 1.23.0\ncmk-up 0.5.10\ncmk-up-extra 9.9.9\n'
    expect(PipxUpdateCheck.parseVersion(listing, 'cmk-up')).toBe('0.5.10')
  })

  it('reports no version when the package is not installed', () => {
    expect(PipxUpdateCheck.parseVersion('cmk-dev-site 1.23.0\n', 'cmk-up')).toBe('')
  })

  it('reads the newest release from the PyPI JSON and tolerates garbage', () => {
    expect(PipxUpdateCheck.parsePypiVersion('{"info": {"version": "0.4.12"}}')).toBe('0.4.12')
    expect(PipxUpdateCheck.parsePypiVersion('<html>')).toBe('')
  })

  it('upgrades a global install with sudo and a user install without', () => {
    expect(PipxUpdateCheck.upgradeCommand('cmk-up', true)).toBe('sudo pipx upgrade --global cmk-up')
    expect(PipxUpdateCheck.upgradeCommand('cmk-up', false)).toBe('pipx upgrade cmk-up')
  })

  it('installs with the given Python, forced only when taking over another package', () => {
    expect(PipxUpdateCheck.installCommand('cmk-dev-site', undefined, false)).toBe(
      'pipx install cmk-dev-site'
    )
    expect(PipxUpdateCheck.installCommand('cmk-up', 'python3.14', false)).toBe(
      'pipx install --python python3.14 cmk-up'
    )
    expect(PipxUpdateCheck.installCommand('cmk-up', 'python3.14', true)).toBe(
      'pipx install --python python3.14 --force cmk-up'
    )
  })
})
