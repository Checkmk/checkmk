/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { render } from '@testing-library/vue'
import { useMswServer } from 'cmk-ui-library/vitest.msw'
import { describe, expect, it } from 'vitest'
import { defineComponent, h } from 'vue'

import type { HostStatisticsContent } from '@/dashboard/components/Wizard/types'
import {
  type UseHostStatistics,
  useHostStatistics
} from '@/dashboard/components/Wizard/wizards/hosts-site/stage2/HostStatistics/composables/useHostStatistics'
import { useProvideDashboardConstants } from '@/dashboard/composables/useProvideDashboardConstants'
import type { DashboardConstants } from '@/dashboard/types/dashboard'
import type { WidgetSpec } from '@/dashboard/types/widget'

import { widgetAttributesHandler, widgetTitlesHandler } from '@tests/dashboard/apiHandlers'

const CONSTANTS: DashboardConstants = {
  responsive_grid_breakpoints: {},
  widgets: {
    host_stats: {
      filter_context: { restricted_to_single: [] },
      layout: {
        relative: {
          initial_position: { x: 1, y: 1 },
          initial_size: { width: 10, height: 10 },
          is_resizable: true,
          minimum_size: { width: 1, height: 1 }
        },
        responsive: {}
      },
      title_macros: [],
      contextual_link: {
        modes: ['default', 'inherited', 'custom'],
        filters: ['sites', 'wato_folders', 'hostgroups', 'hoststate', 'host_labels'],
        filter_keys: {}
      }
    }
  }
}

const CUSTOM: HostStatisticsContent['contextual_link'] = {
  type: 'custom',
  show_filters_and_time_range: true,
  links: [
    {
      description: 'Problems',
      location: { type: 'views', name: 'searchhost' },
      filters: [{ filter_id: 'sites' }, { filter_id: 'hoststate' }],
      include_context: false,
      include_time_range: true,
      show_filter_form: true
    }
  ]
}

useMswServer(widgetTitlesHandler('Host statistics'), widgetAttributesHandler())

async function openHostStatistics(currentSpec: WidgetSpec): Promise<UseHostStatistics> {
  let handler: Promise<UseHostStatistics> | undefined
  const consumer = defineComponent({
    setup() {
      handler = useHostStatistics({}, currentSpec)
      return () => h('div')
    }
  })
  render(
    defineComponent({
      setup() {
        useProvideDashboardConstants(CONSTANTS)
        return () => h(consumer)
      }
    })
  )
  return handler!
}

describe('useHostStatistics', () => {
  it('keeps the stored custom link of an edited widget', async () => {
    const handler = await openHostStatistics({
      content: { type: 'host_stats', contextual_link: CUSTOM },
      filter_context: { filters: {}, uses_infos: [] },
      general_settings: {
        title: { text: 'Host statistics', render_mode: 'with_background' },
        render_background: true
      }
    })

    const { content } = await handler.getSubmitProps()

    expect(content).toEqual({ type: 'host_stats', contextual_link: CUSTOM })
  })
})
