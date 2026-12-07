/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { describe, expect, it, vi } from 'vitest'

import {
  buildCheckmkUrl,
  buildCountsViewUrl,
  buildFolderStateViewUrl,
  buildHostStateViewUrl,
  buildServiceStateViewUrl,
  hostStateOn,
  openUrl,
  stripCheckmkBase,
  svcStateOn
} from '@/maps/utils/mapNavigation'
import { newMapElement } from '@/maps/utils/model'

import { anObject } from '../support/fixtures'

describe('svcStateOn / hostStateOn', () => {
  it('maps monitoring states to Checkmk filter checkboxes', () => {
    expect(svcStateOn('OK')).toBe('st0')
    expect(svcStateOn('WARNING')).toBe('st1')
    expect(svcStateOn('CRITICAL')).toBe('st2')
    expect(svcStateOn('UNKNOWN')).toBe('st3')
    expect(svcStateOn('PENDING')).toBe('stp')
    expect(hostStateOn('UP')).toBe('hst0')
    expect(hostStateOn('DOWN')).toBe('hst1')
    expect(hostStateOn('UNREACHABLE')).toBe('hst2')
    expect(hostStateOn('PENDING')).toBe('hstp')
  })
})

describe('buildCheckmkUrl', () => {
  it('links a line to the object it shows', () => {
    const line = newMapElement({
      id: 'l',
      type: 'line',
      line_object_type: 'hostgroup',
      group_name: 'web'
    })
    const url = buildCheckmkUrl(line, 'http://h/SITE/check_mk/')
    const inner = new URL(url!, 'http://h').searchParams.get('start_url') ?? ''
    expect(inner).toContain('view_name=hostgroup')
    expect(inner).toContain('hostgroup=web')
  })
})

describe('stripCheckmkBase', () => {
  it('drops an unsafe scheme behind leading whitespace', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})

    expect(stripCheckmkBase(' javascript:alert(1)//check_mk')).toBe('')

    expect(warn).toHaveBeenCalled()
    warn.mockRestore()
  })

  it('keeps the site part of a Checkmk URL', () => {
    expect(stripCheckmkBase('http://h/SITE/check_mk/')).toBe('http://h/SITE')
  })
})

describe('buildServiceStateViewUrl', () => {
  const cmk = 'http://h/SITE/check_mk/'

  // The link is wrapped in index.py?start_url=… to keep Checkmk's chrome; the
  // real view.py target lives (relative) inside the decoded start_url param.
  function innerView(url: string | null): string {
    expect(url).toContain('/SITE/check_mk/index.py')
    return new URL(url!, 'http://h').searchParams.get('start_url') ?? ''
  }

  it('builds the host-scoped allservices view with the state checkbox on', () => {
    const inner = innerView(buildServiceStateViewUrl(cmk, { host: 'web01' }, 'CRITICAL'))
    expect(inner).toContain('view.py?')
    expect(inner).toContain('view_name=allservices')
    expect(inner).toContain('host=web01')
    expect(inner).toContain('st2=on')
    expect(inner).toContain('_active=svcstate%3Bhost')
  })

  it('switches to the site filter for site targets', () => {
    const inner = innerView(buildServiceStateViewUrl(cmk, { site: 'remote1' }, 'WARNING'))
    expect(inner).toContain('site=remote1')
    expect(inner).toContain('st1=on')
    expect(inner).toContain('_active=svcstate%3Bsite')
  })

  it('returns null outside a Checkmk deployment or without a target', () => {
    expect(buildServiceStateViewUrl(null, { host: 'web01' }, 'OK')).toBeNull()
    expect(buildServiceStateViewUrl(cmk, {}, 'OK')).toBeNull()
  })

  it('links PENDING to the svcstate "stp" checkbox', () => {
    const inner = innerView(buildServiceStateViewUrl(cmk, { host: 'web01' }, 'PENDING'))
    expect(inner).toContain('view_name=allservices')
    expect(inner).toContain('host=web01')
    expect(inner).toContain('stp=on')
  })

  it('returns null for states the svcstate filter cannot express', () => {
    expect(buildServiceStateViewUrl(cmk, { host: 'web01' }, 'DOWN')).toBeNull()
  })
})

describe('buildHostStateViewUrl', () => {
  it('links pending hosts through the pending box of the host state filter', () => {
    const url = buildHostStateViewUrl(
      'http://h/SITE/check_mk/',
      { hosts: ['web01', 'db01'] },
      'PENDING'
    )
    const inner = new URL(url!, 'http://h').searchParams.get('start_url') ?? ''
    expect(inner).toContain('view_name=allhosts')
    expect(inner).toContain('hstp=on')
  })
})

describe('buildHostStateViewUrl of a site', () => {
  it('opens the hosts of the site in the state', () => {
    const url = buildHostStateViewUrl('http://h/SITE/check_mk/', { site: 'remote' }, 'DOWN')
    const inner = new URL(url!, 'http://h').searchParams.get('start_url') ?? ''
    const view = new URLSearchParams(inner.split('?')[1] ?? '')
    expect(view.get('view_name')).toBe('allhosts')
    expect(view.get('site')).toBe('remote')
    expect(view.get('hst1')).toBe('on')
    expect(view.get('_active')).toBe('hoststate;site')
  })
})

describe('buildCountsViewUrl', () => {
  const cmk = 'http://h/SITE/check_mk/'

  it('links no count of a dynamic group of services', () => {
    const group = anObject({ id: 'g', type: 'dyngroup', object_types: 'service' })
    expect(buildCountsViewUrl(cmk, group, 'services', ['web01'], 'CRITICAL')).toBeNull()
    expect(buildCountsViewUrl(cmk, group, 'hosts', ['web01'], 'DOWN')).toBeNull()
  })

  // A migrated bundle keeps the objects it named, but counts its hosts.
  it('links the counts of a bundle that names services to its hosts', () => {
    const bundle = anObject({
      id: 'b',
      type: 'dyngroup',
      object_types: 'service',
      bundle_kind: 'location'
    })
    const url = buildCountsViewUrl(cmk, bundle, 'services', ['web01'], 'CRITICAL')
    const inner = new URL(url!, 'http://h').searchParams.get('start_url') ?? ''
    expect(new URLSearchParams(inner.split('?')[1] ?? '').get('host_regex')).toBe('^(web01)$')
  })

  it('links the counts of a dynamic group of hosts to its member hosts', () => {
    const group = anObject({ id: 'g', type: 'dyngroup', object_types: 'host' })
    const url = buildCountsViewUrl(cmk, group, 'services', ['web01'], 'CRITICAL')
    const inner = new URL(url!, 'http://h').searchParams.get('start_url') ?? ''
    expect(new URLSearchParams(inner.split('?')[1] ?? '').get('host_regex')).toBe('^(web01)$')
  })
})

describe('buildFolderStateViewUrl', () => {
  const cmk = 'http://h/SITE/check_mk/'
  const innerView = (url: string | null): URLSearchParams =>
    new URLSearchParams(
      (new URL(url!, 'http://h').searchParams.get('start_url') ?? '').split('?')[1] ?? ''
    )

  it('opens the services in a service state under the folder', () => {
    const view = innerView(buildFolderStateViewUrl(cmk, 'dc/rack-1', 'WARNING'))
    expect(view.get('view_name')).toBe('allservices')
    expect(view.get('wato_folder')).toBe('dc/rack-1')
    expect(view.get('st1')).toBe('on')
    expect(view.get('_active')).toBe('svcstate;wato_folder')
  })

  it('opens the hosts in a host state under the folder', () => {
    const view = innerView(buildFolderStateViewUrl(cmk, 'dc', 'DOWN'))
    expect(view.get('view_name')).toBe('allhosts')
    expect(view.get('hst1')).toBe('on')
    expect(view.get('_active')).toBe('hoststate;wato_folder')
  })

  it('links nothing for OK, which no filter can express, or outside Checkmk', () => {
    expect(buildFolderStateViewUrl(cmk, 'dc', 'OK')).toBeNull()
    expect(buildFolderStateViewUrl(null, 'dc', 'CRITICAL')).toBeNull()
  })
})

describe('a count link into a Checkmk view', () => {
  const cmk = 'http://h/SITE/check_mk/'

  it.each([
    ['services of a host', buildServiceStateViewUrl(cmk, { host: 'web01' }, 'CRITICAL')],
    ['hosts of a site', buildHostStateViewUrl(cmk, { site: 'remote' }, 'DOWN')],
    ['services under a folder', buildFolderStateViewUrl(cmk, 'dc', 'WARNING')]
  ])('to the %s shows the filter applied, with its popup closed', (_, url) => {
    const inner = new URL(url!, 'http://h').searchParams.get('start_url') ?? ''
    const view = new URLSearchParams(inner.split('?')[1] ?? '')
    expect(view.get('filled_in')).toBe('filter')
    expect(view.get('_show_filter_form')).toBe('0')
    expect(view.get('display_options')).toBeNull()
  })
})

describe('openUrl', () => {
  function clickedHrefs(run: () => void): string[] {
    const hrefs: string[] = []
    const orig = HTMLAnchorElement.prototype.click
    HTMLAnchorElement.prototype.click = function (this: HTMLAnchorElement) {
      hrefs.push(this.href)
    }
    try {
      run()
    } finally {
      HTMLAnchorElement.prototype.click = orig
    }
    return hrefs
  }

  it('opens http(s)/mailto/tel and relative URLs', () => {
    const hrefs = clickedHrefs(() => {
      openUrl('https://example.com/x', '_blank')
      openUrl('mailto:ops@example.com', '_blank')
      openUrl('/relative/path', '_self')
    })
    expect(hrefs).toHaveLength(3)
  })

  it('refuses javascript: URLs even with embedded control characters', () => {
    // Each refusal warns about the blocked scheme; capture it so the warning is
    // asserted rather than leaking to the console.
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const hrefs = clickedHrefs(() => {
      openUrl('javascript:alert(1)', '_blank')
      openUrl('java\tscript:alert(1)', '_blank')
      openUrl('java\nscript:alert(1)', '_blank')
      openUrl('data:text/html,<script>alert(1)</script>', '_blank')
    })
    expect(hrefs).toHaveLength(0)
    expect(warn).toHaveBeenCalled()
    warn.mockRestore()
  })
})
