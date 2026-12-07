/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import usei18n from 'cmk-ui-library/lib/i18n'
import { describe, expect, it } from 'vitest'

import { layoutTreemap, visibleTiles } from '@/maps/map/foldertree/treemapLayout'
import { isContainer } from '@/maps/map/foldertree/treemapStyle'
import { tileText } from '@/maps/map/foldertree/treemapText'

import { aFolderNode } from '../../support/fixtures'

describe('tileText', () => {
  it('titles an empty folder drawn with its subfolders in its title bar, without a toggle', () => {
    const { _t, _tn } = usei18n()
    const laid = layoutTreemap({
      root: aFolderNode({
        path: '/main',
        title: 'Main',
        kind: 'folder',
        is_empty: true,
        children: [
          aFolderNode({ path: '/main/berlin', title: 'Berlin', kind: 'folder', is_empty: true }),
          aFolderNode({ path: '/main/muc', title: 'Muc', kind: 'folder', is_empty: true })
        ]
      }),
      width: 800,
      height: 600,
      // As the treemap opens them: the root, but no folder without hosts.
      isOpen: (node) => node.path === '/main',
      childrenOf: (node) => node.children
    })
    const text = tileText({
      _t,
      _tn,
      canExpand: () => false,
      serviceLoading: new Set(),
      serviceError: new Set()
    })

    const [root, ...folders] = visibleTiles(laid!)
    expect(isContainer(root!)).toBe(true)
    expect(folders.map(isContainer)).toEqual([false, false])
    expect(text.label(root!)).toBe('Main · empty')
  })
})
