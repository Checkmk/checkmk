/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { MapElement } from '@/maps/types/api'

import { asBoundObject } from './naming'
import { SAFE_URL_SCHEMES, hasSafeUrlAuthority } from './sanitize'

// Strip the trailing "/check_mk" segment (and trailing slash) from a stored
// Checkmk GUI URL, leaving the site base every deep link is built from.
//
// Every :href in the map UI is built on top of this, and unlike openUrl() a
// bound href has no scheme check of its own — so an unsafe base is dropped here
// rather than at each call site. The server rejects such a value on save
// (shared/validators.py); this covers configs that predate it.
export function stripCheckmkBase(checkmkUrl: string | null | undefined): string {
  if (!checkmkUrl) {
    return ''
  }
  if (!isSafeUrl(checkmkUrl)) {
    console.warn(`stripCheckmkBase: blocked unsafe URL scheme: ${checkmkUrl}`)
    return ''
  }
  return checkmkUrl.replace(/\/check_mk\/?$/, '').replace(/\/$/, '')
}

function _baseAndSite(
  checkmkUrl: string | null,
  siteOverride?: string | null
): { base: string; p: Record<string, string> } | null {
  const base = stripCheckmkBase(checkmkUrl)
  if (!base) {
    return null
  }
  // Don't fall back to the URL's path segment — on a central that would pin
  // the link to the central site id even for hosts on remotes.
  const p: Record<string, string> = {}
  if (siteOverride) {
    p.site = siteOverride
  }
  return { base, p }
}

// Wrap a relative Checkmk path in `index.py?start_url=…` so the landing page
// keeps Checkmk's chrome (sidebar, top-bar, breadcrumbs) instead of dropping
// the operator into a bare view. Bare view URLs are still useful inside an
// embedded iframe (no double chrome), but at the Maps layer "open in
// Checkmk" always means "open the real Checkmk page".
function _wrapInChrome(base: string, viewPath: string, viewParams: URLSearchParams): string {
  const inner = `${viewPath}?${viewParams}`
  const outer = new URLSearchParams({ start_url: inner })
  return `${base}/check_mk/index.py?${outer}`
}

// One Checkmk view deep link. ``chrome: true`` wraps it in
// index.py?start_url=… so the landing page keeps Checkmk's sidebar/topbar
// (see _wrapInChrome) — bare view URLs stay useful inside embedded iframes.
export function buildCheckmkViewUrl(
  checkmkUrl: string | null | undefined,
  viewName: string,
  params: Record<string, string> = {},
  opts: { site?: string | null; chrome?: boolean } = {}
): string | null {
  const base = stripCheckmkBase(checkmkUrl)
  if (!base) {
    return null
  }
  const p: Record<string, string> = { view_name: viewName, ...params }
  if (opts.site) {
    p.site = opts.site
  }
  const search = new URLSearchParams(p)
  return opts.chrome ? _wrapInChrome(base, 'view.py', search) : `${base}/check_mk/view.py?${search}`
}

export function buildCheckmkUrl(
  object: MapElement,
  checkmkUrl: string | null,
  siteOverride?: string | null
): string | null {
  const obj = asBoundObject(object)
  // Don't fall back to the URL's path segment for the site — on a central
  // that would pin the link to the central site id even for remote hosts.
  const opts = { site: siteOverride ?? null, chrome: true }
  if (obj.type === 'host' && obj.host_name) {
    return buildCheckmkViewUrl(checkmkUrl, 'hoststatus', { host: obj.host_name }, opts)
  }
  if (obj.type === 'service' && obj.host_name && obj.service_description) {
    return buildCheckmkViewUrl(
      checkmkUrl,
      'service',
      { host: obj.host_name, service: obj.service_description },
      opts
    )
  }
  if (obj.type === 'hostgroup' && obj.group_name) {
    return buildCheckmkViewUrl(checkmkUrl, 'hostgroup', { hostgroup: obj.group_name }, opts)
  }
  if (obj.type === 'servicegroup' && obj.group_name) {
    return buildCheckmkViewUrl(checkmkUrl, 'servicegroup', { servicegroup: obj.group_name }, opts)
  }
  if (obj.type === 'aggregation' && obj.aggregation_id) {
    return buildCheckmkViewUrl(
      checkmkUrl,
      'aggr_single',
      { aggr_name: obj.aggregation_id, po_aggr_expand: '1' },
      opts
    )
  }
  if (obj.type === 'site' && obj.host_name) {
    // Site root drills into the per-site host overview.
    return buildCheckmkViewUrl(checkmkUrl, 'allhosts', {}, { site: obj.host_name, chrome: true })
  }
  return null
}

/**
 * For object types where the live monitoring view (``buildCheckmkUrl``)
 * isn't where the operator's "edit this thing" intent leads, return the
 * configuration/setup URL.
 *
 * BI aggregations: when ``packId`` is supplied (resolved from the
 * AggregationInfo cache the EditPanel + Drawer already keep), deep-link
 * straight into the rules editor of that pack (``mode=bi_rules&pack=…``)
 * so the operator can immediately find + edit the aggregation. Falls
 * back to the BI packs overview (``mode=bi_packs``) when no pack id is
 * available — better than nothing, just one extra click.
 */
export function buildCheckmkSetupUrl(
  obj: MapElement,
  checkmkUrl: string | null,
  packId?: string | null,
  siteOverride?: string | null
): string | null {
  const r = _baseAndSite(checkmkUrl, siteOverride)
  if (!r) {
    return null
  }
  const { base, p } = r
  if (obj.type === 'aggregation') {
    if (packId) {
      p.mode = 'bi_rules'
      p.pack = packId
    } else {
      p.mode = 'bi_packs'
    }
    return _wrapInChrome(base, 'wato.py', new URLSearchParams(p))
  }
  return null
}

// Defense-in-depth mirror of the backend allowlist (shared/validators.py):
// map JSON predating the server-side check may still carry hostile URLs.
const SAFE_PROTOCOLS = SAFE_URL_SCHEMES.map((s) => `${s}:`)

function isSafeUrl(url: string): boolean {
  try {
    return (
      SAFE_PROTOCOLS.includes(new URL(url, window.location.href).protocol) &&
      hasSafeUrlAuthority(url)
    )
  } catch {
    return false
  }
}

// Uses a real <a> click so the browser doesn't treat it as a popup (important
// when Maps runs inside a Checkmk iframe — window.open gets popup-blocked).
export function openUrl(url: string, target: string): void {
  let protocol: string
  try {
    protocol = new URL(url, window.location.href).protocol
  } catch {
    console.warn(`openUrl: unparseable URL blocked: ${url}`)
    return
  }
  if (!SAFE_PROTOCOLS.includes(protocol)) {
    console.warn(`openUrl: blocked unsafe URL scheme: ${protocol}`)
    return
  }
  if (!hasSafeUrlAuthority(url)) {
    console.warn(`openUrl: blocked unsafe URL authority: ${url}`)
    return
  }
  const a = document.createElement('a')
  a.href = url
  a.target = target
  a.rel = 'noreferrer'
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
}

// Checkmk's filter machinery takes a single "svc_state" / "host_state" filter
// whose individual st*/hst* checkboxes are interpreted as a bitmask. A box
// only counts as ON when its parameter is present and equals "on" — sending
// "off" or omitting it both mean "exclude this state". The whole filter is
// only honored when "_active" lists svcstate/hoststate alongside the host /
// site filter; without it the Setup-defined view defaults win.
export function svcStateOn(state: string): string {
  if (state === 'CRITICAL') {
    return 'st2'
  }
  if (state === 'WARNING') {
    return 'st1'
  }
  if (state === 'UNKNOWN') {
    return 'st3'
  }
  if (state === 'PENDING') {
    return 'stp'
  }
  return 'st0' // OK
}

export function hostStateOn(state: string): string {
  if (state === 'DOWN') {
    return 'hst1'
  }
  if (state === 'UNREACHABLE') {
    return 'hst2'
  }
  if (state === 'PENDING') {
    return 'hstp'
  }
  return 'hst0' // UP
}

// filled_in applies the filters; Checkmk then opens its filter popup unless
// told otherwise, which would cover the rows the link was opened for.
export const FILTERED_VIEW = { filled_in: 'filter', _show_filter_form: '0' }

// host_regex over more than this many members would push the view URL past
// Apache's ~8 KB request-line limit, so the pill stays non-clickable above it.
const _MAX_HOST_REGEX_MEMBERS = 90

/**
 * Checkmk view listing the services of a host, a site, a host group or a set of
 * hosts, filtered to one state —
 * the target of the clickable state pills/chips in HoverMenu and DetailDrawer.
 * Returns null outside a Checkmk deployment or for states the svcstate filter
 * can't express (PENDING maps to the filter's "stp" checkbox, so it's fine).
 */
export function buildServiceStateViewUrl(
  checkmkUrl: string | null,
  target: {
    host?: string | null | undefined
    site?: string | null | undefined
    hosts?: string[] | null | undefined
    hostgroup?: string | null | undefined
  },
  state: string
): string | null {
  if (!checkmkUrl) {
    return null
  }
  if (!['OK', 'WARNING', 'CRITICAL', 'UNKNOWN', 'PENDING'].includes(state)) {
    return null
  }
  const params: Record<string, string> = {
    ...FILTERED_VIEW,
    _active: 'svcstate;host',
    [svcStateOn(state)]: 'on'
  }
  if (target.site) {
    params.site = target.site
    params._active = 'svcstate;site'
  } else if (target.host) {
    params.host = target.host
  } else if (target.hostgroup) {
    params.opthost_group = target.hostgroup
    params._active = 'svcstate;opthostgroup'
  } else if (target.hosts && target.hosts.length) {
    if (target.hosts.length > _MAX_HOST_REGEX_MEMBERS) {
      return null
    }
    const alt = target.hosts.map((h) => h.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')
    params.host_regex = `^(${alt})$`
    params._active = 'svcstate;hostregex'
  } else {
    return null
  }
  return buildCheckmkViewUrl(checkmkUrl, 'allservices', params, { chrome: true })
}

/**
 * Checkmk allhosts view of a site or a set of hosts, filtered to one host
 * state — the target of clickable HOST state pills/chips on dyngroups, sites
 * and a flow map's groups.
 */
export function buildHostStateViewUrl(
  checkmkUrl: string | null,
  target: { site?: string | null | undefined; hosts?: string[] | null | undefined },
  state: string
): string | null {
  if (!checkmkUrl) {
    return null
  }
  if (!['UP', 'DOWN', 'UNREACHABLE', 'PENDING'].includes(state)) {
    return null
  }
  const params: Record<string, string> = {
    ...FILTERED_VIEW,
    [hostStateOn(state)]: 'on'
  }
  if (target.site) {
    params.site = target.site
    params._active = 'hoststate;site'
  } else if (target.hosts?.length && target.hosts.length <= _MAX_HOST_REGEX_MEMBERS) {
    const alt = target.hosts.map((h) => h.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')
    params.host_regex = `^(${alt})$`
    params._active = 'hoststate;hostregex'
  } else {
    return null
  }
  return buildCheckmkViewUrl(checkmkUrl, 'allhosts', params, { chrome: true })
}

/**
 * Whether *element* is a dynamic group that counts the services its filter
 * matches. A view of the services of its hosts would list services the filter
 * leaves out, so its counts link nowhere. A bundle counts its hosts and their
 * services, whatever objects it names.
 */
export function countsServicesByFilter(element: MapElement): boolean {
  const obj = asBoundObject(element)
  return obj.type === 'dyngroup' && !obj.bundle_kind && obj.object_types === 'service'
}

/**
 * Checkmk view behind a count of *state* of an object's hosts or services, as
 * the hover card and the drawer link it. A dynamic group links through its
 * member hosts, *dyngroupHosts*, unless ``countsServicesByFilter``.
 */
export function buildCountsViewUrl(
  checkmkUrl: string | null,
  element: MapElement,
  kind: 'hosts' | 'services',
  dyngroupHosts: string[] | null,
  state: string
): string | null {
  const obj = asBoundObject(element)
  const build = kind === 'hosts' ? buildHostStateViewUrl : buildServiceStateViewUrl
  if (obj.type === 'dyngroup') {
    return countsServicesByFilter(obj) ? null : build(checkmkUrl, { hosts: dyngroupHosts }, state)
  }
  if (obj.type === 'site') {
    return build(checkmkUrl, { site: obj.host_name }, state)
  }
  if (kind === 'hosts') {
    return null
  }
  if (obj.type === 'host') {
    return buildServiceStateViewUrl(checkmkUrl, { host: obj.host_name }, state)
  }
  if (obj.type === 'hostgroup') {
    return buildServiceStateViewUrl(checkmkUrl, { hostgroup: obj.group_name }, state)
  }
  return null
}

const SERVICE_STATE_VIEW = { view: 'allservices', filter: 'svcstate', box: svcStateOn }
const HOST_STATE_VIEW = { view: 'allhosts', filter: 'hoststate', box: hostStateOn }

/** Which view, and which state filter in it, a folder's count of a state opens. */
const FOLDER_STATE_VIEWS: Record<
  string,
  { view: string; filter: string; box: (state: string) => string } | undefined
> = {
  WARNING: SERVICE_STATE_VIEW,
  CRITICAL: SERVICE_STATE_VIEW,
  UNKNOWN: SERVICE_STATE_VIEW,
  DOWN: HOST_STATE_VIEW,
  UNREACHABLE: HOST_STATE_VIEW
}

/**
 * Checkmk view behind a folder card's count of a state: the services in a
 * service state, or the hosts in a host state, under the folder. "OK" gets no
 * link, as no filter means "no problem anywhere".
 */
export function buildFolderStateViewUrl(
  checkmkUrl: string | null,
  folderPath: string,
  state: string
): string | null {
  const target = FOLDER_STATE_VIEWS[state]
  if (!checkmkUrl || !target) {
    return null
  }
  return buildCheckmkViewUrl(
    checkmkUrl,
    target.view,
    {
      ...FILTERED_VIEW,
      wato_folder: folderPath,
      _active: `${target.filter};wato_folder`,
      [target.box(state)]: 'on'
    },
    { chrome: true }
  )
}
