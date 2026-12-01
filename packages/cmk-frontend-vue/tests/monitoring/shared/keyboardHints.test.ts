/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'
import { getKeyboardHelp } from 'cmk-ui-library/lib/keyboardHelp'
import { expect, test } from 'vitest'
import { effectScope } from 'vue'

import { useTableKeyboardHelp } from '@/monitoring/shared/keyboardHints'

function viewsEntries() {
  return getKeyboardHelp().filter((entry) => entry.scope === 'Views')
}

test('lists the keys the browser handles in the table under "Views" while the view is there', () => {
  const scope = effectScope()
  scope.run(() => useTableKeyboardHelp('Open the details of the host in focus' as TranslatedString))

  expect(viewsEntries()).toEqual(
    expect.arrayContaining([
      expect.objectContaining({ combo: ['Tab'], details: expect.any(String) }),
      expect.objectContaining({
        combo: ['Enter'],
        description: 'Open the details of the host in focus'
      }),
      expect.objectContaining({ combo: [' '] })
    ])
  )

  scope.stop()
  expect(viewsEntries()).toEqual([])
})

test('keeps the keys out of the page shortcuts, so type-to-focus still sees them', () => {
  const scope = effectScope()
  scope.run(() => useTableKeyboardHelp('Open' as TranslatedString))

  expect(viewsEntries().some((entry) => entry.kind === 'shortcut')).toBe(false)
  scope.stop()
})

test('leaves the keys of the filter and of the key composables to them', () => {
  const scope = effectScope()
  scope.run(() => useTableKeyboardHelp('Open' as TranslatedString))

  expect(viewsEntries().map((entry) => entry.combo[0])).toEqual(['Tab', 'Enter', 'Enter', ' '])
  scope.stop()
})
