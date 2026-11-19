/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { render } from '@testing-library/vue'
import { describe, expect, it } from 'vitest'
import { defineComponent, h, nextTick } from 'vue'

import {
  type UseWidgetVisualizationProps,
  useWidgetVisualizationProps
} from '@/dashboard/components/Wizard/components/WidgetVisualization/useWidgetVisualization'
import { useProvideDashboardConstants } from '@/dashboard/composables/useProvideDashboardConstants'

function renderVisualizationProps(): UseWidgetVisualizationProps {
  let visualization!: UseWidgetVisualizationProps
  const consumer = defineComponent({
    setup() {
      visualization = useWidgetVisualizationProps('Title')
      return () => null
    }
  })
  render(
    defineComponent({
      setup() {
        useProvideDashboardConstants({ responsive_grid_breakpoints: {}, widgets: {} })
        return () => h(consumer)
      }
    })
  )
  return visualization
}

describe('useWidgetVisualizationProps validate', () => {
  it('passes and clears errors when titleUrlEnabled is false', () => {
    const props = renderVisualizationProps()
    props.titleUrlEnabled.value = false
    props.titleUrl.value = 'not-a-url <script>'
    expect(props.validate()).toBe(true)
    expect(props.titleUrlValidationErrors.value).toEqual([])
  })

  it('passes for a valid http(s) URL when enabled', () => {
    const props = renderVisualizationProps()
    props.titleUrlEnabled.value = true
    props.titleUrl.value = 'https://example.com/path'
    expect(props.validate()).toBe(true)
    expect(props.titleUrlValidationErrors.value).toEqual([])
  })

  it('passes for an internal URL when enabled', () => {
    const props = renderVisualizationProps()
    props.titleUrlEnabled.value = true
    props.titleUrl.value = 'view.py?label=cmk/os:linux'
    expect(props.validate()).toBe(true)
    expect(props.titleUrlValidationErrors.value).toEqual([])
  })

  it('fails and pushes the error when the URL is invalid', () => {
    const props = renderVisualizationProps()
    props.titleUrlEnabled.value = true
    props.titleUrl.value = 'javascript:alert(1)'
    expect(props.validate()).toBe(false)
    expect(props.titleUrlValidationErrors.value).toEqual(['Value must be a valid URL'])
  })

  it('clears previous errors on re-validation', () => {
    const props = renderVisualizationProps()
    props.titleUrlEnabled.value = true
    props.titleUrl.value = 'javascript:alert(1)'
    props.validate()
    expect(props.titleUrlValidationErrors.value).toHaveLength(1)

    props.titleUrl.value = 'https://example.com'
    expect(props.validate()).toBe(true)
    expect(props.titleUrlValidationErrors.value).toEqual([])
  })
})

describe('useWidgetVisualizationProps live validation', () => {
  it('shows the error as soon as an invalid URL is typed', async () => {
    const props = renderVisualizationProps()
    props.titleUrlEnabled.value = true
    await nextTick()
    props.titleUrl.value = 'javascript:alert(1)'
    await nextTick()
    expect(props.titleUrlValidationErrors.value).toEqual(['Value must be a valid URL'])
  })

  it('clears the error once the URL becomes valid', async () => {
    const props = renderVisualizationProps()
    props.titleUrlEnabled.value = true
    await nextTick()
    props.titleUrl.value = 'javascript:alert(1)'
    await nextTick()
    expect(props.titleUrlValidationErrors.value).toHaveLength(1)

    props.titleUrl.value = 'https://example.com'
    await nextTick()
    expect(props.titleUrlValidationErrors.value).toEqual([])
  })

  it('does not show an error while the URL is empty', async () => {
    const props = renderVisualizationProps()
    props.titleUrlEnabled.value = true
    await nextTick()
    props.titleUrl.value = 'javascript:alert(1)'
    await nextTick()
    expect(props.titleUrlValidationErrors.value).toHaveLength(1)

    props.titleUrl.value = ''
    await nextTick()
    expect(props.titleUrlValidationErrors.value).toEqual([])
  })

  it('clears the error when titleUrlEnabled is toggled off', async () => {
    const props = renderVisualizationProps()
    props.titleUrlEnabled.value = true
    await nextTick()
    props.titleUrl.value = 'javascript:alert(1)'
    await nextTick()
    expect(props.titleUrlValidationErrors.value).toHaveLength(1)

    props.titleUrlEnabled.value = false
    await nextTick()
    expect(props.titleUrlValidationErrors.value).toEqual([])
  })

  it('does not validate while titleUrlEnabled is false', async () => {
    const props = renderVisualizationProps()
    props.titleUrl.value = 'javascript:alert(1)'
    await nextTick()
    expect(props.titleUrlValidationErrors.value).toEqual([])
  })
})
