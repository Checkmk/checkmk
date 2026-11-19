/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { render, screen, waitFor } from '@testing-library/vue'
import { untypedHttp, useMswServer } from 'cmk-ui-library/vitest.msw'
import { HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'
import { defineComponent, h } from 'vue'

import DashboardContentUserMessages from '@/dashboard/components/DashboardContent/DashboardContentUserMessages.vue'
import { useProvideIsPublicDashboard } from '@/dashboard/composables/useIsPublicDashboard'

import { useRequestRecords } from '@tests/dashboard/apiHandlers'
import { makeContentProps } from '@tests/dashboard/contentProps'

import { flushPromises } from '../../utils.ts'

const messageRequests = useRequestRecords<unknown>()
useMswServer(
  untypedHttp.post('*/ajax_get_user_messages.py', async ({ request }) => {
    messageRequests.push(JSON.parse(new URLSearchParams(await request.text()).get('request')!))
    return HttpResponse.json({ result_code: 0, result: [] })
  })
)

const baseProps = makeContentProps(
  { type: 'user_messages' as const },
  {
    widget_id: 'w1',
    general_settings: {
      title: { text: 'User messages', render_mode: 'with_background' },
      render_background: true
    },
    effectiveTitle: 'User messages'
  }
)

function renderInPublicDashboard() {
  const wrapper = defineComponent({
    setup() {
      useProvideIsPublicDashboard()
      return () => h(DashboardContentUserMessages, baseProps as never)
    }
  })
  return render(wrapper)
}

function renderInPrivateDashboard() {
  return render(DashboardContentUserMessages, { props: baseProps as never })
}

describe('DashboardContentUserMessages', () => {
  it('renders the "Not available" placeholder on a shared dashboard', async () => {
    renderInPublicDashboard()
    await flushPromises()
    expect(screen.getByText('Not available on shared dashboards')).toBeInTheDocument()
  })

  it('does not fetch the messages on a shared dashboard', async () => {
    renderInPublicDashboard()
    await flushPromises()
    expect(messageRequests).toEqual([])
  })

  it('fetches messages from ajax_get_user_messages.py on a non-shared dashboard', async () => {
    renderInPrivateDashboard()
    await waitFor(() => expect(messageRequests).toEqual([{}]))
  })

  it('renders the empty-state message when there are no messages', async () => {
    renderInPrivateDashboard()
    await waitFor(() => expect(messageRequests).toHaveLength(1))
    await flushPromises()
    expect(screen.getByText('Currently you have no received messages')).toBeInTheDocument()
  })
})
