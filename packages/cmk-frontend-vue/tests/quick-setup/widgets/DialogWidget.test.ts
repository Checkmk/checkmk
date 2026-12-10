/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { render, screen } from '@testing-library/vue'
import { nextTick, ref } from 'vue'

import DialogWidget from '@/quick-setup/components/quick-setup/widgets/DialogWidget.vue'
import type { StageData } from '@/quick-setup/components/quick-setup/widgets/widget_types'
import { formDataKey } from '@/quick-setup/keys'

const CONDITION = { form_spec_id: 'services', key: 'otel' }

function renderDialog(formData: { [key: number]: StageData }) {
  const data = ref(formData)
  render(DialogWidget, {
    global: { provide: { [formDataKey as symbol]: data } },
    props: { text: 'Hello World', condition: CONDITION }
  })
  return data
}

describe('DialogWidget', () => {
  it('shows the text without a condition', () => {
    render(DialogWidget, { props: { text: 'Hello World' } })

    expect(screen.queryByText('Hello World')).toBeTruthy()
  })

  it('shows the text while the form value contains the key', () => {
    renderDialog({ 1: { services: { otel: [] } } })

    expect(screen.queryByText('Hello World')).toBeTruthy()
  })

  it('hides the text when the key is removed from the form value', async () => {
    const data = renderDialog({ 1: { services: { otel: [] } } })

    data.value = { 1: { services: {} } }
    await nextTick()

    expect(screen.queryByText('Hello World')).toBeNull()
  })
})
