/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { fireEvent, render, screen } from '@testing-library/vue'
import { defineComponent, ref } from 'vue'

import type { ContentProps } from '@/dashboard/components/DashboardContent/types'
import ResponsiveGridWidget from '@/dashboard/components/ResponsiveGrid/ResponsiveGridWidget.vue'
import { useProvideMissingRuntimeFiltersAction } from '@/dashboard/composables/useProvideMissingRuntimeFiltersAction'

import { makeContentProps } from './testHelpers'

function renderWidget(props: { spec: ContentProps; isEditing: boolean; rows?: number }) {
  const wrapperComponent = defineComponent({
    components: { ResponsiveGridWidget },
    setup() {
      useProvideMissingRuntimeFiltersAction(ref(true), () => {})
      return { spec: props.spec, isEditing: props.isEditing, rows: props.rows ?? 7 }
    },
    template: '<ResponsiveGridWidget :spec="spec" :is-editing="isEditing" :rows="rows" />'
  })
  return render(wrapperComponent)
}

describe('ResponsiveGridWidget', () => {
  it('shows three edit control buttons when isEditing is true', () => {
    renderWidget({ spec: makeContentProps(), isEditing: true })

    const buttons = screen.getAllByRole('button')
    expect(buttons).toHaveLength(3)
  })

  it('hides edit controls when isEditing is false', () => {
    renderWidget({ spec: makeContentProps(), isEditing: false })

    expect(screen.queryAllByRole('button')).toHaveLength(0)
  })

  it('names the widget by its title', () => {
    renderWidget({
      spec: { ...makeContentProps(), effectiveTitle: 'Host overview' },
      isEditing: false
    })

    expect(screen.getByRole('group', { name: 'Host overview' })).toBeInTheDocument()
  })

  it('keeps the keyboard out of its content while editing', () => {
    renderWidget({ spec: makeContentProps(), isEditing: true })

    expect(screen.getByText('example').closest('[inert]')).not.toBeNull()
  })

  it('lets the keyboard into its content when not editing', () => {
    renderWidget({ spec: makeContentProps(), isEditing: false })

    expect(screen.getByText('example').closest('[inert]')).toBeNull()
  })

  it('allows clicking all edit buttons without errors', async () => {
    renderWidget({ spec: makeContentProps(), isEditing: true })

    const buttons = screen.getAllByRole('button')
    for (const button of buttons) {
      await fireEvent.click(button)
    }

    // all 3 buttons are still present after clicking
    expect(screen.getAllByRole('button')).toHaveLength(3)
  })

  it('should apply compact class to edit buttons when rows is 1', () => {
    const { container } = renderWidget({ spec: makeContentProps(), isEditing: true, rows: 1 })

    const buttonsDiv = container.querySelector('.db-responsive-grid-widget__edit-controls-buttons')
    expect(buttonsDiv).not.toBeNull()
    expect(buttonsDiv!.classList).toContain(
      'db-responsive-grid-widget__edit-controls-buttons--compact'
    )
  })

  it('should not apply compact class to edit buttons when rows is greater than 1', () => {
    const { container } = renderWidget({ spec: makeContentProps(), isEditing: true, rows: 2 })

    const buttonsDiv = container.querySelector('.db-responsive-grid-widget__edit-controls-buttons')
    expect(buttonsDiv).not.toBeNull()
    expect(buttonsDiv!.classList).not.toContain(
      'db-responsive-grid-widget__edit-controls-buttons--compact'
    )
  })
})
