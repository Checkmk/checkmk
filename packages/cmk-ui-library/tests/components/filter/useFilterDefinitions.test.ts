/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { render, screen } from '@testing-library/vue'
import {
  type FilterDefinitions,
  useOptionalFilterDefinitions,
  useProvideFilterDefinitions
} from 'cmk-ui-library/components/filter'
import { expect, test } from 'vitest'
import { type Ref, defineComponent, h } from 'vue'

const HOST_STATE: FilterDefinitions = {
  host_state: {
    id: 'host_state',
    title: 'Host state',
    domainType: 'visual_filter',
    links: [],
    extensions: { info: 'host', group: null, is_show_more: false, components: [] }
  }
}

const filterTitle = defineComponent({
  setup() {
    const definitions = useOptionalFilterDefinitions()
    return () => h('span', definitions.value?.host_state?.title ?? 'No definitions')
  }
})

test('useOptionalFilterDefinitions gives the definitions once they load', async () => {
  let provided: Ref<FilterDefinitions | null> | undefined
  const page = defineComponent({
    setup() {
      provided = useProvideFilterDefinitions().filterDefinitions
      return () => h(filterTitle)
    }
  })
  render(page)

  provided!.value = HOST_STATE

  expect(await screen.findByText('Host state')).toBeInTheDocument()
})

test('useOptionalFilterDefinitions gives null where nothing provides definitions', () => {
  render(filterTitle)

  expect(screen.getByText('No definitions')).toBeInTheDocument()
})
