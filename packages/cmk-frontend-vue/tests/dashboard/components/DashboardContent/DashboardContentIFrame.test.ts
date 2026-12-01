/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { render } from '@testing-library/vue'
import { describe, expect, it } from 'vitest'

import DashboardContentIFrame from '@/dashboard/components/DashboardContent/DashboardContentIFrame.vue'
import type { ContentProps } from '@/dashboard/components/DashboardContent/types'
import type { EffectiveWidgetFilterContext, IFrameContent } from '@/dashboard/types/widget'

const FILTER_CONTEXT: EffectiveWidgetFilterContext = {
  uses_infos: [],
  restricted_to_single: [],
  filters: { site: { site: 'prod' } }
}

function iframeProps(content: IFrameContent): ContentProps<IFrameContent> {
  return {
    widget_id: 'test-widget',
    general_settings: {
      title: { text: 'Test', render_mode: 'with_background' },
      render_background: true
    },
    content,
    effectiveTitle: 'Test',
    effective_filter_context: FILTER_CONTEXT,
    dashboardKey: { owner: 'cmkadmin', name: 'main' }
  }
}

function sourceOf(container: Element): URL {
  return new URL(container.querySelector('iframe')!.getAttribute('src')!)
}

function iframeSource(content: IFrameContent): URL {
  const { container } = render(DashboardContentIFrame, { props: iframeProps(content) })
  return sourceOf(container)
}

describe('DashboardContentIFrame', () => {
  it('includes the dashboard filters when the widget asks for them', () => {
    const source = iframeSource({
      type: 'url',
      url: 'https://example.com/page',
      include_context: true
    })

    expect(source.searchParams.get('site')).toBe('prod')
  })

  it('loads the page again with the changed filters', async () => {
    const props = iframeProps({
      type: 'url',
      url: 'https://example.com/page',
      include_context: true
    })
    const { container, rerender } = render(DashboardContentIFrame, { props })

    await rerender({
      ...props,
      effective_filter_context: { ...FILTER_CONTEXT, filters: { site: { site: 'test' } } }
    })

    expect(sourceOf(container).searchParams.get('site')).toBe('test')
  })

  it('embeds the configured URL when the widget includes nothing', () => {
    const source = iframeSource({
      type: 'url',
      url: 'https://example.com/page',
      include_context: false
    })

    expect(source.toString()).toBe('https://example.com/page')
  })

  it('embeds nothing while the URL is empty', () => {
    const { container } = render(DashboardContentIFrame, {
      props: iframeProps({ type: 'url', url: '', include_context: true })
    })

    expect(container.querySelector('iframe')).toBeNull()
    expect(container).not.toHaveTextContent('Invalid URL')
  })
})
