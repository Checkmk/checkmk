/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { discoverPyDocTestsForTarget } from '../../../src/testing/runners/pydoctest'

const DOCTEST = 'def f():\n    """\n    >>> f()\n    """\n'

let wsPath: string

function writeModule(rel: string): void {
  const file = path.join(wsPath, rel)
  fs.mkdirSync(path.dirname(file), { recursive: true })
  fs.writeFileSync(file, DOCTEST)
}

beforeEach(() => {
  wsPath = fs.mkdtempSync(path.join(os.tmpdir(), 'cmk-pydoctest-'))
})

afterEach(() => {
  fs.rmSync(wsPath, { recursive: true, force: true })
})

describe('discoverPyDocTestsForTarget', () => {
  it('skips the <package>_tests directory of a package', () => {
    writeModule('packages/cmk-ec/cmk/ec/x.py')
    writeModule('packages/cmk-ec/cmk_ec_tests/helpers.py')

    const tests = discoverPyDocTestsForTarget(wsPath, '//packages/cmk-ec:doctest')

    expect(tests.map((t) => t.classname)).toEqual(['packages.cmk-ec.cmk.ec.x'])
  })

  it('finds doctests in a folder ending in _tests deeper in a package', () => {
    writeModule('packages/cmk-ec/cmk/ec/rules_tests/x.py')

    const tests = discoverPyDocTestsForTarget(wsPath, '//packages/cmk-ec:doctest')

    expect(tests.map((t) => t.classname)).toEqual(['packages.cmk-ec.cmk.ec.rules_tests.x'])
  })
})
