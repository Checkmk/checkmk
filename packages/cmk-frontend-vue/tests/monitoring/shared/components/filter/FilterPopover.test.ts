/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { render, screen } from '@testing-library/vue'
import { defineComponent, h, nextTick, ref } from 'vue'

import FilterDropdownTrigger from '@/monitoring/shared/components/filter/FilterDropdownTrigger.vue'
import FilterPopover from '@/monitoring/shared/components/filter/FilterPopover.vue'

interface Names {
  first: string
  second: string
}

type Update = (value: Names | undefined) => void

interface Options {
  arrowNavigation?: boolean
  beforeApply?: () => boolean
  invalidWhen?: string
}

function renderPopover(options: Options = {}) {
  const model = ref<Names | undefined>(undefined)
  const openChanges: boolean[] = []

  function field(
    name: keyof Names,
    draft: Names | undefined,
    update: Update,
    setValid: (valid: boolean) => void
  ) {
    return h('input', {
      'aria-label': name,
      value: draft?.[name] ?? '',
      onInput: (event: Event) => {
        const value = (event.target as HTMLInputElement).value
        update({ first: '', second: '', ...draft, [name]: value })
        setValid(value !== options.invalidWhen)
      }
    })
  }

  const wrapper = defineComponent({
    setup() {
      return () =>
        h(
          FilterPopover<Names>,
          {
            label: 'Names',
            clearLabel: 'Clear',
            heading: 'Filter',
            anchor: null,
            sortable: false,
            extendsSortOf: [],
            arrowNavigation: options.arrowNavigation ?? true,
            beforeApply: options.beforeApply ?? (() => true),
            modelValue: model.value,
            'onUpdate:modelValue': (value: Names | undefined) => {
              model.value = value
            },
            onOpenChange: (open: boolean) => openChanges.push(open)
          },
          {
            trigger: ({
              toggle,
              isOpen,
              isActive,
              panelId
            }: {
              toggle: () => void
              isOpen: boolean
              isActive: boolean
              panelId: string
            }) =>
              h(FilterDropdownTrigger, {
                label: isActive ? 'Filter names (active)' : 'Filter names',
                isOpen,
                isActive,
                panelId,
                onToggle: toggle
              }),
            default: ({
              draft,
              update,
              setValid
            }: {
              draft: Names | undefined
              update: Update
              setValid: (valid: boolean) => void
            }) => [
              field('first', draft, update, setValid),
              field('second', draft, update, setValid)
            ]
          }
        )
    }
  })
  return { model, openChanges, ...render(wrapper) }
}

test('Apply commits what the content drafted', async () => {
  const user = userEvent.setup()
  const { model } = renderPopover()

  await user.click(screen.getByRole('button', { name: 'Filter names' }))
  await user.type(screen.getByRole('textbox', { name: 'first' }), 'web')
  await user.click(screen.getByRole('button', { name: 'Apply' }))

  expect(model.value).toEqual({ first: 'web', second: '' })
  expect(screen.getByRole('button', { name: 'Filter names (active)' })).toBeInTheDocument()
})

test('Cancel discards what the content drafted', async () => {
  const user = userEvent.setup()
  const { model } = renderPopover()

  await user.click(screen.getByRole('button', { name: 'Filter names' }))
  await user.type(screen.getByRole('textbox', { name: 'first' }), 'web')
  await user.click(screen.getByRole('button', { name: 'Cancel' }))

  expect(model.value).toBeUndefined()
  expect(screen.getByRole('button', { name: 'Filter names' })).toBeInTheDocument()
})

test('Clear empties the content', async () => {
  const user = userEvent.setup()
  renderPopover()

  await user.click(screen.getByRole('button', { name: 'Filter names' }))
  await user.type(screen.getByRole('textbox', { name: 'first' }), 'web')
  await user.click(screen.getByRole('button', { name: 'Clear' }))
  await nextTick()

  expect(screen.getByRole('textbox', { name: 'first' })).toHaveValue('')
})

test('content that reports itself invalid cannot be applied', async () => {
  const user = userEvent.setup()
  renderPopover({ invalidWhen: 'x' })

  await user.click(screen.getByRole('button', { name: 'Filter names' }))
  await user.type(screen.getByRole('textbox', { name: 'first' }), 'x')

  expect(screen.getByRole('button', { name: 'Apply' })).toBeDisabled()
})

test('a refusal before Apply keeps the panel open and the model as it was', async () => {
  const user = userEvent.setup()
  const { model } = renderPopover({ beforeApply: () => false })

  await user.click(screen.getByRole('button', { name: 'Filter names' }))
  await user.type(screen.getByRole('textbox', { name: 'first' }), 'web')
  await user.click(screen.getByRole('button', { name: 'Apply' }))

  expect(model.value).toBeUndefined()
  expect(screen.getByRole('textbox', { name: 'first' })).toBeInTheDocument()
})

test('the arrow keys stay in content that keeps them', async () => {
  const user = userEvent.setup()
  renderPopover({ arrowNavigation: false })

  await user.click(screen.getByRole('button', { name: 'Filter names' }))
  await user.click(screen.getByRole('textbox', { name: 'first' }))
  await user.keyboard('{ArrowDown}')

  expect(screen.getByRole('textbox', { name: 'first' })).toHaveFocus()
})

test('the arrow keys move between the rows of other content', async () => {
  const user = userEvent.setup()
  renderPopover()

  await user.click(screen.getByRole('button', { name: 'Filter names' }))
  await user.click(screen.getByRole('textbox', { name: 'first' }))
  await user.keyboard('{ArrowDown}')

  expect(screen.getByRole('textbox', { name: 'second' })).toHaveFocus()
})

test('opening and closing the panel are reported', async () => {
  const user = userEvent.setup()
  const { openChanges } = renderPopover()

  await user.click(screen.getByRole('button', { name: 'Filter names' }))
  await user.click(screen.getByRole('button', { name: 'Cancel' }))

  expect(openChanges).toEqual([true, false])
})
