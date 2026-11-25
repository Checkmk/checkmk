/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { components } from 'cmk-shared-typing/typescript/openapi_internal'
import type {
  DataBackendImpliedChangesAcceptance,
  DataBackendSettings,
  Dictionary
} from 'cmk-shared-typing/typescript/vue_formspec_components'

export const ADDRESS_SEEN_BY_CENTRAL = 'address_seen_by_central'
// A form data key, not a form spec element: it carries the implied changes shown for acceptance
export const IMPLIED_CHANGES_ACCEPTANCE = 'implied_changes_acceptance'

export function editedValue(data: Record<string, unknown>): Record<string, unknown> {
  const { [IMPLIED_CHANGES_ACCEPTANCE]: _acceptance, ...value } = data
  return value
}

// The box after an answer, gone without implied changes. If the box was checked, a line not
// shown before is marked "New" and clears the check; the lines shown before keep their marks.
export function acceptanceAfterAnswer(
  acceptance: DataBackendImpliedChangesAcceptance | undefined,
  { implied_changes: impliedChanges }: components['schemas']['_ImpliedChangesOfEdit']
): DataBackendImpliedChangesAcceptance | undefined {
  if (impliedChanges.length === 0) {
    return undefined
  }
  const accepted = acceptance?.accepted ?? false
  const shownMarks = new Map(
    acceptance?.implied_changes.map((change) => [change.identity, change.new])
  )
  return {
    implied_changes: impliedChanges.map(({ identity, text }) => ({
      identity,
      text,
      new: shownMarks.get(identity) ?? accepted
    })),
    accepted: accepted && impliedChanges.every(({ identity }) => shownMarks.has(identity))
  }
}

export function centrallyLocatedFeatures(
  spec: DataBackendSettings,
  data: Record<string, unknown>
): string[] {
  const locations = (data['features'] ?? {}) as Record<string, unknown>
  return Object.keys(locations).filter((feature) => locations[feature] === spec.central_location)
}

export function locatesAFeatureCentrally(
  spec: DataBackendSettings,
  data: Record<string, unknown>
): boolean {
  return centrallyLocatedFeatures(spec, data).length > 0
}

export function dictionaryOf(
  spec: DataBackendSettings,
  includes: (name: string) => boolean
): Dictionary {
  const { central_location: _centralLocation, ...dictionary } = spec
  return {
    ...dictionary,
    type: 'dictionary',
    elements: spec.elements.filter((element) => includes(element.name))
  }
}
