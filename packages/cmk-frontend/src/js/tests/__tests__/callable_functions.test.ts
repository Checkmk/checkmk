/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { afterEach, beforeEach, describe, expect, jest, test } from '@jest/globals'

import { init_callable_ts_functions } from '@/modules/callable_functions'
import { insert_before, sync_column_header_offsets } from '@/modules/layout'

// The functions themselves are not what is tested here, only how they are called
jest.mock('@/modules/forms', () => ({ confirm_on_form_leave: jest.fn() }))
jest.mock('@/modules/layout', () => ({
  insert_before: jest.fn(),
  sync_box_column_header_offsets: jest.fn(),
  sync_column_header_offsets: jest.fn()
}))
jest.mock('@/modules/qrcode_rendering', () => ({ render_qr_code: jest.fn() }))
jest.mock('@/modules/sites', () => ({ lock_and_redirect: jest.fn() }))
jest.mock('@/modules/tracking_display', () => ({ render_stats_table: jest.fn() }))
jest.mock('@/modules/utils', () => ({ fix_simplebar_scroll_to_id_in_chrome: jest.fn() }))

let console_error: jest.SpiedFunction<typeof console.error>

beforeEach(() => {
  console_error = jest.spyOn(console, 'error').mockImplementation(() => {})
})

afterEach(() => {
  console_error.mockRestore()
  jest.mocked(insert_before).mockReset()
  jest.mocked(sync_column_header_offsets).mockReset()
})

function render_calls(...calls: string[]) {
  document.body.innerHTML = calls.join('')
}

const call_insert_before = (arguments_: string) =>
  `<div id="a" data-cmk_call_ts_function="insert_before" data-cmk_call_ts_arguments='${arguments_}'></div>`
const call_sync_column_header_offsets =
  '<table data-cmk_call_ts_function="sync_column_header_offsets"></table>'

describe('init_callable_ts_functions', () => {
  test('calls the function with the container and its arguments', () => {
    render_calls(call_insert_before('{"target": "b"}'))

    init_callable_ts_functions(document)

    expect(insert_before).toHaveBeenCalledWith(document.getElementById('a'), { target: 'b' })
  })

  test('calls the function of a container within the given element only', () => {
    render_calls(
      `<div id="reloaded">${call_sync_column_header_offsets}</div>`,
      call_insert_before('{}')
    )

    init_callable_ts_functions(document.getElementById('reloaded')!)

    expect(sync_column_header_offsets).toHaveBeenCalledTimes(1)
    expect(insert_before).not.toHaveBeenCalled()
  })

  test('still calls the later functions when one throws', () => {
    jest.mocked(insert_before).mockImplementation(() => {
      throw new Error('broken')
    })
    render_calls(call_insert_before('{}'), call_sync_column_header_offsets)

    expect(() => init_callable_ts_functions(document)).not.toThrow()

    expect(sync_column_header_offsets).toHaveBeenCalledTimes(1)
    expect(console_error).toHaveBeenCalledTimes(1)
    expect(console_error.mock.calls[0][0]).toContain('insert_before')
  })

  test('logs a function that rejects and still calls the later ones', async () => {
    jest.mocked(insert_before).mockImplementation(() => Promise.reject(new Error('rejected')))
    render_calls(call_insert_before('{}'), call_sync_column_header_offsets)

    init_callable_ts_functions(document)
    await new Promise((resolve) => setTimeout(resolve, 0))

    expect(sync_column_header_offsets).toHaveBeenCalledTimes(1)
    expect(console_error).toHaveBeenCalledTimes(1)
    expect(console_error.mock.calls[0][0]).toContain('insert_before')
  })

  test('logs an unknown function and still calls the later ones', () => {
    render_calls(
      '<div data-cmk_call_ts_function="no_such_function"></div>',
      call_sync_column_header_offsets
    )

    expect(() => init_callable_ts_functions(document)).not.toThrow()

    expect(sync_column_header_offsets).toHaveBeenCalledTimes(1)
    expect(console_error).toHaveBeenCalledTimes(1)
    expect(console_error.mock.calls[0][0]).toContain('no_such_function')
  })

  test('logs arguments that are no JSON and still calls the later functions', () => {
    render_calls(call_insert_before('{not json'), call_sync_column_header_offsets)

    expect(() => init_callable_ts_functions(document)).not.toThrow()

    expect(insert_before).not.toHaveBeenCalled()
    expect(sync_column_header_offsets).toHaveBeenCalledTimes(1)
    expect(console_error).toHaveBeenCalledTimes(1)
  })
})
