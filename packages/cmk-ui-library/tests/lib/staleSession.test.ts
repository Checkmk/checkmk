/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { cmkFetch } from 'cmk-ui-library/lib/cmkFetch'
import { CmkApiError } from 'cmk-ui-library/lib/error'
import { StaleSession, StaleSessionError } from 'cmk-ui-library/lib/staleSession'
import { untypedHttp, useMswServer } from 'cmk-ui-library/vitest.msw'
import { HttpResponse } from 'msw'
import { afterEach, beforeEach, vi } from 'vitest'

const SITE = 'http://localhost:3000/mysite/check_mk'

useMswServer(
  untypedHttp.get(`${SITE}/ajax_poll.py`, () =>
    HttpResponse.redirect(`${SITE}/login.py?_origtarget=ajax_poll.py`, 302)
  ),
  untypedHttp.get(`${SITE}/login.py`, () => HttpResponse.html('<html>Login</html>')),
  untypedHttp.get(`${SITE}/moved.py`, () => HttpResponse.redirect(`${SITE}/index.py`, 302)),
  untypedHttp.get(`${SITE}/index.py`, () => HttpResponse.html('<html>Index</html>')),
  untypedHttp.get(`${SITE}/denied.py`, () =>
    HttpResponse.text('Permission denied', { status: 401, statusText: 'Unauthorized' })
  ),
  untypedHttp.get(`${SITE}/api/internal/version`, () =>
    HttpResponse.json({ title: 'Unauthorized', status: 401 }, { status: 401 })
  ),
  untypedHttp.get(`${SITE}/ajax_fine.py`, () => HttpResponse.json({ result_code: 0, result: 'ok' }))
)

let reported: ReturnType<typeof vi.fn<() => void>>
let stopListening: () => void

beforeEach(() => {
  StaleSession.reset()
  reported = vi.fn<() => void>()
  stopListening = StaleSession.onExpired(reported)
})

afterEach(() => {
  stopListening()
})

test('a request redirected to the login page fails as a stale session', async () => {
  await expect(cmkFetch(`${SITE}/ajax_poll.py`, {})).rejects.toBeInstanceOf(StaleSessionError)
})

test('a REST API request answered with 401 fails as a stale session', async () => {
  await expect(cmkFetch(`${SITE}/api/internal/version`, {})).rejects.toBeInstanceOf(
    StaleSessionError
  )
})

test('a stale session names the request that hit it, not the login page', async () => {
  await expect(cmkFetch(`${SITE}/ajax_poll.py`, {})).rejects.toSatisfy(
    (error) => error instanceof StaleSessionError && error.getContext() === `${SITE}/ajax_poll.py`
  )
})

test('a stale session reads as a 401 to callers that handle one', async () => {
  await expect(cmkFetch(`${SITE}/ajax_poll.py`, {})).rejects.toSatisfy(
    (error) => error instanceof CmkApiError && error.statusCode === 401
  )
})

test('a page denying access with 401 is not taken for a stale session', async () => {
  const response = await cmkFetch(`${SITE}/denied.py`, {})

  expect(response.status).toBe(401)
  expect(reported).not.toHaveBeenCalled()
})

test('a redirect to another page than the login is not taken for a stale session', async () => {
  const response = await cmkFetch(`${SITE}/moved.py`, {})

  expect(response.status).toBe(200)
  expect(reported).not.toHaveBeenCalled()
})

test('concurrent requests that hit a stale session report it once', async () => {
  await Promise.allSettled([
    cmkFetch(`${SITE}/ajax_poll.py`, {}),
    cmkFetch(`${SITE}/ajax_poll.py`, {}),
    cmkFetch(`${SITE}/api/internal/version`, {})
  ])

  expect(reported).toHaveBeenCalledTimes(1)
})

test('a request with a valid session reports nothing', async () => {
  const response = await cmkFetch(`${SITE}/ajax_fine.py`, {})

  expect(await response.json()).toEqual({ result_code: 0, result: 'ok' })
  expect(reported).not.toHaveBeenCalled()
})

test('a stale session is reported again once reset after logging in again', async () => {
  await cmkFetch(`${SITE}/ajax_poll.py`, {}).catch(() => {})
  StaleSession.reset()
  await cmkFetch(`${SITE}/ajax_poll.py`, {}).catch(() => {})

  expect(reported).toHaveBeenCalledTimes(2)
})

test('a listener registered after an expiry was reported is called right away', async () => {
  await cmkFetch(`${SITE}/ajax_poll.py`, {}).catch(() => {})
  const lateListener = vi.fn<() => void>()

  const stopLateListener = StaleSession.onExpired(lateListener)
  stopLateListener()

  expect(lateListener).toHaveBeenCalledTimes(1)
})

test('an expiry nothing listens for still shows in the console', async () => {
  stopListening()
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})

  await cmkFetch(`${SITE}/ajax_poll.py`, {}).catch(() => {})

  expect(warn).toHaveBeenCalledWith('Checkmk: your session has expired. Please log in again.')
  warn.mockRestore()
})

test('an expiry a listener handles stays out of the console', async () => {
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})

  await cmkFetch(`${SITE}/ajax_poll.py`, {}).catch(() => {})

  expect(warn).not.toHaveBeenCalled()
  warn.mockRestore()
})
