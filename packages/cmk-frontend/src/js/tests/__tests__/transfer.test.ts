/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { afterEach, beforeEach, describe, expect, test } from '@jest/globals'

import { submit_crash_report } from '@/modules/transfer'

const CRASH_ID = '0e2b8c1a-1f3a-11ef-9a1b-0242ac120002'

// Answers every request synchronously with the given body, like the crash report server
function fake_server(response_text: string): typeof XMLHttpRequest {
  return class {
    withCredentials = false
    readyState = 0
    status = 0
    statusText = ''
    responseText = ''
    onreadystatechange: (() => void) | null = null
    open() {}
    setRequestHeader() {}
    send() {
      this.readyState = 4
      this.status = 200
      this.responseText = response_text
      this.onreadystatechange?.()
    }
  } as unknown as typeof XMLHttpRequest
}

describe('submit_crash_report', () => {
  const real_xhr = window.XMLHttpRequest

  beforeEach(() => {
    document.head.innerHTML = '<meta name="cmk-csrf-token" content="token">'
    document.body.innerHTML =
      '<div id="pending_msg"></div>' +
      '<div id="success_msg"><div>Submitted (ID: ###ID###). <a href="x">More</a></div></div>' +
      '<div id="fail_msg"><div>Submission failed</div></div>'
  })

  afterEach(() => {
    window.XMLHttpRequest = real_xhr
  })

  test('shows the returned crash ID in the success message', () => {
    window.XMLHttpRequest = fake_server(`OK ${CRASH_ID}`)

    submit_crash_report('https://crash.example.com', '')

    expect(document.getElementById('success_msg')!.innerHTML).toEqual(
      `<div>Submitted (ID: ${CRASH_ID}). <a href="x">More</a></div>`
    )
  })

  test('shows an error text from the server as text', () => {
    window.XMLHttpRequest = fake_server('Invalid <img src=x onerror=alert(1)> provided')

    submit_crash_report('https://crash.example.com', '')

    expect(document.getElementById('fail_msg')!.textContent).toEqual(
      'Submission failed (Invalid <img src=x onerror=alert(1)> provided).'
    )
  })

  test('shows the crash ID from an answer with a trailing newline', () => {
    window.XMLHttpRequest = fake_server(`OK ${CRASH_ID}\n`)

    submit_crash_report('https://crash.example.com', '')

    expect(document.getElementById('success_msg')!.textContent).toEqual(
      `Submitted (ID: ${CRASH_ID}). More`
    )
  })

  test('shows a crash ID containing markup as text', () => {
    window.XMLHttpRequest = fake_server('OK <img/src=x/onerror=alert(1)>')

    submit_crash_report('https://crash.example.com', '')

    expect(document.getElementById('success_msg')!.textContent).toEqual(
      'Submitted (ID: <img/src=x/onerror=alert(1)>). More'
    )
  })
})
