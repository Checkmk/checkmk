/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { afterEach, beforeEach, describe, expect, jest, test } from '@jest/globals'

import { call_ajax } from '@/modules/ajax'
import {
  schedule_reload,
  set_init_reloaded_content,
  set_reload_interval,
  stop_reload_timer
} from '@/modules/utils'

// The content is fetched via AJAX, which jsdom can't serve. The tests hand the handlers the response
// instead.
jest.mock('@/modules/ajax', () => ({ call_ajax: jest.fn() }))

type ReloadHandlers = {
  response_handler: (data: unknown, code: string) => void
  error_handler: (data: unknown, status_code: number) => void
}

// Lets the time of the reload run out and returns the handlers the content request was given
function request_reload(): ReloadHandlers {
  schedule_reload(undefined, 0)
  const calls = jest.mocked(call_ajax).mock.calls
  return calls[calls.length - 1][1] as unknown as ReloadHandlers
}

function data_container(): HTMLElement {
  return document.getElementById('data_container')!
}

let init_reloaded_content: jest.Mock<(container: HTMLElement) => void>

beforeEach(() => {
  jest.useFakeTimers()
  document.body.innerHTML = '<div id="data_container"></div>'
  set_reload_interval(30)
  // The first reload also resets the flag remembering that an error was shown
  request_reload().response_handler(null, '<table><tr><td>first</td></tr></table>')
  init_reloaded_content = jest.fn()
  set_init_reloaded_content(init_reloaded_content)
})

afterEach(() => {
  stop_reload_timer()
  jest.useRealTimers()
  jest.mocked(call_ajax).mockClear()
})

describe('a reload of the content of a view', () => {
  test('sets up the reloaded content', () => {
    let content_when_set_up = ''
    init_reloaded_content.mockImplementation((container) => {
      content_when_set_up = container.innerHTML
    })

    request_reload().response_handler(null, '<table><tr><td>second</td></tr></table>')

    expect(init_reloaded_content).toHaveBeenCalledTimes(1)
    expect(init_reloaded_content).toHaveBeenCalledWith(data_container())
    expect(content_when_set_up).toContain('second')
  })

  test('schedules the next reload', () => {
    stop_reload_timer()

    request_reload().response_handler(null, '<table></table>')

    expect(jest.getTimerCount()).toBe(1)
  })
})

describe('a failed reload of the content of a view', () => {
  test('shows the error above the content, once', () => {
    const handlers = request_reload()

    handlers.error_handler(null, 500)
    handlers.error_handler(null, 500)

    const errors = data_container().querySelectorAll('div.error')
    expect(errors).toHaveLength(1)
    expect(errors[0].textContent).toContain('Update failed (500)')
    expect(data_container().firstElementChild).toBe(errors[0])
  })

  // The sticky headers of a table are kept up to date by listeners and observers bound to its nodes.
  // Replacing the nodes would leave them without.
  test('keeps the nodes of the content', () => {
    const table = data_container().querySelector('table')

    request_reload().error_handler(null, 500)

    expect(data_container().querySelector('table')).toBe(table)
  })

  test('schedules the next reload', () => {
    stop_reload_timer()

    request_reload().error_handler(null, 500)

    expect(jest.getTimerCount()).toBe(1)
  })
})
