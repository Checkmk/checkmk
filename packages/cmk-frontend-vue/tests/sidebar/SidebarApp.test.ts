/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { render, screen, waitFor } from '@testing-library/vue'
import { untypedHttp, useMswServer } from 'cmk-ui-library/vitest.msw'
import { HttpResponse } from 'msw'
import { afterEach, beforeEach, expect, vi } from 'vitest'
import { defineComponent, h } from 'vue'

import communitySnapins from '@/navSidebarSnapins.community'
import SidebarApp from '@/sidebar/SidebarApp.vue'
import { snapinComponentRegistry } from '@/sidebar/lib/snapin-components'
import { resetSharedStageInformation } from '@/welcome/composables/useSharedStageInformation'

import { createMockCards } from '../welcome/mockCards'

useMswServer(
  untypedHttp.get('*/sidebar_snapin.py', () =>
    HttpResponse.json(['<input id="mk_side_search_field" type="text" />'])
  )
)

afterEach(() => resetSharedStageInformation())

beforeEach(() => {
  // the legacy global is only stubbed for the snapin content hook
  vi.stubGlobal('cmk', { ts_function_dispatcher: { init_callable_ts_functions: () => {} } })
})

async function renderSidebarWithQuicksearch(): Promise<{
  snapin: HTMLElement
  searchField: HTMLElement
}> {
  render(SidebarApp, {
    props: {
      snapins: [{ name: 'quicksearch', title: 'Quick search', open: true }],
      update_interval: 30
    }
  })

  const snapin = await waitFor(() => {
    const element = document.getElementById('snapin_quicksearch')
    expect(element).not.toBeNull()
    return element!
  })
  const searchField = await waitFor(() => {
    const element = document.getElementById('mk_side_search_field')
    expect(element).not.toBeNull()
    return element!
  })
  return { snapin, searchField }
}

test('a snapin stays draggable while the pointer is pressed outside an input', async () => {
  const { snapin } = await renderSidebarWithQuicksearch()

  await userEvent.pointer({ target: snapin, keys: '[MouseLeft>]' })

  expect(snapin).toHaveAttribute('draggable', 'true')
})

test('a snapin is not draggable while the pointer is pressed on an input', async () => {
  const { snapin, searchField } = await renderSidebarWithQuicksearch()

  await userEvent.pointer({ target: searchField, keys: '[MouseLeft>]' })

  expect(snapin).toHaveAttribute('draggable', 'false')
})

test('a snapin becomes draggable again once the pointer is released', async () => {
  const { snapin, searchField } = await renderSidebarWithQuicksearch()

  await userEvent.pointer([{ target: searchField, keys: '[MouseLeft>]' }, { keys: '[/MouseLeft]' }])

  expect(snapin).toHaveAttribute('draggable', 'true')
})

test('a component snapin renders the component registered for its type with its props', async () => {
  snapinComponentRegistry.register({
    greeting: defineComponent({
      props: { name: { type: String, required: true } },
      setup: (props) => () => h('p', `Hello ${props.name}`)
    })
  })

  render(SidebarApp, {
    props: {
      snapins: [
        {
          name: 'greeting',
          title: 'Greeting',
          open: true,
          component: { type: 'greeting', props: { name: 'sidebar' } }
        }
      ],
      update_interval: 30
    }
  })

  expect(await screen.findByText('Hello sidebar')).toBeInTheDocument()
})

test('the welcome snapin renders its component from the sidebar config', async () => {
  snapinComponentRegistry.register(communitySnapins)

  render(SidebarApp, {
    props: {
      snapins: [
        {
          name: 'a_welcome',
          title: 'Welcome',
          open: true,
          component: {
            type: 'welcome',
            props: { cards: createMockCards(), stage_information: { finished: [] } }
          }
        }
      ],
      update_interval: 30
    }
  })

  expect(await screen.findByRole('button', { name: 'Continue exploration' })).toBeInTheDocument()
})

test('a component snapin without a registered component shows an error instead of server HTML', async () => {
  render(SidebarApp, {
    props: {
      snapins: [
        {
          name: 'from_a_newer_version',
          title: 'From a newer version',
          open: true,
          component: { type: 'from_a_newer_version', props: {} }
        }
      ],
      update_interval: 30
    }
  })

  expect(
    await screen.findByText('This snap-in cannot be displayed in this version.')
  ).toBeInTheDocument()
})
