/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { userEvent } from '@testing-library/user-event'
import { render, screen } from '@testing-library/vue'
import { expect, test } from 'vitest'

import type { TemplateAttribute } from '@/mode-custom-services/definition'
import TemplateAttributePicker from '@/mode-custom-services/steps/TemplateAttributePicker.vue'

const ATTRIBUTES: TemplateAttribute[] = [
  { kind: 'data_point', key: 'http.route' },
  { kind: 'resource', key: 'service.name' },
  { kind: 'resource', key: 'k8s.pod.name' }
]

function renderPicker(attributes: TemplateAttribute[] = ATTRIBUTES, truncated = false) {
  return render(TemplateAttributePicker, { props: { attributes, truncated } })
}

function kindTitles(): string[] {
  return ['Resource', 'Scope', 'Data point'].filter(
    (title) => screen.queryByRole('button', { name: new RegExp(`^${title}`) }) !== null
  )
}

test('groups the attributes by kind, leaving out kinds without any', () => {
  renderPicker()

  expect(kindTitles()).toEqual(['Resource', 'Data point'])
})

test('collapsing a kind hides its attributes', async () => {
  renderPicker()

  await userEvent.click(screen.getByRole('button', { name: /^Resource/ }))

  expect(screen.getByRole('button', { name: '+ service.name', hidden: true })).not.toBeVisible()
  expect(screen.getByRole('button', { name: '+ http.route' })).toBeVisible()
})

test('searching keeps the attributes whose key contains the query', async () => {
  renderPicker()

  await userEvent.type(screen.getByRole('searchbox'), 'POD')

  expect(screen.getByRole('button', { name: '+ k8s.pod.name' })).toBeTruthy()
  expect(screen.queryByRole('button', { name: '+ service.name' })).toBeNull()
  expect(kindTitles()).toEqual(['Resource'])
})

test('says so when no attribute matches the search', async () => {
  renderPicker()

  await userEvent.type(screen.getByRole('searchbox'), 'nothing')

  expect(screen.getByText('No matching attributes.')).toBeTruthy()
})

test('says that only the listed attributes were searched when they were cut short', async () => {
  renderPicker(ATTRIBUTES, true)

  await userEvent.type(screen.getByRole('searchbox'), 'nothing')

  expect(screen.getByText('No matching attributes among the listed ones.')).toBeTruthy()
})

test('searching opens collapsed kinds again', async () => {
  renderPicker()
  await userEvent.click(screen.getByRole('button', { name: /^Resource/ }))

  await userEvent.type(screen.getByRole('searchbox'), 'pod')

  expect(screen.getByRole('button', { name: '+ k8s.pod.name' })).toBeVisible()
})

test('clicking an attribute hands on its placeholder', async () => {
  const { emitted } = renderPicker()

  await userEvent.click(screen.getByRole('button', { name: '+ service.name' }))

  expect(emitted('insert')).toEqual([['$RESOURCE_ATTR.service.name$']])
})

test('tells that only the first attributes are listed when they were cut short', () => {
  renderPicker(ATTRIBUTES, true)

  expect(screen.getByText('Only the first attributes of each kind are listed.')).toBeTruthy()
})
