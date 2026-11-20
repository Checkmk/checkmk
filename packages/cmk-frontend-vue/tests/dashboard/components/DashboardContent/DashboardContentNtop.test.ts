/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { render, screen } from '@testing-library/vue'
import { untypedHttp, useMswServer } from 'cmk-ui-library/vitest.msw'
import { HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'
import { defineComponent, h, provide } from 'vue'

import DashboardContentNtop from '@/dashboard/components/DashboardContent/DashboardContentNtop.vue'
import { useProvideIsPublicDashboard } from '@/dashboard/composables/useIsPublicDashboard'
import { urlParamsKey } from '@/dashboard/types/injectionKeys'

import { useRequestRecords } from '@tests/dashboard/apiHandlers'
import { makeContentProps } from '@tests/dashboard/contentProps'

import { flushPromises } from '../../utils.ts'

const ifidRequests = useRequestRecords<string>()
useMswServer(
  untypedHttp.get('*/ajax_ntop_ifid.py', ({ request }) => {
    ifidRequests.push(request.url)
    return HttpResponse.json({ result_code: 0, result: '0' })
  })
)

const baseProps = makeContentProps(
  { type: 'ntop_top_talkers' as const },
  {
    widget_id: 'w1',
    general_settings: {
      title: { text: 'ntop', render_mode: 'with_background' },
      render_background: true
    },
    effectiveTitle: 'ntop top talkers'
  }
)

function renderInPublicDashboard() {
  const wrapper = defineComponent({
    setup() {
      useProvideIsPublicDashboard()
      provide(urlParamsKey, {})
      return () => h(DashboardContentNtop, baseProps as never)
    }
  })
  return render(wrapper)
}

describe('DashboardContentNtop', () => {
  it('renders the "Not available" placeholder on a shared dashboard', async () => {
    renderInPublicDashboard()
    await flushPromises()
    expect(screen.getByText('Not available on shared dashboards')).toBeInTheDocument()
  })

  it('does not ask ntop for its interface on a shared dashboard', async () => {
    renderInPublicDashboard()
    await flushPromises()
    expect(ifidRequests).toEqual([])
  })
})
