/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { RedocStandalone } from 'redoc'

document.addEventListener('DOMContentLoaded', () => {
  const container = document.querySelector('redoc')
  const specUrl = container?.getAttribute('spec-url')
  if (!container || !specUrl) return
  createRoot(container).render(createElement(RedocStandalone, { specUrl }))
})
