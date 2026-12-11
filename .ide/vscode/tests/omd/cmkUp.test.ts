/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { describe, expect, it } from 'vitest'

import { CmkUp } from '../../src/omd/cmkUp'

const SHIPPED_HEADER = [
  '#!/usr/bin/env -S uvx cmk-up',
  '#',
  '# hint: to run the development version, run this file with the cmk-up of a',
  '#  check_mk checkout: .venv/bin/cmk-up <this file>',
  '#',
  '# SUP-30030 in two phases: a frozen aggregation keeps the function it was frozen with',
  '#   cmk-up packages/cmk-dev/cmk_up/example-playbooks/07-bi-phases.yaml --keep',
  '',
  'sites:'
].join('\n')

describe('CmkUp playbook header', () => {
  it('recognises the cmk-up shebang', () => {
    expect(CmkUp.isPlaybook(SHIPPED_HEADER)).toBe(true)
  })

  it('rejects other YAML files', () => {
    expect(CmkUp.isPlaybook('version: 2\nupdates: []\n')).toBe(false)
  })

  it('describes a playbook by its first comment sentence after the hint', () => {
    expect(CmkUp.describe(SHIPPED_HEADER)).toBe(
      'SUP-30030 in two phases: a frozen aggregation keeps the function it was frozen with'
    )
  })

  it('has no description without a comment header', () => {
    expect(CmkUp.describe('#!/usr/bin/env cmk-up\nsites: {}\n')).toBe('')
  })
})

describe('CmkUp.parsePhases', () => {
  it('reads name, sites and description of each --list-phases line', () => {
    const raw = 'freeze\tv300\tfreeze the stock aggregation\nchange\tv300,v250\tset it to "worst"\n'
    expect(CmkUp.parsePhases(raw)).toEqual([
      { name: 'freeze', sites: 'v300', description: 'freeze the stock aggregation' },
      { name: 'change', sites: 'v300,v250', description: 'set it to "worst"' }
    ])
  })
})

describe('CmkUp command line', () => {
  it('passes phases and ticked options to uvx cmk-up', () => {
    const args = CmkUp.runArgs('07-bi-phases', {
      phases: ['freeze', 'change'],
      keep: true,
      purge: false,
      dryRun: true,
      verify: false
    })
    expect(CmkUp.commandLine(args)).toBe(
      'uvx cmk-up@latest 07-bi-phases --phase freeze --phase change --keep --dry-run'
    )
  })

  it('enrolls a single site into the picked file', () => {
    expect(CmkUp.commandLine(CmkUp.enrollArgs('/ws/v300.yaml', 'v300'))).toBe(
      'uvx cmk-up@latest --enroll /ws/v300.yaml --only-site v300'
    )
  })

  it('quotes a playbook path with spaces', () => {
    expect(CmkUp.commandLine(['/home/me/My Playbooks/SUP-1.yaml'])).toBe(
      "uvx cmk-up@latest '/home/me/My Playbooks/SUP-1.yaml'"
    )
  })
})

describe('CmkUp installed copy', () => {
  it('runs the installed cmk-up and falls back to uvx without one', () => {
    expect(CmkUp.installedCommand('/home/me/.local/bin/cmk-up')).toBe('/home/me/.local/bin/cmk-up')
    expect(CmkUp.installedCommand('')).toBe('uvx cmk-up@latest')
  })

  it('passes the installed cmk-up to the command line', () => {
    expect(CmkUp.commandLine(['07-bi-phases'], CmkUp.installedCommand('/opt/cmk-up/cmk-up'))).toBe(
      '/opt/cmk-up/cmk-up 07-bi-phases'
    )
  })

  it('lists the shipped examples with the python of the installed cmk-up', () => {
    expect(
      CmkUp.interpreter('#!/home/me/.local/share/pipx/venvs/cmk-up/bin/python\nimport sys')
    ).toBe('/home/me/.local/share/pipx/venvs/cmk-up/bin/python')
    expect(CmkUp.interpreter('#!/bin/sh\nexec python')).toBe('uvx --from cmk-up@latest python')
    expect(CmkUp.interpreter('')).toBe('uvx --from cmk-up@latest python')
  })
})
