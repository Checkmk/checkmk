/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { render, screen, waitFor } from '@testing-library/vue'
import { describe, expect, it } from 'vitest'
import { defineComponent, h, ref } from 'vue'

import ContextualLinkTrigger from '@/dashboard/components/ContextualLinkTrigger.vue'
import { useProvideDashboardEditing } from '@/dashboard/composables/useDashboardEditing'
import { useProvideDrillDownSource } from '@/dashboard/composables/useDrillDownSource'
import type { LinkProperties, ResolvedLink } from '@/dashboard/types/widget'

import { userOnFakeClock } from '../../monitoring/shared/deferredClick'
import { emulateFocusVisible } from './figures/emulateFocusVisible'
import { pastMenuDelay } from './menuDelay'

const SEARCHHOST: ResolvedLink = {
  title: 'All hosts',
  location: { type: 'views', name: 'searchhost' },
  include_context: false,
  include_time_range: false,
  show_filter_form: true,
  show_filters_and_time_range: true
}

const SEARCHSVC: ResolvedLink = {
  ...SEARCHHOST,
  title: 'All services',
  location: { type: 'views', name: 'searchsvc' }
}

const DEFERRED_SITES: LinkProperties = { links: [{ sites: { status: 'deferred' } }] }

const DOWN_HOSTS: LinkProperties = {
  links: [{ hoststate: { status: 'encoded', variables: { hst1: 'on' } } }, {}]
}

function deferredHref(linkIndex: number): string {
  return `dashboard_stats_link.py?link_index=${linkIndex}`
}

function renderDeferredTrigger(links: ResolvedLink[], linkProperties: LinkProperties) {
  return render(ContextualLinkTrigger, {
    props: { links, linkProperties, filters: {}, deferredHref },
    slots: { default: '<span>Down</span>' }
  })
}

function renderTriggerWhileEditing(links: ResolvedLink[]) {
  const dashboard = defineComponent({
    setup() {
      useProvideDashboardEditing(ref(true))
      return () =>
        h(
          ContextualLinkTrigger,
          { links, linkProperties: DOWN_HOSTS, filters: {} },
          {
            default: ({ several }: { several: boolean }) =>
              h('span', several ? 'Down, several' : 'Down')
          }
        )
    }
  })
  return render(dashboard)
}

function renderTrigger(links: ResolvedLink[], linkProperties: LinkProperties = DOWN_HOSTS) {
  return render(ContextualLinkTrigger, {
    props: { links, linkProperties, filters: {} },
    slots: { default: '<span>Down</span>' }
  })
}

function renderTriggerOnDashboard(title: string) {
  const dashboard = defineComponent({
    setup() {
      useProvideDrillDownSource(ref(title))
      return () =>
        h(
          ContextualLinkTrigger,
          { links: [SEARCHHOST], linkProperties: DOWN_HOSTS, filters: {} },
          { default: () => h('span', 'Down') }
        )
    }
  })
  return render(dashboard)
}

describe('ContextualLinkTrigger', () => {
  it('names the dashboard its link leaves', () => {
    renderTriggerOnDashboard('Overview')

    expect(screen.getByRole('link', { name: 'Down' })).toHaveAttribute(
      'href',
      'view.py?view_name=searchhost&hst1=on&filled_in=filter&_show_filter_form=1&_drilled_from=Overview&_dashboard_link=1'
    )
  })

  it('wraps its slot in an anchor for one link', () => {
    renderTrigger([SEARCHHOST])

    expect(screen.getByRole('link', { name: 'Down' })).toBeInTheDocument()
  })

  it('sets the built URL as its href before any click', () => {
    renderTrigger([SEARCHHOST])

    expect(screen.getByRole('link', { name: 'Down' })).toHaveAttribute(
      'href',
      'view.py?view_name=searchhost&hst1=on&filled_in=filter&_show_filter_form=1&_dashboard_link=1'
    )
  })

  it('renders no anchor for an empty link list', () => {
    renderTrigger([])

    expect(screen.queryByRole('link')).toBeNull()
    expect(screen.getByText('Down')).toBeInTheDocument()
  })

  it('renders no anchor for a link without properties', () => {
    renderTrigger([SEARCHHOST], { links: [] })

    expect(screen.queryByRole('link')).toBeNull()
  })

  it('makes several links a button that opens a menu', () => {
    renderTrigger([SEARCHHOST, SEARCHSVC])

    expect(screen.getByRole('button', { name: 'Down' })).toHaveAttribute('aria-haspopup', 'dialog')
  })

  it('reports its open menu on the button', async () => {
    renderTrigger([SEARCHHOST, SEARCHSVC])
    const button = screen.getByRole('button', { name: 'Down' })

    await userEvent.click(button)
    await screen.findByRole('dialog')

    expect(button).toHaveAttribute('aria-expanded', 'true')
  })

  it('opens its menu as HTML from inside an SVG figure', async () => {
    const figure = defineComponent({
      setup: () => () =>
        h('svg', [
          h(
            ContextualLinkTrigger,
            { links: [SEARCHHOST, SEARCHSVC], linkProperties: DOWN_HOSTS, filters: {} },
            { default: () => h('text', 'Down') }
          )
        ])
    })
    render(figure)

    await userEvent.click(screen.getByText('Down'))

    expect(await screen.findByRole('dialog')).toBeInstanceOf(HTMLElement)
  })

  it('tells its slot whether it offers several links', () => {
    render(ContextualLinkTrigger, {
      props: { links: [SEARCHHOST, SEARCHSVC], linkProperties: DOWN_HOSTS, filters: {} },
      slots: { default: ({ several }: { several: boolean }) => (several ? 'several' : 'one') }
    })

    expect(screen.getByRole('button', { name: 'several' })).toBeInTheDocument()
  })

  it('offers each of several links by its title', async () => {
    renderTrigger([SEARCHHOST, SEARCHSVC])

    await userEvent.click(screen.getByText('Down'))
    await screen.findByRole('dialog')

    expect(screen.getByRole('link', { name: /^All hosts/ })).toHaveAttribute(
      'href',
      'view.py?view_name=searchhost&hst1=on&filled_in=filter&_show_filter_form=1&_dashboard_link=1'
    )
    expect(screen.getByRole('link', { name: /^All services/ })).toHaveAttribute(
      'href',
      'view.py?view_name=searchsvc&filled_in=filter&_show_filter_form=1&_dashboard_link=1'
    )
  })

  it('heads the menu of several links with what the element is connected to', async () => {
    renderTrigger([SEARCHHOST, SEARCHSVC])

    await userEvent.click(screen.getByText('Down'))

    expect(await screen.findByText('Open')).toBeInTheDocument()
  })

  it('says in the menu which filters each link passes on from the element', async () => {
    renderTrigger([SEARCHHOST, SEARCHSVC])

    await userEvent.click(screen.getByText('Down'))
    await screen.findByRole('dialog')

    expect(screen.getByRole('link', { name: /^All hosts/ })).toHaveTextContent(
      'With filters from this item: hoststate'
    )
  })

  it('says on hover where its one link leads', async () => {
    const user = userOnFakeClock()
    renderTrigger([{ ...SEARCHHOST, description: 'Down hosts' }])

    await user.hover(screen.getByRole('link', { name: 'Down' }))
    await pastMenuDelay()

    expect(screen.getByRole('link', { name: /^All hosts · Down hosts/ })).toHaveAttribute(
      'href',
      'view.py?view_name=searchhost&hst1=on&filled_in=filter&_show_filter_form=1&_dashboard_link=1'
    )
  })

  it('names only the target of a link whose widget hides what it passes on', async () => {
    const downHosts = DOWN_HOSTS.links[0]!
    renderTrigger([SEARCHHOST, { ...SEARCHSVC, show_filters_and_time_range: false }], {
      links: [downHosts, downHosts]
    })

    await userEvent.click(screen.getByRole('button', { name: 'Down' }))
    await screen.findByRole('dialog')

    expect(screen.getByRole('link', { name: /^All hosts/ })).toHaveTextContent('With filters from')
    expect(screen.getByRole('link', { name: /^All services/ })).toHaveTextContent(/^All services$/)
  })

  it('says on hover where its several links lead', async () => {
    const user = userOnFakeClock()
    renderTrigger([SEARCHHOST, SEARCHSVC])

    await user.hover(screen.getByRole('button', { name: 'Down' }))
    await pastMenuDelay()

    expect(screen.getByRole('link', { name: /^All services/ })).toBeInTheDocument()
  })

  it('closes a menu opened by hover once the pointer leaves', async () => {
    const user = userOnFakeClock()
    renderTrigger([SEARCHHOST])
    const link = screen.getByRole('link', { name: 'Down' })
    await user.hover(link)
    await pastMenuDelay()
    screen.getByRole('dialog')

    await user.unhover(link)
    await pastMenuDelay()

    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('keeps a clicked menu of several links open after the pointer leaves', async () => {
    const user = userOnFakeClock()
    renderTrigger([SEARCHHOST, SEARCHSVC])
    const button = screen.getByRole('button', { name: 'Down' })
    await user.click(button)

    await user.unhover(button)
    await pastMenuDelay()

    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it('moves keyboard focus to the first link when Enter opens a menu of several', async () => {
    renderTrigger([SEARCHHOST, SEARCHSVC])
    screen.getByRole('button', { name: 'Down' }).focus()

    await userEvent.keyboard('{Enter}')

    expect(await screen.findByRole('link', { name: /^All hosts/ })).toHaveFocus()
  })

  it('hands keyboard focus back to the element when Escape closes its menu', async () => {
    renderTrigger([SEARCHHOST, SEARCHSVC])
    const button = screen.getByRole('button', { name: 'Down' })
    button.focus()
    await userEvent.keyboard('{Enter}')
    await screen.findByRole('dialog')

    await userEvent.keyboard('{Escape}')

    await waitFor(() => expect(button).toHaveFocus())
  })

  it('closes the pinned menu of one element when hovering another one opens its menu', async () => {
    const two = defineComponent({
      setup: () => () =>
        h('div', [
          h(
            ContextualLinkTrigger,
            { links: [SEARCHHOST, SEARCHSVC], linkProperties: DOWN_HOSTS, filters: {} },
            { default: () => h('span', 'First') }
          ),
          h(
            ContextualLinkTrigger,
            { links: [SEARCHSVC, SEARCHHOST], linkProperties: DOWN_HOSTS, filters: {} },
            { default: () => h('span', 'Second') }
          )
        ])
    })
    const user = userOnFakeClock()
    render(two)
    await user.click(screen.getByRole('button', { name: 'First' }))

    await user.hover(screen.getByRole('button', { name: 'Second' }))
    await pastMenuDelay()

    expect(screen.getByRole('button', { name: 'First' })).toHaveAttribute('aria-expanded', 'false')
    expect(screen.getByRole('button', { name: 'Second' })).toHaveAttribute('aria-expanded', 'true')
  })

  it('leads a link with deferred filters to the page that values them', () => {
    renderDeferredTrigger([SEARCHHOST], DEFERRED_SITES)

    expect(screen.getByRole('link', { name: 'Down' })).toHaveAttribute(
      'href',
      'dashboard_stats_link.py?link_index=0'
    )
  })

  it('offers a link with deferred filters in a menu of several by its page', async () => {
    renderDeferredTrigger([SEARCHHOST, SEARCHSVC], {
      links: [{}, { sites: { status: 'deferred' } }]
    })

    await userEvent.click(screen.getByText('Down'))
    await screen.findByRole('dialog')

    expect(screen.getByRole('link', { name: /^All hosts/ })).toHaveAttribute(
      'href',
      'view.py?view_name=searchhost&filled_in=filter&_show_filter_form=1&_dashboard_link=1'
    )
    expect(screen.getByRole('link', { name: /^All services/ })).toHaveAttribute(
      'href',
      'dashboard_stats_link.py?link_index=1'
    )
  })

  it('marks its slot as a link without leading anywhere while the dashboard is edited', () => {
    renderTriggerWhileEditing([SEARCHHOST])

    expect(screen.queryByRole('link')).toBeNull()
    expect(screen.getByText('Down').closest('.db-contextual-link-anchor--editing')).not.toBeNull()
  })

  it('tells its slot of several links but opens no menu while the dashboard is edited', async () => {
    renderTriggerWhileEditing([SEARCHHOST, SEARCHSVC])

    await userEvent.click(screen.getByText('Down, several'))

    expect(screen.queryByRole('button')).toBeNull()
    expect(screen.queryByRole('dialog')).toBeNull()
  })
  describe('with keyboard focus', () => {
    emulateFocusVisible()

    it('says on keyboard focus where its one link leads', async () => {
      const user = userOnFakeClock()
      renderTrigger([SEARCHHOST])

      await user.tab()
      await pastMenuDelay()

      expect(screen.getByRole('dialog', { name: 'Open' })).toHaveTextContent('All hosts')
    })

    it('closes a menu opened by keyboard focus once focus moves on', async () => {
      const user = userOnFakeClock()
      renderTrigger([SEARCHHOST])
      await user.tab()
      await pastMenuDelay()
      screen.getByRole('dialog')

      screen.getByRole('link', { name: 'Down' }).blur()
      await pastMenuDelay()

      expect(screen.queryByRole('dialog')).toBeNull()
    })

    it('moves keyboard focus to the first link when Enter pins a menu that focus opened', async () => {
      const user = userOnFakeClock()
      renderTrigger([SEARCHHOST, SEARCHSVC])
      await user.tab()
      await pastMenuDelay()

      await user.keyboard('{Enter}')

      expect(screen.getByRole('link', { name: /^All hosts/ })).toHaveFocus()
    })

    it('opens no menu again when Escape hands keyboard focus back to the element', async () => {
      const user = userOnFakeClock()
      renderTrigger([SEARCHHOST, SEARCHSVC])
      await user.tab()
      await user.keyboard('{Enter}')
      screen.getByRole('dialog')

      await user.keyboard('{Escape}')
      await pastMenuDelay()

      expect(screen.getByRole('button', { name: 'Down' })).toHaveFocus()
      expect(screen.queryByRole('dialog')).toBeNull()
    })
  })
})
