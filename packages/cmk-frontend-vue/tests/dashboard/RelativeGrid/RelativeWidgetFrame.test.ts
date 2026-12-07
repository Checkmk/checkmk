/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { render, screen } from '@testing-library/vue'
import { defineComponent, h, ref } from 'vue'

import RelativeWidgetFrame from '@/dashboard/components/RelativeGrid/RelativeWidgetFrame.vue'
import { ANCHOR_POSITION, SIZING_MODE } from '@/dashboard/components/RelativeGrid/types'
import { useProvideMissingRuntimeFiltersAction } from '@/dashboard/composables/useProvideMissingRuntimeFiltersAction'

import { makeContentProps } from '@tests/dashboard/contentProps'

function renderFrame(isEditing: boolean) {
  const grid = defineComponent({
    setup() {
      useProvideMissingRuntimeFiltersAction(ref(true), () => {})
      return () =>
        h(RelativeWidgetFrame, {
          isEditing,
          contentProps: makeContentProps({ type: 'static_text' as const, text: 'example' }),
          isResizable: true,
          dimensions: { width: 200, height: 100 },
          position: { left: 0, top: 0 },
          zIndex: 1,
          anchorPosition: ANCHOR_POSITION.TOP_LEFT,
          dimensionModes: { width: SIZING_MODE.MANUAL, height: SIZING_MODE.MANUAL },
          handleDrag: () => {},
          handleResize: () => {}
        })
    }
  })
  return render(grid)
}

describe('RelativeWidgetFrame', () => {
  it('keeps the keyboard out of its content while editing', () => {
    renderFrame(true)

    expect(screen.getByText('example').closest('[inert]')).not.toBeNull()
  })

  it('lets the keyboard into its content when not editing', () => {
    renderFrame(false)

    expect(screen.getByText('example').closest('[inert]')).toBeNull()
  })
})
