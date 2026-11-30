/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */

/*
 * Pings the trial service from the browser.
 *
 * The string body goes out as text/plain, so the request needs no CORS preflight.
 * Its answer is opaque, and a failed ping must not affect the page.
 */
export function sendTrialPing(url: string, pingId: string, checkmkOmdVersion: string): void {
  fetch(url, {
    method: 'POST',
    mode: 'no-cors',
    credentials: 'omit',
    referrerPolicy: 'no-referrer',
    keepalive: true,
    body: JSON.stringify({
      caller: 'frontend',
      ping_id: pingId,
      checkmk_omd_version: checkmkOmdVersion
    })
  }).catch(() => {})
}
