/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { editionArgs } from '../../src/core/editions'

let wsPath: string

beforeEach(() => {
  wsPath = fs.mkdtempSync(path.join(os.tmpdir(), 'cmk-editions-test-'))
})

afterEach(() => {
  fs.rmSync(wsPath, { recursive: true, force: true })
})

function write(relPath: string, content: string): void {
  fs.mkdirSync(path.dirname(path.join(wsPath, relPath)), { recursive: true })
  fs.writeFileSync(path.join(wsPath, relPath), content)
}

describe('editionArgs', () => {
  it('passes the edition where an rc file in bazel/rc defines the flag', () => {
    write('bazel/rc/checkmk.rc', 'common --flag_alias=cmk_edition=@cmk//edition\n')

    expect(editionArgs('pro', wsPath)).toEqual(['--cmk_edition=pro'])
  })

  it('passes the edition where .bazelrc defines the flag', () => {
    write('.bazelrc', 'build --flag_alias=cmk_edition=//:cmk_edition\n')

    expect(editionArgs('ultimate', wsPath)).toEqual(['--cmk_edition=ultimate'])
  })

  it('passes no edition where the flag is only in a comment', () => {
    write('bazel/rc/checkmk.rc', '# common --flag_alias=cmk_edition=@cmk//edition\n')

    expect(editionArgs('pro', wsPath)).toEqual([])
  })

  it('passes no edition where nothing defines the flag', () => {
    write('.bazelrc', 'build --flag_alias=cmk_version=//:cmk_version\n')

    expect(editionArgs('pro', wsPath)).toEqual([])
  })
})
