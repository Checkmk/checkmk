/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { vi } from 'vitest'

// Longer than a link menu waits to open on hover or focus, and to close once left.
const MENU_DELAY_MS = 400

/** Steps a user on a fake clock past the delay of a link menu, instead of sleeping. */
export async function pastMenuDelay(): Promise<void> {
  await vi.advanceTimersByTimeAsync(MENU_DELAY_MS)
}
