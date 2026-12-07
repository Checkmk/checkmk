<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import type {
  NewOwner,
  UserDelete,
  UserToDelete
} from 'cmk-shared-typing/typescript/mode_user_delete'
import CmkAlert from 'cmk-ui-library/components/CmkAlert.vue'
import CmkButton from 'cmk-ui-library/components/CmkButton'
import CmkCollapsible, { CmkCollapsibleTitle } from 'cmk-ui-library/components/CmkCollapsible'
import CmkDropdown from 'cmk-ui-library/components/CmkDropdown'
import CmkHelpText from 'cmk-ui-library/components/CmkHelpText.vue'
import CmkLabel from 'cmk-ui-library/components/CmkLabel.vue'
import type { Suggestions } from 'cmk-ui-library/components/CmkSuggestions'
import CmkHeading from 'cmk-ui-library/components/typography/CmkHeading.vue'
import CmkParagraph from 'cmk-ui-library/components/typography/CmkParagraph.vue'
import CmkInlineValidation from 'cmk-ui-library/components/user-input/CmkInlineValidation.vue'
import usei18n, { untranslated } from 'cmk-ui-library/lib/i18n'
import { computed, nextTick, ref, watch } from 'vue'

import {
  type DeletedUsers,
  type HandedOverElement,
  type UserToDelete as UserToDeleteRequest,
  deleteUsers,
  errorMessageOf,
  previewDelete
} from './api'

const { _t, _tn } = usei18n()

const props = defineProps<UserDelete>()

// User IDs are never empty, so the empty name can stand for "nobody".
const NOBODY = ''
const SHOWN_LOST_USERS = 10

const ownersByChoice = new Map(props.owner_choices.map((choice) => [choice.id, choice.owners]))

function ownersOf(user: UserToDelete): NewOwner[] {
  return ownersByChoice.get(user.owner_choice) ?? []
}

const newOwners = ref<Record<string, string | null>>(
  Object.fromEntries(
    props.users.map((user) => [user.id, ownersOf(user).length === 0 ? NOBODY : null])
  )
)
const newOwnerForAll = ref<string | null>(null)
const appliedFeedback = ref<string | null>(null)
const openItems = ref<Record<string, boolean>>({})
const withoutElementsOpen = ref(false)
const showValidation = ref(false)
const deleting = ref(false)
const error = ref<string | null>(null)
const result = ref<DeletedUsers | null>(null)
const plannedRenames = ref<HandedOverElement[]>([])
const previewError = ref<string | null>(null)

const nobodyOption = computed(() => ({
  name: NOBODY,
  title: _t('Nobody (elements are no longer available)')
}))

function suggestionsOf(owners: NewOwner[]): Suggestions {
  return {
    type: 'filtered',
    suggestions: [
      ...owners.map((owner) => ({ name: owner.id, title: untranslated(owner.title) })),
      nobodyOption.value
    ]
  }
}

// One options list per choice, shared by all rows: rows can be many, choices are few.
const optionsByChoice = computed(
  () => new Map(props.owner_choices.map((choice) => [choice.id, suggestionsOf(choice.owners)]))
)

function optionsOf(user: UserToDelete): Suggestions {
  return optionsByChoice.value.get(user.owner_choice) ?? suggestionsOf([])
}

const ownerForAllOptions = computed<Suggestions>(() => {
  const owners = new Map<string, NewOwner>()
  for (const choice of props.owner_choices) {
    for (const owner of choice.owners) {
      owners.set(owner.id, owner)
    }
  }
  return suggestionsOf([...owners.values()].sort((a, b) => a.id.localeCompare(b.id)))
})

const showCustomer = computed(() => props.users.some((user) => user.customer))
const withCustomerSites = computed(() => props.users.some((user) => user.customer_sites.length))
const undecided = computed(() => props.users.filter((user) => newOwners.value[user.id] === null))
const lostUsers = computed(() => props.users.filter((user) => newOwners.value[user.id] === NOBODY))
const lostHere = computed(() =>
  lostUsers.value.filter((user) => user.published.length > 0).map((user) => user.id)
)
const lostOnCustomerSites = computed(() =>
  lostUsers.value.filter((user) => user.customer_sites.length > 0).map((user) => user.id)
)
const allUserIds = computed(() => [
  ...props.users.map((user) => user.id),
  ...props.users_without_elements
])
const singleUserText = computed(() => {
  const single = props.users[0]
  if (allUserIds.value.length !== 1 || !single) {
    return null
  }
  return single.published.length === 0
    ? _t(
        '%{user} may have published elements on customer sites that are available to other users. Choose a new owner to keep them available. Private elements are not handed over.',
        { user: single.id }
      )
    : _t(
        '%{user} has published elements that are available to other users. Choose a new owner to keep them available. Private elements are not handed over.',
        { user: single.id }
      )
})
const renamed = computed(
  () => result.value?.handed_over.filter((item) => item.name !== item.new_name) ?? []
)
const dashboardsHandedOver = computed(
  () => result.value?.handed_over.some((item) => item.kind === 'dashboards') ?? false
)
const orphanedOwners = computed(() => [
  ...new Set([...(result.value?.orphaned.map((item) => item.owner) ?? []), ...lostHere.value])
])

function itemKey(owner: string, kind: string, name: string): string {
  return JSON.stringify([owner, kind, name])
}

const rows = computed(() => {
  const renames = new Map(
    plannedRenames.value.map((item) => [itemKey(item.owner, item.kind, item.name), item])
  )
  return props.users.map((user) => {
    const items = user.published.map((item) => ({
      item,
      rename: renames.get(itemKey(user.id, item.kind, item.name))
    }))
    return { user, items, renamedCount: items.filter((entry) => entry.rename).length }
  })
})

function rolesToCheckForInstancePermissions(items: HandedOverElement[]): string[] {
  return [...new Set(items.flatMap((item) => item.roles_to_check_for_instance_permission))].sort()
}

const plannedRolesToCheck = computed(() => rolesToCheckForInstancePermissions(plannedRenames.value))
const rolesToCheck = computed(() => rolesToCheckForInstancePermissions(renamed.value))

const previewRequest = computed<UserToDeleteRequest[]>(() =>
  props.users.flatMap((user) => {
    const newOwner = newOwners.value[user.id]
    return newOwner ? [{ username: user.id, new_owner: newOwner }] : []
  })
)

let latestPreview = 0

async function previewRenames(): Promise<void> {
  const users = previewRequest.value
  const preview = ++latestPreview
  plannedRenames.value = []
  previewError.value = null
  if (users.length === 0) {
    return
  }
  try {
    const planned = await previewDelete(users)
    if (preview === latestPreview) {
      plannedRenames.value = planned.filter((item) => item.name !== item.new_name)
    }
  } catch (e) {
    if (preview === latestPreview) {
      previewError.value = errorMessageOf(e)
    }
  }
}

watch(() => JSON.stringify(previewRequest.value), previewRenames, { immediate: true })

function elementSummary(user: UserToDelete): string {
  const counts = new Map<string, number>()
  for (const item of user.published) {
    counts.set(item.kind_title, (counts.get(item.kind_title) ?? 0) + 1)
  }
  return [...counts].map(([kind, count]) => _t('%{kind} (%{count})', { kind, count })).join(', ')
}

function lostUsersText(ids: string[]): string {
  const shown = ids.slice(0, SHOWN_LOST_USERS).join(', ')
  return ids.length > SHOWN_LOST_USERS ? `${shown}, …` : shown
}

function applyToAll(): void {
  const owner = newOwnerForAll.value
  if (owner === null) {
    return
  }
  const selectable = props.users.filter((user) => ownersOf(user).length > 0)
  const applicable = selectable.filter(
    (user) => owner === NOBODY || ownersOf(user).some((candidate) => candidate.id === owner)
  )
  for (const user of applicable) {
    newOwners.value[user.id] = owner
  }
  const n = applicable.length
  const total = selectable.length
  if (n === 0) {
    appliedFeedback.value = _tn(
      '%{owner} cannot take over the elements of this user.',
      '%{owner} cannot take over the elements of these users.',
      total,
      { owner }
    )
  } else if (n === total) {
    appliedFeedback.value = _tn('Applied to %{n} user.', 'Applied to %{n} users.', n, { n })
  } else {
    appliedFeedback.value = _t(
      'Applied to %{n} of %{total} users. %{owner} cannot take over the elements of the others.',
      { n, total, owner }
    )
  }
}

function rowId(userId: string): string {
  return `mode-user-delete-app__row-${userId}`
}

async function showMissingInput(id: string): Promise<void> {
  showValidation.value = true
  await nextTick()
  const target = document.getElementById(id)
  target?.scrollIntoView({ block: 'center' })
  target?.querySelector<HTMLElement>('[role="combobox"]')?.focus({ preventScroll: true })
}

async function confirmDelete(): Promise<void> {
  const first = undecided.value[0]
  if (first) {
    await showMissingInput(rowId(first.id))
    return
  }
  deleting.value = true
  error.value = null
  try {
    result.value = await deleteUsers(
      allUserIds.value.map((username) => ({
        username,
        new_owner: newOwners.value[username] || null
      }))
    )
  } catch (e) {
    error.value = errorMessageOf(e)
  } finally {
    deleting.value = false
  }
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

function showNotificationRules(): void {
  const url = new URL(props.notification_rules_url, window.location.href)
  const users = (result.value?.used_in_notification_rule ?? []).map(escapeRegExp)
  // The same search as after deleting a single user on the users page
  url.searchParams.set('search', `\\b(?:users:|${users.join('|')})\\b`)
  window.location.href = url.toString()
}

function backToUsers(): void {
  window.location.href = props.users_url
}
</script>

<template>
  <div class="mode-user-delete-app">
    <template v-if="result">
      <CmkAlert
        variant="success"
        :heading="
          _tn('Deleted %{n} user', 'Deleted %{n} users', result.deleted.length, {
            n: result.deleted.length
          })
        "
        :text="
          result.handed_over.length > 0
            ? _tn(
                '%{n} published element was handed over.',
                '%{n} published elements were handed over.',
                result.handed_over.length,
                { n: result.handed_over.length }
              )
            : _t('No published elements were handed over.')
        "
      />
      <CmkAlert
        v-if="orphanedOwners.length > 0"
        variant="warning"
        :text="
          _tn(
            'The published elements of %{users} are no longer available.',
            'The published elements of these users are no longer available: %{users}.',
            orphanedOwners.length,
            { users: orphanedOwners.join(', ') }
          )
        "
      />
      <CmkAlert
        v-if="lostOnCustomerSites.length > 0"
        variant="warning"
        :text="
          _t('Published elements on customer sites, if any, are no longer available: %{users}.', {
            users: lostOnCustomerSites.join(', ')
          })
        "
      />
      <template v-if="renamed.length > 0">
        <CmkHeading type="h3">{{ _t('Elements with a new ID') }}</CmkHeading>
        <CmkParagraph>
          {{
            _t(
              'These elements got a new ID because the ID was already used by the new owner, a built-in element or a published element of another user. Links and dashboards that use the previous ID now show that other element.'
            )
          }}
        </CmkParagraph>
        <CmkAlert
          v-if="rolesToCheck.length > 0"
          variant="warning"
          :text="
            _t('Check the permissions of these roles for the new IDs: %{roles}.', {
              roles: rolesToCheck.join(', ')
            })
          "
        />
        <table class="mode-user-delete-app__table">
          <thead>
            <tr>
              <th>{{ _t('Element') }}</th>
              <th>{{ _t('Previous ID') }}</th>
              <th>{{ _t('New ID') }}</th>
              <th>{{ _t('New owner') }}</th>
              <th v-if="withCustomerSites">{{ _t('Site') }}</th>
              <th v-if="rolesToCheck.length > 0">{{ _t('Roles to check') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="item in renamed"
              :key="`${item.site_id}/${item.owner}/${item.kind}/${item.name}`"
            >
              <td>{{ item.title }}</td>
              <td>{{ item.name }}</td>
              <td>{{ item.new_name }}</td>
              <td>{{ item.new_owner }}</td>
              <td v-if="withCustomerSites">{{ item.site_id }}</td>
              <td v-if="rolesToCheck.length > 0">
                {{ item.roles_to_check_for_instance_permission.join(', ') }}
              </td>
            </tr>
          </tbody>
        </table>
      </template>
      <CmkAlert
        v-if="dashboardsHandedOver"
        variant="info"
        :text="
          _t(
            'Shared links to handed-over dashboards no longer work. The new owner can share these dashboards again.'
          )
        "
      />
      <CmkAlert
        v-if="result.used_in_notification_rule.length > 0"
        variant="warning"
        :main-button="{ title: _t('Show notification rules'), onclick: showNotificationRules }"
        :text="
          _tn(
            'The deleted user %{users} is used as only specific user by notification rules. Please adjust the affected notification rules.',
            'The deleted users %{users} are used as only specific user by notification rules. Please adjust the affected notification rules.',
            result.used_in_notification_rule.length,
            { users: result.used_in_notification_rule.join(', ') }
          )
        "
      />
      <div class="mode-user-delete-app__actions">
        <CmkButton variant="primary" @click="backToUsers">{{ _t('Back to users') }}</CmkButton>
      </div>
    </template>

    <template v-else>
      <CmkParagraph v-if="singleUserText">{{ singleUserText }}</CmkParagraph>
      <CmkParagraph v-else>
        {{
          _t(
            'Some of these users have published elements that are available to other users. Choose a new owner for each user to keep them available. Private elements are not handed over.'
          )
        }}
      </CmkParagraph>

      <CmkParagraph v-if="withCustomerSites">
        {{
          _t(
            'Published elements on customer sites are handed over on these sites when you delete the users. The result shows which of them get a new ID.'
          )
        }}
      </CmkParagraph>

      <CmkAlert
        v-if="plannedRenames.length > 0"
        variant="warning"
        :text="
          plannedRolesToCheck.length > 0
            ? _t(
                'Some elements get a new ID because the ID is already used by the new owner, a built-in element or a published element of another user. Links and dashboards that use the previous ID then show that other element. After deleting, check the permissions of these roles for the new IDs: %{roles}.',
                { roles: plannedRolesToCheck.join(', ') }
              )
            : _t(
                'Some elements get a new ID because the ID is already used by the new owner, a built-in element or a published element of another user. Links and dashboards that use the previous ID then show that other element.'
              )
        "
      />
      <CmkAlert
        v-if="previewError"
        variant="warning"
        :text="_t('Could not determine the new IDs: %{error}', { error: previewError })"
      />
      <CmkAlert
        v-if="lostHere.length > 0"
        variant="warning"
        size="small"
        :text="
          _tn(
            'The published elements of %{users} will no longer be available.',
            'The published elements of these users will no longer be available: %{users}.',
            lostHere.length,
            { users: lostUsersText(lostHere) }
          )
        "
      />
      <CmkAlert
        v-if="lostOnCustomerSites.length > 0"
        variant="warning"
        size="small"
        :text="
          _t(
            'Published elements on customer sites, if any, will no longer be available: %{users}.',
            { users: lostUsersText(lostOnCustomerSites) }
          )
        "
      />
      <CmkAlert v-if="error" variant="error" :text="untranslated(error)" />

      <div class="mode-user-delete-app__actions">
        <CmkButton variant="danger" :running="deleting" @click="confirmDelete">{{
          allUserIds.length === 1
            ? _t('Delete user')
            : _t('Delete %{n} users', { n: allUserIds.length })
        }}</CmkButton>
        <CmkButton variant="secondary" @click="backToUsers">{{ _t('Cancel') }}</CmkButton>
      </div>

      <div v-if="props.users.length > 1" class="mode-user-delete-app__for-all">
        <CmkLabel>{{ _t('New owner for all users') }}</CmkLabel>
        <div class="mode-user-delete-app__for-all-input">
          <CmkDropdown
            v-model="newOwnerForAll"
            :options="ownerForAllOptions"
            :label="_t('New owner for all users')"
            :input-hint="_t('Select user')"
            :no-results-hint="_t('No matching user')"
          />
          <CmkButton variant="secondary" :disabled="newOwnerForAll === null" @click="applyToAll">{{
            _t('Apply')
          }}</CmkButton>
        </div>
        <CmkParagraph v-if="appliedFeedback">{{ appliedFeedback }}</CmkParagraph>
      </div>

      <table class="mode-user-delete-app__table">
        <thead>
          <tr>
            <th>{{ _t('User') }}</th>
            <th v-if="showCustomer">{{ _t('Customer') }}</th>
            <th>{{ _t('Published elements') }}</th>
            <th>{{ _t('New owner') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="{ user, items, renamedCount } in rows" :id="rowId(user.id)" :key="user.id">
            <td>
              <div class="mode-user-delete-app__user-id">{{ user.id }}</div>
              <div class="mode-user-delete-app__dimmed">{{ user.alias }}</div>
            </td>
            <td v-if="showCustomer">{{ user.customer }}</td>
            <td>
              <div>{{ elementSummary(user) }}</div>
              <div v-if="user.customer_sites.length > 0">
                {{
                  user.published.length > 0
                    ? _t('Possibly more on these customer sites: %{sites}', {
                        sites: user.customer_sites.join(', ')
                      })
                    : _t('Possibly on these customer sites: %{sites}', {
                        sites: user.customer_sites.join(', ')
                      })
                }}
              </div>
              <div v-if="renamedCount > 0">
                {{
                  _tn('%{n} element gets a new ID', '%{n} elements get a new ID', renamedCount, {
                    n: renamedCount
                  })
                }}
              </div>
              <CmkCollapsibleTitle
                v-if="items.length > 0"
                :title="openItems[user.id] ? _t('Hide elements') : _t('Show elements')"
                :open="openItems[user.id] ?? false"
                @toggle-open="openItems[user.id] = !openItems[user.id]"
              />
              <CmkCollapsible :open="openItems[user.id] ?? false">
                <ul class="mode-user-delete-app__items">
                  <li v-for="{ item, rename } in items" :key="`${item.kind}/${item.name}`">
                    {{ item.title }}
                    <span class="mode-user-delete-app__dimmed">
                      {{ _t('%{kind}, ID %{id}', { kind: item.kind_title, id: item.name }) }}
                    </span>
                    <span v-if="rename" class="mode-user-delete-app__item-note">
                      {{ _t('New ID: %{id}', { id: rename.new_name }) }}
                    </span>
                    <span
                      v-if="rename?.roles_to_check_for_instance_permission.length"
                      class="mode-user-delete-app__item-note"
                    >
                      {{
                        _t('Roles to check: %{roles}', {
                          roles: rename.roles_to_check_for_instance_permission.join(', ')
                        })
                      }}
                    </span>
                  </li>
                </ul>
              </CmkCollapsible>
            </td>
            <td>
              <template v-if="ownersOf(user).length > 0">
                <CmkDropdown
                  :model-value="newOwners[user.id] ?? null"
                  :options="optionsOf(user)"
                  :label="_t('New owner for %{user}', { user: user.id })"
                  :input-hint="_t('Select user')"
                  :no-results-hint="_t('No matching user')"
                  :form-validation="showValidation && newOwners[user.id] === null"
                  required
                  @update:model-value="newOwners[user.id] = $event"
                />
                <CmkInlineValidation
                  v-if="showValidation && newOwners[user.id] === null"
                  :validation="[_t('Select a new owner')]"
                />
              </template>
              <span v-else class="mode-user-delete-app__nobody">
                {{ _t('Nobody can take over these elements') }}
                <CmkHelpText
                  :help="
                    _t(
                      'The new owner must be allowed to publish all of these elements and must not be locked or an automation user. With multi-tenancy, the new owner must belong to the same customer, and the customer must be set explicitly for both or for neither of them.'
                    )
                  "
                />
              </span>
            </td>
          </tr>
        </tbody>
      </table>

      <div v-if="props.users_without_elements.length > 0">
        <CmkCollapsibleTitle
          :title="
            _tn(
              'Also deleted, without published elements: %{n} user',
              'Also deleted, without published elements: %{n} users',
              props.users_without_elements.length,
              { n: props.users_without_elements.length }
            )
          "
          :open="withoutElementsOpen"
          @toggle-open="withoutElementsOpen = !withoutElementsOpen"
        />
        <CmkCollapsible :open="withoutElementsOpen">
          <CmkParagraph>{{ props.users_without_elements.join(', ') }}</CmkParagraph>
        </CmkCollapsible>
      </div>
    </template>
  </div>
</template>

<style scoped>
.mode-user-delete-app {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--dimension-5);
}

.mode-user-delete-app__for-all {
  display: flex;
  flex-direction: column;
  gap: var(--dimension-3);
}

.mode-user-delete-app__for-all-input {
  display: flex;
  align-items: center;
  gap: var(--dimension-4);
}

.mode-user-delete-app__table {
  border-collapse: collapse;
  text-align: left;
}

.mode-user-delete-app__table th {
  padding: var(--spacing-half) var(--spacing);
  border-bottom: 1px solid var(--ux-theme-4);
  font-weight: var(--font-weight-bold);
}

.mode-user-delete-app__table td {
  padding: var(--spacing-half) var(--spacing);
  border-bottom: 1px solid var(--ux-theme-3);
  vertical-align: top;
}

.mode-user-delete-app__user-id {
  font-weight: var(--font-weight-bold);
}

.mode-user-delete-app__dimmed {
  color: var(--font-color-dimmed);
}

.mode-user-delete-app__items {
  margin: 0;
  padding-left: var(--dimension-7);
}

.mode-user-delete-app__item-note {
  margin-left: var(--dimension-3);
}

.mode-user-delete-app__nobody {
  display: inline-flex;
  align-items: center;
  gap: var(--dimension-3);
}

.mode-user-delete-app__actions {
  display: flex;
  gap: var(--dimension-4);
}
</style>
