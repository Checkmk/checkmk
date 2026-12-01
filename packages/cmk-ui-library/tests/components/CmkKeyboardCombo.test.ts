/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { render } from '@testing-library/vue'
import CmkKeyboardCombo from 'cmk-ui-library/components/CmkKeyboardCombo.vue'
import { expect, test } from 'vitest'

test('joins the keys of a combination with "+" and alternatives with "/"', () => {
  const { container } = render(CmkKeyboardCombo, {
    props: { combos: [['Shift', 'F10'], ['ContextMenu']] }
  })

  expect(container.textContent?.replace(/\s+/g, '')).toBe('Shift+F10/Menu')
})
