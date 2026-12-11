/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { describe, expect, it } from 'vitest'

import { PYTEST_FILE_REGEX } from '../../../src/testing/runners/pytest'

describe('PYTEST_FILE_REGEX', () => {
  it('matches any file in a package test folder', () => {
    expect(PYTEST_FILE_REGEX.test('/ws/packages/cmk-ec/cmk_ec_tests/unit/conftest.py')).toBe(true)
  })

  it('matches any file in a tests folder', () => {
    expect(PYTEST_FILE_REGEX.test('/ws/packages/cmk-ec/tests/unit/conftest.py')).toBe(true)
  })

  it('matches any file of the tests that need non-free code', () => {
    expect(PYTEST_FILE_REGEX.test('/ws/non-free/nonfree_tests/testlib/system/helpers.py')).toBe(
      true
    )
  })

  it('does not match a folder ending in _tests deeper in a package', () => {
    expect(PYTEST_FILE_REGEX.test('/ws/packages/cmk-ec/cmk/ec/rules_tests/x.py')).toBe(false)
  })

  it('does not match a module outside test folders', () => {
    expect(PYTEST_FILE_REGEX.test('/ws/packages/cmk-ec/cmk/ec/latest_tests.py')).toBe(false)
  })
})
