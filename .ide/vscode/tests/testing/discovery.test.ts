/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import type * as vscode from 'vscode'

import { discoverTargetsFromFilesystem, populateRootPackages } from '../../src/testing/discovery'
import type { DiscoveredTarget } from '../../src/testing/types'

let wsPath: string

function writeBuild(pkg: string, content: string): void {
  const dir = path.join(wsPath, pkg)
  fs.mkdirSync(dir, { recursive: true })
  fs.writeFileSync(path.join(dir, 'BUILD'), content)
}

beforeEach(() => {
  wsPath = fs.mkdtempSync(path.join(os.tmpdir(), 'cmk-discovery-'))
})

afterEach(() => {
  fs.rmSync(wsPath, { recursive: true, force: true })
})

describe('discoverTargetsFromFilesystem', () => {
  it('discovers py_cmk_test targets, the macro the repo actually uses', async () => {
    writeBuild(
      'tests/unit',
      `load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

py_cmk_test(
    name = "repo_community",
    size = "small",
    srcs = ["__init__.py"],
)
`
    )

    const targets = await discoverTargetsFromFilesystem(wsPath)

    expect(targets).toEqual([{ label: '//tests/unit:repo_community', kind: 'py_test' }])
  })

  it('discovers the tests that need non-free code', async () => {
    writeBuild(
      'non-free/nonfree_tests/unit/testlib/cloud',
      `py_cmk_test(
    name = "cloud",
)
`
    )

    const targets = await discoverTargetsFromFilesystem(wsPath)

    expect(targets).toEqual([
      { label: '//non-free/nonfree_tests/unit/testlib/cloud:cloud', kind: 'py_test' }
    ])
  })

  it('discovers plain py_test targets alongside py_cmk_test ones', async () => {
    writeBuild(
      'tests/unit',
      `py_cmk_test(
    name = "smoke",
)

py_test(
    name = "plain",
)
`
    )

    const targets = await discoverTargetsFromFilesystem(wsPath)

    expect(targets.map((t) => t.label).sort()).toEqual(['//tests/unit:plain', '//tests/unit:smoke'])
  })

  it('does not mistake a py_cmk_test.bzl load statement for a target', async () => {
    writeBuild(
      'tests/unit',
      `load("//bazel/rules:py_cmk_test.bzl", "py_cmk_test")

py_library(
    name = "conftest",
)
`
    )

    const targets = await discoverTargetsFromFilesystem(wsPath)

    expect(targets).toEqual([])
  })

  it('discovers vitest_test targets from both the macro and the npm binary rule', async () => {
    writeBuild(
      'packages/app',
      `load("//bazel/rules:vitest_test.bzl", "vitest_test")

vitest_test(
    name = "unit-test",
    workers = 3,
)

vitest_bin.vitest_test(
    name = "legacy",
)
`
    )

    const targets = await discoverTargetsFromFilesystem(wsPath)

    expect(targets.sort((a, b) => a.label.localeCompare(b.label))).toEqual([
      { label: '//packages/app:legacy', kind: 'vitest_test' },
      { label: '//packages/app:unit-test', kind: 'vitest_test' }
    ])
  })
})

describe('populateRootPackages', () => {
  it('shows each directory below non-free/ as a group of its own', () => {
    const groups: string[] = []
    const controller = {
      createTestItem: (id: string) => ({ id }),
      items: { replace: (items: Array<{ id: string }>) => groups.push(...items.map((i) => i.id)) }
    } as unknown as vscode.TestController
    const targets: DiscoveredTarget[] = [
      { label: '//non-free/packages/cmk-dcd:unit', kind: 'py_test' },
      { label: '//non-free/nonfree_tests/unit/testlib/cloud:cloud', kind: 'py_test' },
      { label: '//tests/unit:smoke', kind: 'py_test' }
    ]

    populateRootPackages(controller, targets, wsPath)

    expect(groups).toEqual(['//non-free/nonfree_tests', '//non-free/packages', '//tests'])
  })
})
