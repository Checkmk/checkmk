/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { SidebarSnapin } from 'cmk-shared-typing/typescript/sidebar'
import { KeyShortcutService } from 'cmk-ui-library/lib/keyShortcuts'
import { afterEach, beforeEach, expect, vi } from 'vitest'

import { SidebarService } from '@/sidebar/lib/sidebar'
import { refreshSidebarSnapin } from '@/sidebar/lib/snapin-refresh'
import type { SidebarSnapinContents } from '@/sidebar/lib/type-defs'

const getSidebarSnapinContentsMock = vi.hoisted(() => vi.fn())
const addSidebarSnapinMock = vi.hoisted(() => vi.fn())

vi.mock('@/sidebar/lib/sidebar-api-client', () => ({
  SidebarApiClient: class {
    public getSidebarSnapinContents = getSidebarSnapinContentsMock
    public addSidebarSnapin = addSidebarSnapinMock
  }
}))

function makeSnapin(name: string): SidebarSnapin {
  return { name, title: name, refresh_regularly: true }
}

function renderSnapin(name: string, withInput = false): void {
  const container = document.createElement('div')
  container.id = `snapin_${name}`
  if (withInput) {
    const input = document.createElement('input')
    input.id = `input_${name}`
    container.appendChild(input)
  }
  document.body.appendChild(container)
}

function focusSnapinInput(name: string): void {
  document.getElementById(`input_${name}`)!.focus()
}

const shortCutServiceStub = {
  on: vi.fn(() => 'shortcut-id'),
  remove: vi.fn()
} as unknown as KeyShortcutService

// The service queries `:focus-within` during construction (init -> updateSnapinContent).
// jsdom's selector engine caches that result per element and does not invalidate it on a
// later focus change, so the DOM must already reflect the intended focus state before the
// service is constructed - which also mirrors reality: the user focuses a field, then a
// periodic reload fires.
function createService(names: string[]): SidebarService {
  const service = new SidebarService(names.map(makeSnapin), 30, shortCutServiceStub)
  getSidebarSnapinContentsMock.mockClear()
  return service
}

beforeEach(() => {
  vi.useFakeTimers()
  getSidebarSnapinContentsMock.mockResolvedValue({})
})

afterEach(() => {
  vi.runOnlyPendingTimers()
  vi.useRealTimers()
  document.body.innerHTML = ''
})

describe('SidebarService.snapinHasFocus', () => {
  test('returns false when the snapin element does not exist', () => {
    const service = createService(['quicksearch'])
    expect(service.snapinHasFocus('quicksearch')).toBe(false)
  })

  test('returns false when the snapin exists but nothing inside is focused', () => {
    renderSnapin('quicksearch', true)
    const service = createService(['quicksearch'])
    expect(service.snapinHasFocus('quicksearch')).toBe(false)
  })

  test('returns true when a descendant of the snapin has focus', () => {
    renderSnapin('quicksearch', true)
    focusSnapinInput('quicksearch')
    const service = createService(['quicksearch'])
    expect(service.snapinHasFocus('quicksearch')).toBe(true)
  })
})

describe('SidebarService restart snapins', () => {
  function restartSnapin(name: string): SidebarSnapin {
    return { name, title: name, refresh_regularly: false, refresh_on_restart: true }
  }

  function serviceWithRestartSnapinFirst(): SidebarService {
    return new SidebarService(
      [restartSnapin('hostgroups'), makeSnapin('hosts')],
      30,
      shortCutServiceStub
    )
  }

  async function refreshAfterServerAnswered(
    service: SidebarService,
    name: string,
    answer: SidebarSnapinContents,
    shownBefore: string | null = 'shown before'
  ): Promise<SidebarSnapinContents[]> {
    if (shownBefore !== null) {
      window.dispatchEvent(
        new CustomEvent('sidebar-new-snapin-content', { detail: { name, content: shownBefore } })
      )
    }
    const updates: SidebarSnapinContents[] = []
    service.onUpdateSnapinContent((contents) => updates.push(contents))
    getSidebarSnapinContentsMock.mockResolvedValue(answer)

    await service.updateSnapinContent([name])

    return updates
  }

  test('updates a regular snapin listed after a restart snapin', async () => {
    const updates = await refreshAfterServerAnswered(serviceWithRestartSnapinFirst(), 'hosts', {
      hosts: 'fresh'
    })

    expect(updates).toContainEqual({ hosts: 'fresh' })
  })

  test('keeps the name of a restart snapin at the top of the list', async () => {
    const service = serviceWithRestartSnapinFirst()

    await refreshAfterServerAnswered(service, 'hosts', { hosts: 'fresh' })

    expect(service.snapinsRef.value[0]?.name).toBe('hostgroups')
  })

  test('shows the fresh content of a restart snapin after a core restart', async () => {
    const updates = await refreshAfterServerAnswered(
      serviceWithRestartSnapinFirst(),
      'hostgroups',
      { hostgroups: 'after the restart' }
    )

    expect(updates).toContainEqual({ hostgroups: 'after the restart' })
  })

  test('keeps the content of a restart snapin when the core did not restart', async () => {
    const updates = await refreshAfterServerAnswered(
      serviceWithRestartSnapinFirst(),
      'hostgroups',
      { hostgroups: '' }
    )

    expect(updates.some((contents) => 'hostgroups' in contents)).toBe(false)
  })

  test('keeps the page-load content of a restart snapin when the core did not restart', async () => {
    const updates = await refreshAfterServerAnswered(
      serviceWithRestartSnapinFirst(),
      'hostgroups',
      { hostgroups: '' },
      null
    )

    expect(updates.some((contents) => 'hostgroups' in contents)).toBe(false)
  })

  test('remembers fresh content of a snapin whose content was not known yet', async () => {
    const service = serviceWithRestartSnapinFirst()

    await refreshAfterServerAnswered(service, 'hosts', { hosts: 'fresh' }, null)

    expect(await service.getSnapinContent('hosts')).toBe('fresh')
  })
})

describe('SidebarService.updateSnapinContent', () => {
  test('skips fetching content for a snapin that currently has focus', async () => {
    renderSnapin('quicksearch', true)
    renderSnapin('hosts')
    focusSnapinInput('quicksearch')
    const service = createService(['quicksearch', 'hosts'])

    await service.updateSnapinContent(['quicksearch', 'hosts'])

    expect(getSidebarSnapinContentsMock).toHaveBeenCalledTimes(1)
    expect(getSidebarSnapinContentsMock).toHaveBeenCalledWith(['hosts'], expect.any(Number), true)
  })

  test('does not fetch or dispatch when every requested snapin has focus', async () => {
    renderSnapin('quicksearch', true)
    focusSnapinInput('quicksearch')
    const service = createService(['quicksearch'])

    const onUpdate = vi.fn()
    service.onUpdateSnapinContent(onUpdate)

    await service.updateSnapinContent(['quicksearch'])

    expect(getSidebarSnapinContentsMock).not.toHaveBeenCalled()
    expect(onUpdate).not.toHaveBeenCalled()
  })

  test('fetches content for all snapins when none has focus', async () => {
    renderSnapin('quicksearch', true)
    renderSnapin('hosts')
    const service = createService(['quicksearch', 'hosts'])

    await service.updateSnapinContent(['quicksearch', 'hosts'])

    expect(getSidebarSnapinContentsMock).toHaveBeenCalledWith(
      ['quicksearch', 'hosts'],
      expect.any(Number),
      true
    )
  })
})

describe('SidebarService cached snapin content', () => {
  test('uses the cache for the page load', () => {
    new SidebarService([makeSnapin('hosts')], 30, shortCutServiceStub)

    expect(getSidebarSnapinContentsMock).toHaveBeenCalledWith(['hosts'], expect.any(Number), true)
  })

  test('uses the cache for the regular refresh', () => {
    createService(['hosts'])

    vi.advanceTimersByTime(30_000)

    expect(getSidebarSnapinContentsMock).toHaveBeenCalledWith(['hosts'], expect.any(Number), true)
  })

  test('skips the cache for an explicitly requested update', () => {
    createService(['hosts'])

    refreshSidebarSnapin('hosts')

    expect(getSidebarSnapinContentsMock).toHaveBeenCalledWith(['hosts'], expect.any(Number), false)
  })
})

describe('SidebarService embedded snapin content', () => {
  function snapinWithContent(name: string, content: string): SidebarSnapin {
    return { ...makeSnapin(name), content }
  }

  test('shows embedded content right after the page load', () => {
    const service = new SidebarService(
      [snapinWithContent('hosts', 'embedded')],
      30,
      shortCutServiceStub
    )
    const updates: SidebarSnapinContents[] = []
    service.onUpdateSnapinContent((contents) => updates.push(contents))

    vi.runOnlyPendingTimers()

    expect(updates).toContainEqual({ hosts: 'embedded' })
  })

  test('asks the server only for snapins without embedded content', () => {
    new SidebarService(
      [snapinWithContent('hosts', 'embedded'), makeSnapin('services')],
      30,
      shortCutServiceStub
    )

    expect(getSidebarSnapinContentsMock).toHaveBeenCalledTimes(1)
    expect(getSidebarSnapinContentsMock).toHaveBeenCalledWith(
      ['services'],
      expect.any(Number),
      true
    )
  })

  test('does not ask the server on page load when every snapin has embedded content', () => {
    new SidebarService([snapinWithContent('hosts', 'embedded')], 30, shortCutServiceStub)

    expect(getSidebarSnapinContentsMock).not.toHaveBeenCalled()
  })
})

describe('SidebarService periodic refresh', () => {
  let hidden = false

  function setTabHidden(value: boolean): void {
    hidden = value
    document.dispatchEvent(new Event('visibilitychange'))
  }

  beforeEach(() => {
    hidden = false
    vi.spyOn(document, 'hidden', 'get').mockImplementation(() => hidden)
  })

  afterEach(() => {
    setTabHidden(false)
    vi.restoreAllMocks()
  })

  test('refreshes the snapins of a visible tab', () => {
    createService(['hosts'])

    vi.advanceTimersByTime(30_000)

    expect(getSidebarSnapinContentsMock).toHaveBeenCalledTimes(1)
  })

  test('skips the refresh while the tab is hidden', () => {
    createService(['hosts'])
    setTabHidden(true)

    vi.advanceTimersByTime(90_000)

    expect(getSidebarSnapinContentsMock).not.toHaveBeenCalled()
  })

  test('catches up once when a hidden tab that missed a refresh becomes visible', () => {
    createService(['hosts'])
    setTabHidden(true)
    vi.advanceTimersByTime(90_000)

    setTabHidden(false)

    expect(getSidebarSnapinContentsMock).toHaveBeenCalledTimes(1)
  })

  test('waits a full interval after the catch-up before the next refresh', () => {
    createService(['hosts'])
    setTabHidden(true)
    vi.advanceTimersByTime(45_000)
    setTabHidden(false)
    getSidebarSnapinContentsMock.mockClear()

    vi.advanceTimersByTime(29_000)

    expect(getSidebarSnapinContentsMock).not.toHaveBeenCalled()
  })

  test('refreshes again one interval after the catch-up', () => {
    createService(['hosts'])
    setTabHidden(true)
    vi.advanceTimersByTime(45_000)
    setTabHidden(false)
    getSidebarSnapinContentsMock.mockClear()

    vi.advanceTimersByTime(30_000)

    expect(getSidebarSnapinContentsMock).toHaveBeenCalledTimes(1)
  })

  test('does not refresh when a tab becomes visible before it missed a refresh', () => {
    createService(['hosts'])
    setTabHidden(true)

    setTabHidden(false)

    expect(getSidebarSnapinContentsMock).not.toHaveBeenCalled()
  })
})

describe('SidebarService toggle shortcut', () => {
  function pressSlash(modifiers: KeyboardEventInit): boolean {
    const toggle = vi.spyOn(SidebarService, 'toggle').mockImplementation(() => {})
    const service = new SidebarService([], 30, new KeyShortcutService(window))
    document.body.dispatchEvent(
      new KeyboardEvent('keydown', { key: '/', bubbles: true, ...modifiers })
    )
    document.body.dispatchEvent(
      new KeyboardEvent('keyup', { key: '/', bubbles: true, ...modifiers })
    )
    service.disableShortCuts()
    const toggled = toggle.mock.calls.length > 0
    toggle.mockRestore()
    return toggled
  }

  test('Alt + / toggles the sidebar', () => {
    expect(pressSlash({ altKey: true })).toBe(true)
  })

  test('Alt + / toggles it where "/" is typed with Shift, as on German keyboards', () => {
    expect(pressSlash({ altKey: true, shiftKey: true })).toBe(true)
  })

  test('Ctrl + / still toggles it where Alt changes the typed character, as on macOS', () => {
    expect(pressSlash({ ctrlKey: true })).toBe(true)
  })

  test('Ctrl + / toggles it where "/" is typed with Shift', () => {
    expect(pressSlash({ ctrlKey: true, shiftKey: true })).toBe(true)
  })
})

describe('SidebarService snapins another request is rendering', () => {
  async function answer(
    service: SidebarService,
    name: string,
    content: string | null
  ): Promise<void> {
    getSidebarSnapinContentsMock.mockImplementation(async () => ({ [name]: content }))
    await service.updateSnapinContent([name])
    getSidebarSnapinContentsMock.mockClear()
  }

  async function answerBeingRendered(service: SidebarService, name: string): Promise<void> {
    await answer(service, name, null)
  }

  test('keeps asking for a snapin that shows nothing yet', async () => {
    const service = createService(['hosts'])
    await answerBeingRendered(service, 'hosts')

    await vi.advanceTimersByTimeAsync(2000)
    await vi.advanceTimersByTimeAsync(2000)
    await vi.advanceTimersByTimeAsync(2000)

    expect(getSidebarSnapinContentsMock).toHaveBeenCalledTimes(3)
    expect(getSidebarSnapinContentsMock).toHaveBeenCalledWith(['hosts'], expect.any(Number), true)
  })

  test('stops asking once the snapin gets content', async () => {
    const service = createService(['hosts'])
    await answerBeingRendered(service, 'hosts')
    getSidebarSnapinContentsMock.mockResolvedValue({ hosts: 'rendered' })

    await vi.advanceTimersByTimeAsync(2000)
    await vi.advanceTimersByTimeAsync(2000)

    expect(getSidebarSnapinContentsMock).toHaveBeenCalledTimes(1)
  })

  test('asks only once per interval when another update also gets nothing', async () => {
    const service = createService(['hosts'])
    await answerBeingRendered(service, 'hosts')
    await answerBeingRendered(service, 'hosts')

    await vi.advanceTimersByTimeAsync(2000)

    expect(getSidebarSnapinContentsMock).toHaveBeenCalledTimes(1)
  })

  test('leaves a snapin that shows content to the next refresh', async () => {
    const service = createService(['hosts'])
    window.dispatchEvent(
      new CustomEvent('sidebar-new-snapin-content', { detail: { name: 'hosts', content: 'shown' } })
    )
    await vi.advanceTimersByTimeAsync(0)
    await answerBeingRendered(service, 'hosts')

    await vi.advanceTimersByTimeAsync(2000)

    expect(getSidebarSnapinContentsMock).not.toHaveBeenCalled()
  })

  test('leaves an empty snapin that is not being rendered to the next refresh', async () => {
    const service = createService(['hosts'])
    await answer(service, 'hosts', '')

    await vi.advanceTimersByTimeAsync(2000)

    expect(getSidebarSnapinContentsMock).not.toHaveBeenCalled()
  })
})

describe('SidebarService.addSnapin', () => {
  const offered: SidebarSnapin = {
    name: 'clock',
    title: 'Clock',
    component: { type: 'clock', props: { time: 'when the dialog opened' } }
  }

  test('shows a component snapin with the props built when it is added', async () => {
    const service = createService([])
    addSidebarSnapinMock.mockResolvedValue({
      name: 'clock',
      url: null,
      content: '',
      component: { type: 'clock', props: { time: 'when it was added' } }
    })

    await service.addSnapin(offered)

    expect(service.snapinsRef.value.at(-1)?.component).toEqual({
      type: 'clock',
      props: { time: 'when it was added' }
    })
  })

  test('shows the error of a component snapin that fails when it is added', async () => {
    const service = createService([])
    addSidebarSnapinMock.mockResolvedValue({
      name: 'clock',
      url: null,
      content: 'the error',
      component: null
    })

    await service.addSnapin(offered)

    expect(service.snapinsRef.value.at(-1)?.component).toBeUndefined()
  })
})
