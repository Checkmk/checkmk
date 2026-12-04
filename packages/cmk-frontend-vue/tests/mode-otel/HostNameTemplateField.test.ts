/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { fireEvent, render, screen, within } from '@testing-library/vue'
import { restApiHttp, useMswServer } from 'cmk-ui-library/vitest.msw'
import { HttpResponse } from 'msw'
import { defineComponent, h, ref } from 'vue'

import HostNameTemplateField from '@/mode-otel/otel-configuration-steps/HostNameTemplateField.vue'

import {
  VALIDATE_HOST_NAME_TEMPLATE_URL,
  hostNameTemplateRefusal
} from './hostNameTemplateResponses'

const server = useMswServer()

function serveVerdict(verdict: 'valid' | { refusal: string } | 'forbidden' | 'failure'): void {
  server.use(
    restApiHttp.post(VALIDATE_HOST_NAME_TEMPLATE_URL, ({ response }) => {
      if (verdict === 'valid') {
        return response(204).empty()
      }
      if (verdict === 'failure') {
        return response.untyped(new HttpResponse(null, { status: 500 }))
      }
      if (verdict === 'forbidden') {
        return response.untyped(
          HttpResponse.json(
            {
              status: 403,
              title: 'Forbidden',
              detail: 'We are sorry, but you lack the permission for this operation.'
            },
            { status: 403 }
          )
        )
      }
      return response.untyped(hostNameTemplateRefusal(verdict.refusal))
    })
  )
}

/** Renders the field with the given template and returns its validate(). */
function renderField(template: string): () => Promise<boolean> {
  const field = ref<InstanceType<typeof HostNameTemplateField> | null>(null)
  const model = ref(template)
  render(
    defineComponent({
      setup: () => () =>
        h(HostNameTemplateField, {
          ref: field,
          modelValue: model.value,
          'onUpdate:modelValue': (value: string) => (model.value = value)
        })
    })
  )
  return () => field.value!.validate()
}

test('sets the template apart under its own heading', () => {
  renderField('$RESOURCE_ATTR.service.name$')

  expect(screen.getByRole('heading', { name: 'Host names' })).toBeInTheDocument()
  expect(
    within(screen.getByRole('group', { name: 'Host names' })).getByRole('textbox', {
      name: /Host name template/
    })
  ).toBeInTheDocument()
})

test('accepts a template the backend accepts', async () => {
  serveVerdict('valid')
  const validate = renderField('$RESOURCE_ATTR.service.name$')

  expect(await validate()).toBe(true)
})

test('shows why the backend refuses the template', async () => {
  serveVerdict({ refusal: 'The host name template must reference at least one attribute.' })
  const validate = renderField('my-host')

  expect(await validate()).toBe(false)
  expect(
    await screen.findByText('The host name template must reference at least one attribute.')
  ).toBeInTheDocument()
})

test('refuses an empty template without asking the backend', async () => {
  serveVerdict({ refusal: 'The backend refuses it.' })
  const validate = renderField('')

  expect(await validate()).toBe(false)
  expect(await screen.findByText(/Enter a host name template/)).toBeInTheDocument()
  expect(screen.queryByText('The backend refuses it.')).not.toBeInTheDocument()
})

test('does not accept the template when the backend fails to answer', async () => {
  serveVerdict('failure')
  const validate = renderField('$RESOURCE_ATTR.service.name$')

  expect(await validate()).toBe(false)
  expect(
    await screen.findByText('Failed to validate the host name template. Please try again.')
  ).toBeInTheDocument()
})

test('says why the backend refuses to check the template', async () => {
  serveVerdict('forbidden')
  const validate = renderField('$RESOURCE_ATTR.service.name$')

  expect(await validate()).toBe(false)
  expect(await screen.findByText(/you lack the permission for this operation/)).toBeInTheDocument()
})

test('drops the refusal once the template is edited', async () => {
  serveVerdict({ refusal: 'The host name template must reference at least one attribute.' })
  const validate = renderField('my-host')
  await validate()
  await screen.findByText('The host name template must reference at least one attribute.')

  await fireEvent.update(screen.getByRole('textbox'), 'my-host_$RESOURCE_ATTR.service.name$')

  expect(
    screen.queryByText('The host name template must reference at least one attribute.')
  ).not.toBeInTheDocument()
})

test('checks the template as edited while it was being checked', async () => {
  let answer: () => void = () => {}
  const answered = new Promise<void>((resolve) => {
    answer = resolve
  })
  server.use(
    restApiHttp.post(VALIDATE_HOST_NAME_TEMPLATE_URL, async ({ request, response }) => {
      await answered
      const { host_name_template: template } = await request.json()
      return template === 'my-host'
        ? response.untyped(
            hostNameTemplateRefusal('The host name template must reference at least one attribute.')
          )
        : response(204).empty()
    })
  )
  const validate = renderField('my-host')

  const verdict = validate()
  await fireEvent.update(screen.getByRole('textbox'), 'my-host_$RESOURCE_ATTR.service.name$')
  answer()

  expect(await verdict).toBe(true)
  expect(
    screen.queryByText('The host name template must reference at least one attribute.')
  ).not.toBeInTheDocument()
})
