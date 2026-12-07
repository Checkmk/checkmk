/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import { userEvent } from '@testing-library/user-event'
import { render, screen, waitFor } from '@testing-library/vue'
import { restApiHttp, useMswServer } from 'cmk-ui-library/vitest.msw'
import { HttpResponse } from 'msw'
import { expect, test } from 'vitest'

import ModeUserDeleteApp from '@/mode-user-delete/ModeUserDeleteApp.vue'
import type { DeletedUsers } from '@/mode-user-delete/api'

const DELETE_PATH = '/domain-types/user_config/actions/bulk-delete/invoke'

const PREVIEW_PATH = '/domain-types/user_config/actions/preview-bulk-delete/invoke'

const server = useMswServer(
  restApiHttp.post(PREVIEW_PATH, ({ response }) => response(200).json({ planned: [] }))
)

const ADMIN = { id: 'admin', title: 'admin - Admin' }
const OTHER = { id: 'other', title: 'other - Other' }

const OWNER_CHOICES = [
  { id: 'nobody', owners: [] },
  { id: 'admin', owners: [ADMIN] },
  { id: 'admin_or_other', owners: [ADMIN, OTHER] }
]

const LEAVING = {
  id: 'leaving',
  alias: 'Leaving User',
  published: [{ kind: 'views', kind_title: 'Views', name: 'cpu', title: 'CPU load' }],
  owner_choice: 'admin',
  customer_sites: []
}

const ALSO_LEAVING = {
  id: 'also_leaving',
  alias: 'Also Leaving',
  published: [{ kind: 'views', kind_title: 'Views', name: 'mem', title: 'Memory' }],
  owner_choice: 'admin_or_other',
  customer_sites: []
}

const CUSTOMER_USER = {
  id: 'customer_user',
  alias: 'Customer User',
  customer: 'Acme',
  published: [],
  owner_choice: 'admin',
  customer_sites: ['acme_site']
}

const PROPS = {
  users_without_elements: [],
  owner_choices: OWNER_CHOICES,
  users_url: 'wato.py?mode=users',
  notification_rules_url: 'wato.py?filled_in=inpage_search_form&mode=notifications'
}

async function chooseNewOwner(user: string, owner: string): Promise<void> {
  await userEvent.click(screen.getByRole('combobox', { name: `New owner for ${user}` }))
  await userEvent.click(await screen.findByRole('option', { name: owner }))
}

function recordDeletions(site = 'central'): unknown[] {
  const requests: unknown[] = []
  server.use(
    restApiHttp.post(DELETE_PATH, async ({ request, response }) => {
      const body = await request.json()
      requests.push(body)
      return response(200).json({
        deleted: body.users.map((user) => user.username),
        handed_over: [
          {
            site_id: site,
            owner: 'leaving',
            new_owner: 'admin',
            kind: 'views',
            name: 'cpu',
            new_name: 'cpu_2',
            title: 'CPU load',
            roles_to_check_for_instance_permission: []
          }
        ],
        used_in_notification_rule: [],
        orphaned: []
      })
    })
  )
  return requests
}

test('it summarizes the published elements of each user', () => {
  render(ModeUserDeleteApp, { props: { ...PROPS, users: [LEAVING] } })

  expect(screen.getByText('Views (1)')).toBeInTheDocument()
})

test('it names the customer sites that may hold more elements of a user', () => {
  render(ModeUserDeleteApp, { props: { ...PROPS, users: [CUSTOMER_USER] } })

  expect(screen.getByText('Possibly on these customer sites: acme_site')).toBeInTheDocument()
  expect(
    screen.getByText(/customer_user may have published elements on customer sites/)
  ).toBeInTheDocument()
})

test('after deleting, it names the site of each element with a new ID', async () => {
  recordDeletions('acme_site')
  render(ModeUserDeleteApp, { props: { ...PROPS, users: [CUSTOMER_USER] } })

  await chooseNewOwner('customer_user', 'admin - Admin')
  await userEvent.click(screen.getByRole('button', { name: 'Delete user' }))

  expect(await screen.findByRole('columnheader', { name: 'Site' })).toBeInTheDocument()
  expect(screen.getByRole('cell', { name: 'acme_site' })).toBeInTheDocument()
})

test('it names the ID of each element', async () => {
  render(ModeUserDeleteApp, { props: { ...PROPS, users: [LEAVING] } })

  await userEvent.click(screen.getByText('Show elements'))

  expect(screen.getByText('Views, ID cpu')).toBeInTheDocument()
})

test('deleting hands the elements over to the chosen new owner', async () => {
  const requests = recordDeletions()
  render(ModeUserDeleteApp, {
    props: { ...PROPS, users: [LEAVING], users_without_elements: ['quiet'] }
  })
  expect(screen.getByText('Also deleted, without published elements: 1 user')).toBeInTheDocument()

  await chooseNewOwner('leaving', 'admin - Admin')
  await userEvent.click(screen.getByRole('button', { name: 'Delete 2 users' }))

  expect(await screen.findByText('cpu_2')).toBeInTheDocument()
  expect(requests).toEqual([
    {
      users: [
        { username: 'leaving', new_owner: 'admin' },
        { username: 'quiet', new_owner: null }
      ]
    }
  ])
})

function previewRenamingFor(newOwner: string): void {
  server.use(
    restApiHttp.post(PREVIEW_PATH, async ({ request, response }) => {
      const body = await request.json()
      return response(200).json({
        planned: body.users.map((user) => ({
          site_id: 'central',
          owner: user.username,
          new_owner: user.new_owner ?? '',
          kind: 'views',
          name: 'mem',
          new_name: user.new_owner === newOwner ? 'mem_1' : 'mem',
          title: 'Memory',
          roles_to_check_for_instance_permission: user.new_owner === newOwner ? ['guest'] : []
        }))
      })
    })
  )
}

test('it shows before deleting which elements get a new ID', async () => {
  previewRenamingFor('admin')
  render(ModeUserDeleteApp, {
    props: { ...PROPS, users: [ALSO_LEAVING] }
  })
  await chooseNewOwner('also_leaving', 'admin - Admin')

  expect(await screen.findByText('1 element gets a new ID')).toBeInTheDocument()
  await userEvent.click(screen.getByText('Show elements'))
  expect(screen.getByText('New ID: mem_1')).toBeInTheDocument()
})

test('it names the roles that set the permissions of both IDs differently', async () => {
  previewRenamingFor('admin')
  render(ModeUserDeleteApp, {
    props: { ...PROPS, users: [ALSO_LEAVING] }
  })
  await chooseNewOwner('also_leaving', 'admin - Admin')

  expect(
    await screen.findByText(/check the permissions of these roles for the new IDs: guest\.$/)
  ).toBeInTheDocument()
  await userEvent.click(screen.getByText('Show elements'))
  expect(screen.getByText('Roles to check: guest')).toBeInTheDocument()
})

test('the elements with a new ID follow the chosen new owner', async () => {
  previewRenamingFor('admin')
  render(ModeUserDeleteApp, {
    props: { ...PROPS, users: [ALSO_LEAVING] }
  })
  await chooseNewOwner('also_leaving', 'admin - Admin')
  await screen.findByText('1 element gets a new ID')

  await chooseNewOwner('also_leaving', 'other - Other')

  await waitFor(() => expect(screen.queryByText('1 element gets a new ID')).not.toBeInTheDocument())
})

test('it does not delete before a new owner is chosen for every user', async () => {
  const requests = recordDeletions()
  render(ModeUserDeleteApp, { props: { ...PROPS, users: [LEAVING, ALSO_LEAVING] } })

  await userEvent.click(screen.getByRole('button', { name: 'Delete 2 users' }))

  expect(screen.getAllByText('Select a new owner')).toHaveLength(2)
  expect(screen.getByRole('combobox', { name: 'New owner for leaving' })).toHaveFocus()
  expect(requests).toEqual([])
})

test('the new owner for all users is applied only where it can take over', async () => {
  const requests = recordDeletions()
  render(ModeUserDeleteApp, {
    props: { ...PROPS, users: [LEAVING, ALSO_LEAVING] }
  })

  await userEvent.click(screen.getByRole('combobox', { name: 'New owner for all users' }))
  await userEvent.click(await screen.findByRole('option', { name: 'other - Other' }))
  await userEvent.click(screen.getByRole('button', { name: 'Apply' }))
  expect(
    screen.getByText('Applied to 1 of 2 users. other cannot take over the elements of the others.')
  ).toBeInTheDocument()

  await userEvent.click(screen.getByRole('combobox', { name: 'New owner for all users' }))
  await userEvent.click(await screen.findByRole('option', { name: 'admin - Admin' }))
  await userEvent.click(screen.getByRole('button', { name: 'Apply' }))
  await userEvent.click(screen.getByRole('button', { name: 'Delete 2 users' }))

  await screen.findByText('Deleted 2 users')
  expect(requests).toEqual([
    {
      users: [
        { username: 'leaving', new_owner: 'admin' },
        { username: 'also_leaving', new_owner: 'admin' }
      ]
    }
  ])
})

test('without anyone to take over, it deletes without a new owner', async () => {
  const requests = recordDeletions()
  render(ModeUserDeleteApp, {
    props: {
      ...PROPS,
      users: [{ ...LEAVING, owner_choice: 'nobody' }]
    }
  })

  expect(screen.getByText('Nobody can take over these elements')).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'Delete user' }))

  await screen.findByText('Deleted 1 user')
  expect(requests).toEqual([{ users: [{ username: 'leaving', new_owner: null }] }])
})

function deletingAnswers(answer: Partial<DeletedUsers>): void {
  server.use(
    restApiHttp.post(DELETE_PATH, ({ response }) =>
      response(200).json({
        deleted: ['leaving'],
        handed_over: [],
        used_in_notification_rule: [],
        orphaned: [],
        ...answer
      })
    )
  )
}

test('after deleting, it names the users whose elements are no longer available', async () => {
  deletingAnswers({ orphaned: [{ owner: 'leaving', kind: 'views', name: 'cpu', title: 'CPU' }] })
  render(ModeUserDeleteApp, {
    props: { ...PROPS, users: [{ ...LEAVING, owner_choice: 'nobody' }] }
  })

  await userEvent.click(screen.getByRole('button', { name: 'Delete user' }))

  expect(
    await screen.findByText('The published elements of leaving are no longer available.')
  ).toBeInTheDocument()
})

test('after deleting, it leads to the notification rules that use a deleted user as only specific user', async () => {
  deletingAnswers({ used_in_notification_rule: ['leaving'] })
  const originalLocation = window.location
  Object.defineProperty(window, 'location', {
    configurable: true,
    value: { href: 'http://localhost/site/check_mk/wato.py?mode=delete_users' }
  })
  try {
    render(ModeUserDeleteApp, {
      props: { ...PROPS, users: [{ ...LEAVING, owner_choice: 'nobody' }] }
    })
    await userEvent.click(screen.getByRole('button', { name: 'Delete user' }))

    await userEvent.click(await screen.findByRole('button', { name: 'Show notification rules' }))

    const url = new URL(window.location.href)
    expect(url.searchParams.get('mode')).toBe('notifications')
    expect(url.searchParams.get('search')).toBe('\\b(?:users:|leaving)\\b')
  } finally {
    Object.defineProperty(window, 'location', { configurable: true, value: originalLocation })
  }
})

test('a refused deletion names why instead of the fields', async () => {
  server.use(
    restApiHttp.post(DELETE_PATH, ({ response }) =>
      response.untyped(
        HttpResponse.json(
          {
            title: 'Bad Request',
            status: 400,
            detail: 'These fields have problems: body.users.0.new_owner',
            fields: {
              'body.users.0.new_owner': {
                type: 'value_error',
                loc: ['body', 'users', 0, 'new_owner'],
                msg: "Value error, Username missing: 'admin'"
              }
            }
          },
          { status: 400 }
        )
      )
    )
  )
  render(ModeUserDeleteApp, { props: { ...PROPS, users: [LEAVING] } })
  await chooseNewOwner('leaving', 'admin - Admin')

  await userEvent.click(screen.getByRole('button', { name: 'Delete user' }))

  expect(await screen.findByText("Bad Request: Username missing: 'admin'")).toBeInTheDocument()
})
