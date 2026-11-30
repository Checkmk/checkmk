/**
 * Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import userEvent from '@testing-library/user-event'
import { render, screen } from '@testing-library/vue'
// eslint-disable-next-line no-restricted-imports -- TODO: migrate to @testing-library/vue, see https://checkmk-int.atlassian.net/wiki/x/no9lD
import { flushPromises } from '@vue/test-utils'
import type {
  Dictionary,
  FormSpec,
  String
} from 'cmk-shared-typing/typescript/vue_formspec_components'
import { vi } from 'vitest'

import FormSingleChoiceEditableEditAsync from '@/form/FormEditAsync.vue'
import type { SetDataResult } from '@/form/FormEditAsync.vue'
import { initializeComponentRegistry } from '@/form/private/FormEditDispatcher/dispatch'

initializeComponentRegistry()

test('FormSingleChoiceEditableEditAsync renders form', async () => {
  type Data = Record<string, unknown>

  render(FormSingleChoiceEditableEditAsync<string, Data>, {
    props: {
      objectId: null,
      api: {
        getSchema: async function (): Promise<FormSpec> {
          const dict: Dictionary = {
            type: 'dictionary',
            no_elements_text: 'no elements text',
            additional_static_elements: [],
            title: 'dict title',
            validators: [],
            help: 'dict help',
            elements: [
              {
                name: 'element_ident',
                render_only: false,
                group: null,
                required: false,
                default_value: '',
                parameter_form: {
                  type: 'string',
                  title: 'string title',
                  label: 'string label',
                  help: 'some string help',
                  validators: [],
                  input_hint: null,
                  autocompleter: null,
                  field_size: 'small'
                } as String
              }
            ],
            groups: []
          }
          return dict
        },
        getData: async function (objectId: string | null): Promise<Data> {
          return { element_ident: `some_data ${objectId}` }
        },
        setData: async function (
          _objectId: string | null,
          _data: Data
        ): Promise<SetDataResult<Data>> {
          return { type: 'success', entity: { id: 'some_object_id' } }
        }
      }
    }
  })

  // form is rendered correctly
  const stringInput = await screen.findByRole<HTMLInputElement>('textbox', { name: /string label/ })

  // data of form is visible in form
  expect(stringInput.value).toBe('some_data null')
})

type Data = Record<string, unknown>

async function renderWithPendingSave() {
  let finishSaving: (result: SetDataResult<Data>) => void = () => {}
  const setData = vi.fn(
    () =>
      new Promise<SetDataResult<Data>>((resolve) => {
        finishSaving = resolve
      })
  )

  render(FormSingleChoiceEditableEditAsync<string, Data>, {
    props: {
      objectId: null,
      api: {
        getSchema: async (): Promise<FormSpec> =>
          ({
            type: 'dictionary',
            no_elements_text: '',
            additional_static_elements: [],
            title: '',
            validators: [],
            help: '',
            elements: [],
            groups: []
          }) as Dictionary,
        getData: async (): Promise<Data> => ({}),
        setData
      }
    }
  })
  const saveButton = await screen.findByRole('button', { name: /Save/ })
  return {
    setData,
    saveButton,
    finishSaving: (result: SetDataResult<Data>) => finishSaving(result)
  }
}

test('save button is disabled while saving', async () => {
  const user = userEvent.setup()
  const { setData, saveButton, finishSaving } = await renderWithPendingSave()

  await user.click(saveButton)
  await user.click(saveButton)

  expect(setData).toHaveBeenCalledTimes(1)
  expect(saveButton).toBeDisabled()

  finishSaving({ type: 'success', entity: {} })
  await flushPromises()

  expect(saveButton).toBeEnabled()
})

test('save button can be used again after saving fails validation', async () => {
  const user = userEvent.setup()
  const { setData, saveButton, finishSaving } = await renderWithPendingSave()

  await user.click(saveButton)
  finishSaving({
    type: 'error',
    validationMessages: [{ location: [], message: 'Invalid value', replacement_value: null }]
  })
  await flushPromises()

  expect(saveButton).toBeEnabled()
  await user.click(saveButton)
  expect(setData).toHaveBeenCalledTimes(2)
})

// When fetch is aborted (component unmounted mid-flight), the real fetch() call rejects with a
// DOMException("AbortError") — a thrown exception, not an {error} return value. The try/catch in
// reloadAll catches it, checks signal.aborted, and returns silently so no error surfaces.
test('abort during fetch is silently suppressed on unmount', async () => {
  type Data = Record<string, unknown>
  const errorHandler = vi.fn()

  const { unmount } = render(FormSingleChoiceEditableEditAsync<string, Data>, {
    global: { config: { errorHandler } },
    props: {
      objectId: null,
      api: {
        getSchema: (_signal?: AbortSignal): Promise<FormSpec> =>
          new Promise((_, reject) => {
            _signal?.addEventListener('abort', () =>
              reject(new DOMException('The user aborted a request.', 'AbortError'))
            )
          }),
        getData: (_objectId: string | null, _signal?: AbortSignal): Promise<Data> =>
          new Promise((_, reject) => {
            _signal?.addEventListener('abort', () =>
              reject(new DOMException('The user aborted a request.', 'AbortError'))
            )
          }),
        setData: async (): Promise<SetDataResult<Data>> => ({ type: 'success', entity: {} })
      }
    }
  })

  unmount() // triggers abortController.abort() via onUnmounted
  await flushPromises()

  expect(errorHandler).not.toHaveBeenCalled()
})

// Non-abort errors (e.g. network failures, server errors) must still propagate so they are
// visible to the user — the catch block only swallows AbortErrors.
test('non-abort error from fetch is propagated', async () => {
  type Data = Record<string, unknown>
  const errorHandler = vi.fn()
  const networkError = new Error('network failure')

  render(FormSingleChoiceEditableEditAsync<string, Data>, {
    global: { config: { errorHandler } },
    props: {
      objectId: null,
      api: {
        getSchema: async (): Promise<FormSpec> => {
          throw networkError
        },
        getData: async (): Promise<Data> => ({}),
        setData: async (): Promise<SetDataResult<Data>> => ({ type: 'success', entity: {} })
      }
    }
  })

  await flushPromises()

  expect(errorHandler).toHaveBeenCalledWith(networkError, expect.anything(), expect.anything())
})
