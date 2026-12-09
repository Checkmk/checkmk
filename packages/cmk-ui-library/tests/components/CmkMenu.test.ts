/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { render, screen, waitFor, within } from '@testing-library/vue'
import CmkMenu, { type CmkMenuItem, type CmkMenuLinkItem } from 'cmk-ui-library/components/CmkMenu'

function anItem(host: string, links: CmkMenuLinkItem['links'] = [{ title: 'Host', url: '#' }]) {
  return {
    color: '#3cc2ff',
    label: [
      { text: host, truncateOrder: 1 },
      { text: 'CPU load', truncateOrder: 2 },
      { text: 'Load average 1', bold: true }
    ],
    links
  } satisfies CmkMenuLinkItem
}

function itemsFor(count: number): CmkMenuItem[] {
  return Array.from({ length: count }, (_, index) => anItem(`host${index}`))
}

function expectItemsNamed(names: string[]): void {
  const items = screen.getAllByRole('menuitem')
  expect(items).toHaveLength(names.length)
  names.forEach((name, index) => expect(items[index]).toHaveAccessibleName(name))
}

async function openMenu(items: CmkMenuItem[], searchable = false): Promise<void> {
  render(CmkMenu, { props: { items, label: 'Contextual links', searchable } })
  await userEvent.click(screen.getByRole('button', { name: 'Contextual links' }))
  await screen.findByRole('menu', { name: 'Contextual links' })
}

test('opening the trigger shows every item, named by its whole label', async () => {
  await openMenu([anItem('web01'), anItem('db01')])

  expectItemsNamed(['web01 – CPU load – Load average 1', 'db01 – CPU load – Load average 1'])
})

test('search is shown from nine items on, even when not searchable', async () => {
  await openMenu(itemsFor(9))

  expect(screen.getByRole('searchbox', { name: 'Search' })).toBeInTheDocument()
})

test('search is hidden below nine items', async () => {
  await openMenu(itemsFor(8))

  expect(screen.queryByRole('searchbox')).not.toBeInTheDocument()
})

test('search is shown below nine items when searchable', async () => {
  await openMenu(itemsFor(2), true)

  expect(screen.getByRole('searchbox', { name: 'Search' })).toBeInTheDocument()
})

test('search keeps only the items whose label contains the query, ignoring case', async () => {
  await openMenu([anItem('web01'), anItem('db01')], true)

  await userEvent.type(screen.getByRole('searchbox', { name: 'Search' }), 'WEB')

  expectItemsNamed(['web01 – CPU load – Load average 1'])
})

test('reopening clears the query and shows every item again', async () => {
  await openMenu([anItem('web01'), anItem('db01')], true)
  await userEvent.type(screen.getByRole('searchbox', { name: 'Search' }), 'web')

  await userEvent.keyboard('{Escape}')
  await userEvent.click(screen.getByRole('button', { name: 'Contextual links' }))

  expect(await screen.findByRole('searchbox', { name: 'Search' })).toHaveValue('')
  expectItemsNamed(['web01 – CPU load – Load average 1', 'db01 – CPU load – Load average 1'])
})

test('search without a match says there are no results', async () => {
  await openMenu([anItem('web01')], true)

  await userEvent.type(screen.getByRole('searchbox', { name: 'Search' }), 'nothing')

  expect(screen.getByText('No results')).toBeInTheDocument()
})

test('an item with one link is that link, without a submenu', async () => {
  await openMenu([anItem('web01', [{ title: 'Host', url: '/host?name=web01' }])])

  const item = screen.getByRole('menuitem', { name: 'web01 – CPU load – Load average 1' })
  expect(item).toHaveAttribute('href', '/host?name=web01')
})

test('an item with several links opens a submenu of those links', async () => {
  await openMenu([
    anItem('web01', [
      { title: 'Host', url: '/host?name=web01' },
      { title: 'Service', url: '/service?name=web01' }
    ])
  ])

  await userEvent.click(screen.getByRole('menuitem', { name: 'web01 – CPU load – Load average 1' }))

  expect(await screen.findByRole('menuitem', { name: 'Host' })).toHaveAttribute(
    'href',
    '/host?name=web01'
  )
  expect(screen.getByRole('menuitem', { name: 'Service' })).toHaveAttribute(
    'href',
    '/service?name=web01'
  )
})

test('with a links heading, an item with one link opens a submenu under that heading', async () => {
  render(CmkMenu, {
    props: {
      items: [anItem('web01', [{ title: 'Host', url: '/host?name=web01' }])],
      label: 'Contextual links',
      linksHeading: 'Connected to'
    }
  })
  await userEvent.click(screen.getByRole('button', { name: 'Contextual links' }))

  await userEvent.click(
    await screen.findByRole('menuitem', { name: 'web01 – CPU load – Load average 1' })
  )

  expect(await screen.findByText('Connected to')).toBeInTheDocument()
  expect(screen.getByRole('menuitem', { name: 'Host' })).toHaveAttribute('href', '/host?name=web01')
})

test('with an empty links heading, an item with one link stays that link', async () => {
  render(CmkMenu, {
    props: {
      items: [anItem('web01', [{ title: 'Host', url: '/host?name=web01' }])],
      label: 'Contextual links',
      linksHeading: ''
    }
  })

  await userEvent.click(screen.getByRole('button', { name: 'Contextual links' }))

  expect(
    await screen.findByRole('menuitem', { name: 'web01 – CPU load – Load average 1' })
  ).toHaveAttribute('href', '/host?name=web01')
})

test('a submenu link shows its description after its title and its details below', async () => {
  await openMenu([
    anItem('web01', [
      {
        title: 'Linux hosts',
        url: '/linux',
        description: 'Same OS',
        details: ['Filters from web01: Host labels']
      },
      { title: 'Service', url: '/service?name=web01' }
    ])
  ])

  await userEvent.click(screen.getByRole('menuitem', { name: 'web01 – CPU load – Load average 1' }))

  expect(await screen.findByRole('menuitem', { name: /^Linux hosts · Same OS/ })).toHaveTextContent(
    'Filters from web01: Host labels'
  )
})

test('an open submenu follows reordered links, even when two share a URL', async () => {
  const links = [
    { title: 'Host', url: '/host' },
    { title: 'Service', url: '#' },
    { title: 'Graph', url: '#' },
    { title: 'Docs', url: '/docs' }
  ] satisfies CmkMenuLinkItem['links']
  const { rerender } = render(CmkMenu, {
    props: { items: [anItem('web01', links)], label: 'Contextual links' }
  })
  await userEvent.click(screen.getByRole('button', { name: 'Contextual links' }))
  await userEvent.click(screen.getByRole('menuitem', { name: 'web01 – CPU load – Load average 1' }))
  await screen.findByRole('menuitem', { name: 'Host' })

  await rerender({ items: [anItem('web01', [...links].reverse() as CmkMenuLinkItem['links'])] })

  expect(
    screen
      .getAllByRole('menuitem', { name: /^(Host|Service|Graph|Docs)$/ })
      .map((link) => link.textContent)
  ).toEqual(['Docs', 'Graph', 'Service', 'Host'])
})

test('a line 2 part renders apart from line 1, without a separator in between', async () => {
  const item: CmkMenuLinkItem = anItem('web01')
  item.label[2] = { text: 'Load average 1', bold: true, line: 2 }
  await openMenu([item])

  expect(screen.getByText('web01').parentElement).toHaveTextContent(/^web01 – CPU load$/)
  expect(screen.getByText('Load average 1').parentElement).toHaveTextContent(/^Load average 1$/)
})

test('a two-line item is named by its lines in display order, however its parts are listed', async () => {
  const item: CmkMenuLinkItem = anItem('web01')
  item.label = [
    { text: 'Load average 1', bold: true, line: 2 },
    { text: 'web01', truncateOrder: 1 },
    { text: 'CPU load', truncateOrder: 2 }
  ]
  await openMenu([item])

  expectItemsNamed(['web01 – CPU load – Load average 1'])
})

function valueItem(title: string, value: string): CmkMenuItem {
  return { label: [{ text: title }], value }
}

test('selecting a value item emits its value instead of navigating', async () => {
  const onSelect = vi.fn()
  render(CmkMenu, {
    props: {
      items: [
        valueItem('Custom graph 1', 'custom_graph_1'),
        valueItem('Custom graph 2', 'custom_graph_2')
      ],
      label: 'Clone custom graph',
      onSelect
    }
  })
  await userEvent.click(screen.getByRole('button', { name: 'Clone custom graph' }))

  const item = await screen.findByRole('menuitem', { name: 'Custom graph 2' })
  expect(item).not.toHaveAttribute('href')
  await userEvent.click(item)

  expect(onSelect).toHaveBeenCalledWith('custom_graph_2')
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
})

test('a trigger with text is named by its text', () => {
  render(CmkMenu, {
    props: { items: [], label: 'Custom graphs', triggerText: 'Clone custom graph' }
  })

  const trigger = screen.getByRole('button', { name: 'Clone custom graph' })
  expect(trigger).toHaveTextContent('Clone custom graph')
  expect(trigger).toHaveAttribute('title', '')
})

test('the trigger keeps its text after a value is selected', async () => {
  render(CmkMenu, {
    props: {
      items: [valueItem('Custom graph 1', 'custom_graph_1')],
      label: 'Custom graphs',
      triggerText: 'Clone custom graph'
    }
  })

  await userEvent.click(screen.getByRole('button', { name: 'Clone custom graph' }))
  await userEvent.click(await screen.findByRole('menuitem', { name: 'Custom graph 1' }))

  expect(screen.getByRole('button', { name: 'Clone custom graph' })).toHaveTextContent(
    'Clone custom graph'
  )
})

test('the default trigger is icon-only without text', () => {
  render(CmkMenu, { props: { items: [], label: 'Contextual links' } })

  expect(screen.getByRole('button', { name: 'Contextual links' })).toHaveTextContent('')
})

test('the search field takes the given placeholder', async () => {
  render(CmkMenu, {
    props: {
      items: [valueItem('Custom graph 1', 'custom_graph_1')],
      label: 'Clone custom graph',
      searchable: true,
      searchPlaceholder: 'Search custom graphs ...'
    }
  })
  await userEvent.click(screen.getByRole('button', { name: 'Clone custom graph' }))

  expect(
    await screen.findByRole('searchbox', { name: 'Search custom graphs ...' })
  ).toHaveAttribute('placeholder', 'Search custom graphs ...')
})

const CATEGORIES = [
  { value: 'dashboards', title: 'Dashboard' },
  { value: 'views', title: 'View' }
]

function categorisedItem(title: string, category: string, detail = 'Built-in'): CmkMenuItem {
  return { label: [{ text: title }], value: title, category, detail }
}

const CATEGORISED_ITEMS = [
  categorisedItem('Main', 'dashboards'),
  categorisedItem('Problems', 'dashboards', 'Custom'),
  categorisedItem('All hosts', 'views')
]

async function openCategorisedMenu(): Promise<void> {
  render(CmkMenu, {
    props: { items: CATEGORISED_ITEMS, label: 'Target page', categories: CATEGORIES }
  })
  await userEvent.click(screen.getByRole('button', { name: 'Target page' }))
  await screen.findByRole('menu', { name: 'Target page' })
}

test('the category toggle names every category with its number of items', async () => {
  await openCategorisedMenu()

  expect(
    screen.getAllByRole('button', { name: /^Toggle / }).map((button) => button.textContent)
  ).toEqual(['All (3)', 'Dashboard (2)', 'View (1)'])
})

test('each category heads its items', async () => {
  await openCategorisedMenu()

  const dashboards = screen.getByRole('group', { name: 'Dashboard' })
  expect(dashboards).toHaveTextContent(/^Dashboard/)
  expect(
    within(dashboards)
      .getAllByRole('menuitem')
      .map((item) => item.getAttribute('aria-label'))
  ).toEqual(['Main – Built-in', 'Problems – Custom'])
})

test('picking a category keeps only its items', async () => {
  await openCategorisedMenu()

  await userEvent.click(screen.getByRole('button', { name: 'Toggle View (1)' }))

  expectItemsNamed(['All hosts – Built-in'])
  expect(screen.queryByRole('group', { name: 'Dashboard' })).not.toBeInTheDocument()
})

test('search narrows the picked category further', async () => {
  render(CmkMenu, {
    props: {
      items: CATEGORISED_ITEMS,
      label: 'Target page',
      categories: CATEGORIES,
      searchable: true
    }
  })
  await userEvent.click(screen.getByRole('button', { name: 'Target page' }))
  await userEvent.click(await screen.findByRole('button', { name: 'Toggle Dashboard (2)' }))

  await userEvent.type(screen.getByRole('searchbox', { name: 'Search' }), 'prob')

  expectItemsNamed(['Problems – Custom'])
})

test('reopening shows the items of every category again', async () => {
  await openCategorisedMenu()
  await userEvent.click(screen.getByRole('button', { name: 'Toggle View (1)' }))

  await userEvent.keyboard('{Escape}')
  await userEvent.click(screen.getByRole('button', { name: 'Target page' }))

  await screen.findByRole('menu', { name: 'Target page' })
  expectItemsNamed(['Main – Built-in', 'Problems – Custom', 'All hosts – Built-in'])
})

test('Tab reaches the category toggle from the search', async () => {
  render(CmkMenu, {
    props: {
      items: CATEGORISED_ITEMS,
      label: 'Target page',
      categories: CATEGORIES,
      searchable: true
    }
  })
  await userEvent.click(screen.getByRole('button', { name: 'Target page' }))
  expect(await screen.findByRole('searchbox', { name: 'Search' })).toHaveFocus()
  const toggle = screen.getByRole('button', { name: 'Toggle All (3)' })

  // Without styles, jsdom also stops at the search's hidden clear button.
  for (let presses = 0; presses < 3 && document.activeElement !== toggle; presses++) {
    await userEvent.tab()
  }

  expect(toggle).toHaveFocus()
})

test('an item shows its detail at the end of its row', async () => {
  await openCategorisedMenu()

  expect(screen.getByRole('menuitem', { name: 'Problems – Custom' })).toHaveTextContent(
    /Problems\s*Custom$/
  )
})

test('a menu without categories has neither the toggle nor headings', async () => {
  await openMenu([anItem('web01'), anItem('db01')])

  expect(screen.queryByRole('button', { name: /^Toggle / })).not.toBeInTheDocument()
  expect(screen.queryByRole('group', { name: /./ })).not.toBeInTheDocument()
})

test('a field trigger is named by the label and the given text, and shows the text', () => {
  render(CmkMenu, {
    props: { items: [], label: 'Target page', triggerVariant: 'field', triggerText: 'Main' }
  })

  expect(screen.getByRole('button', { name: 'Target page: Main' })).toHaveTextContent('Main')
})

test('a field trigger without text shows the label', () => {
  render(CmkMenu, { props: { items: [], label: 'Target page', triggerVariant: 'field' } })

  expect(screen.getByRole('button', { name: 'Target page' })).toHaveTextContent('Target page')
})

async function openWatchingHighlight(
  items: CmkMenuItem[],
  linksHeading?: string
): Promise<{ onHighlight: ReturnType<typeof vi.fn>; unmount: () => void }> {
  const onHighlight = vi.fn()
  const { unmount } = render(CmkMenu, {
    props: { items, label: 'Contextual links', linksHeading, onHighlight }
  })
  await userEvent.click(screen.getByRole('button', { name: 'Contextual links' }))
  await screen.findByRole('menu', { name: 'Contextual links' })
  return { onHighlight, unmount }
}

test('hovering an item emits its index, also while the search has focus', async () => {
  const { onHighlight } = await openWatchingHighlight(itemsFor(9))
  expect(screen.getByRole('searchbox')).toHaveFocus()

  await userEvent.hover(screen.getByRole('menuitem', { name: /^host3 / }))

  await waitFor(() => expect(onHighlight).toHaveBeenLastCalledWith(3))
})

test('the arrow keys emit the index of the item they move to', async () => {
  const { onHighlight } = await openWatchingHighlight(itemsFor(3))

  await userEvent.keyboard('{ArrowDown}{ArrowDown}')

  await waitFor(() => expect(onHighlight).toHaveBeenLastCalledWith(1))
})

test('an item whose submenu is open stays highlighted while its links are hovered', async () => {
  const { onHighlight } = await openWatchingHighlight(itemsFor(3), 'Open')
  await userEvent.click(screen.getByRole('menuitem', { name: /^host2 / }))

  await userEvent.hover(await screen.findByRole('menuitem', { name: 'Host' }))

  expect(screen.getByRole('menuitem', { name: /^host2 / })).not.toHaveFocus()
  await waitFor(() => expect(onHighlight).toHaveBeenLastCalledWith(2))
})

test('closing the menu emits that no item is highlighted', async () => {
  const { onHighlight } = await openWatchingHighlight(itemsFor(3))
  await userEvent.hover(screen.getByRole('menuitem', { name: /^host1 / }))
  await waitFor(() => expect(onHighlight).toHaveBeenLastCalledWith(1))

  await userEvent.keyboard('{Escape}')

  await waitFor(() => expect(onHighlight).toHaveBeenLastCalledWith(null))
})

test('filtering out the highlighted item emits that no item is highlighted', async () => {
  const { onHighlight } = await openWatchingHighlight(itemsFor(9))
  await userEvent.hover(screen.getByRole('menuitem', { name: /^host3 / }))
  await waitFor(() => expect(onHighlight).toHaveBeenLastCalledWith(3))

  await userEvent.type(screen.getByRole('searchbox', { name: 'Search' }), 'host5')

  await waitFor(() => expect(onHighlight).toHaveBeenLastCalledWith(null))
})

test('unmounting an open menu emits that no item is highlighted', async () => {
  const { onHighlight, unmount } = await openWatchingHighlight(itemsFor(3))
  await userEvent.hover(screen.getByRole('menuitem', { name: /^host1 / }))
  await waitFor(() => expect(onHighlight).toHaveBeenLastCalledWith(1))

  unmount()

  expect(onHighlight).toHaveBeenLastCalledWith(null)
})
