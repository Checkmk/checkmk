/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { untranslated } from 'cmk-ui-library/lib/i18n'
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'

import type { TranslateFn } from '@/maps/utils/dropdownOptions'
import type { FilterRefusal } from '@/maps/utils/formValidation'

type FilteredObjects = 'host' | 'service'

// A line that works as written: the hosts table names a host ``name``.
function example(objects: FilteredObjects): string {
  return objects === 'service' ? 'Filter: description ~ ^CPU' : 'Filter: name ~ ^web'
}

/** The same words wherever a Livestatus filter is set. */
export function filterPlaceholder(
  _t: TranslateFn,
  isGrid: boolean,
  objects: FilteredObjects
): TranslatedString {
  if (!isGrid) {
    return untranslated(example(objects))
  }
  return objects === 'service' ? _t('Empty: all services') : _t('Empty: all hosts')
}

export function filterHelp(_t: TranslateFn, objects: FilteredObjects): TranslatedString {
  return _t('One %{filter} line per condition, for example %{example}.', {
    filter: 'Filter:',
    example: example(objects)
  })
}

// The lines the server takes (``normalize_object_filter``); it checks the rest.
const FILTER_LINE = /^(Filter|And|Or|Negate):/
// Where Python's ``splitlines()`` breaks a line, as the server does.
const LINE_BREAK = /\r\n|[\n\r\v\f\u0085\u2028\u2029]/

function filterLines(filter: string): string[] {
  return filter
    .replaceAll('\\n', '\n')
    .split(LINE_BREAK)
    .map((line) => line.trim())
    .filter((line) => line !== '')
}

/** Whether every line of a filter is one Livestatus takes, NagVis' ``\\n`` included. */
export function isFilterWellFormed(filter: string): boolean {
  return filterLines(filter).every((line) => FILTER_LINE.test(line))
}

// What the server further asks of a line: an argument, a number for And: and Or:.
const COMPLETE_LINE = /^(Filter:\s*\S|(And|Or):\s*[0-9]+$|Negate:)/

/** Whether the server takes every line of a filter, so it is no longer being typed. */
export function isFilterComplete(filter: string): boolean {
  return filterLines(filter).every((line) => COMPLETE_LINE.test(line))
}

/** Whether a filter has a line at all, which a dynamic group needs. */
export function hasFilterLines(filter: string): boolean {
  return filterLines(filter).length > 0
}

/**
 * What to say at a filter the server would refuse for its lines, and what it
 * did refuse it for while the field still holds the filter it refused.
 */
export function filterProblems(
  _t: TranslateFn,
  filter: string,
  refusal: FilterRefusal | null = null
): TranslatedString[] {
  const problems = isFilterWellFormed(filter)
    ? []
    : [
        _t('Start each line with %{headers}.', {
          headers: '"Filter:", "And:", "Or:" or "Negate:"'
        })
      ]
  return refusal?.filter === filter ? [...problems, untranslated(refusal.message)] : problems
}
