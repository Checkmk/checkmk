<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import CmkAlert from 'cmk-ui-library/components/CmkAlert.vue'
import CmkButton from 'cmk-ui-library/components/CmkButton'
import StateTag from 'cmk-ui-library/components/StateTag.vue'
import CmkHeading from 'cmk-ui-library/components/typography/CmkHeading.vue'
import CmkParagraph from 'cmk-ui-library/components/typography/CmkParagraph.vue'
import usei18n, { untranslated } from 'cmk-ui-library/lib/i18n'
import type { TranslatedString } from 'cmk-ui-library/lib/i18nString'
import useId from 'cmk-ui-library/lib/useId'
import { computed, nextTick, ref, useTemplateRef, watch } from 'vue'

import type { HostOverview, HostRef } from '@/monitoring/shared/api/types'
import HostStateDisplay from '@/monitoring/shared/components/HostStateDisplay.vue'
import ServiceSummaryBar from '@/monitoring/shared/components/ServiceSummaryBar.vue'
import RelatedHostCard from '@/monitoring/shared/components/slide-in/RelatedHostCard.vue'
import { hostDetailsPageUrl } from '@/monitoring/shared/hostServicesPageUrl'

type Relation = HostOverview['relations'][number]

const props = withDefaults(
  defineProps<{
    relations: HostOverview['relations']
    /** Whether the server left relations out of the list entirely. */
    moreRelations?: boolean
    /** Counts how often the reader asked for the relations; 0 means they did not. */
    revealRequest?: number
  }>(),
  { moreRelations: false, revealRequest: 0 }
)

const { _t, _tn } = usei18n()

/** How many related hosts are listed before the reader has to ask for the rest. */
const RELATION_PREVIEW_LIMIT = 5

// The list is cut server-side, so it names how many made it rather than how many were left out.
const truncationNotice = computed(() =>
  _t('This host is related to more hosts than the %{count} listed here.', {
    count: props.relations.length
  })
)

const shownInFull = ref(false)

const shownRelations = computed<Relation[]>(() =>
  shownInFull.value ? props.relations : props.relations.slice(0, RELATION_PREVIEW_LIMIT)
)

interface RelationGroup {
  key: string
  label: TranslatedString
  relations: Relation[]
}

// Groups come in the order the server lists their first host.
const shownGroups = computed<RelationGroup[]>(() => {
  const groups = new Map<string, RelationGroup>()
  for (const relation of shownRelations.value) {
    const key = `${relation.kind}-${relation.direction}`
    const group = groups.get(key)
    if (group) {
      group.relations.push(relation)
    } else {
      groups.set(key, {
        key,
        label: untranslated(relation.relation_type_plural),
        relations: [relation]
      })
    }
  }
  return [...groups.values()]
})

const idPrefix = useId()

function groupLabelId(group: RelationGroup): string {
  return `${idPrefix}-${group.key}`
}

const showMoreLabel = computed<TranslatedString>(() => {
  if (shownInFull.value) {
    return _t('Show fewer')
  }
  const hidden = props.relations.length - RELATION_PREVIEW_LIMIT
  return _tn('Show 1 more host', 'Show %{count} more hosts', hidden, { count: hidden })
})

// A relation whose host is simply gone is not listed at all, so a card without health always
// means the same thing: its site did not answer.
function siteUnavailableNotice(relation: Relation): TranslatedString {
  return _t('Site %{site} is not available, so the state of this host cannot be read.', {
    site: relation.site_id
  })
}

// A name is only unique together with the site it is monitored on, and one host can be named by
// two relations of different kinds or by both ends of one.
function relationKey(relation: Relation): string {
  return `${relation.site_id}/${relation.host_name}/${relation.kind}/${relation.direction}`
}

function hostRef(relation: Relation): HostRef {
  return { site_id: relation.site_id, name: relation.host_name }
}

const section = useTemplateRef<HTMLElement>('section')

/** The nearest ancestor that scrolls - the panel body, which has to move to show the section. */
function scrollParentOf(element: HTMLElement): HTMLElement | null {
  const parent = element.parentElement
  return parent === null || /auto|scroll/.test(getComputedStyle(parent).overflowY)
    ? parent
    : scrollParentOf(parent)
}

// Watched rather than done on mount: the panel keeps the same tab when the reader clicks the
// relation count of the host it already shows, so there is no second mount to hang this on.
watch(
  () => props.revealRequest,
  async (request) => {
    if (!request) {
      return
    }
    await nextTick()
    const element = section.value
    if (!element) {
      return
    }
    // Scrolled to the top of the panel by hand: focus() alone scrolls only as far as needed, so a
    // section already peeking in at the bottom stayed where it was, the panel looking as if
    // opened by the host name. Focused too, as the dialog puts the reading cursor at the top of
    // the panel and focus() takes it along.
    const container = scrollParentOf(element)
    if (container) {
      container.scrollTop +=
        element.getBoundingClientRect().top - container.getBoundingClientRect().top
    }
    element.focus({ preventScroll: true })
  },
  { immediate: true }
)
</script>

<template>
  <section ref="section" tabindex="-1" class="monitoring-host-relations-section">
    <CmkHeading type="h3">{{ _t('Relations') }}</CmkHeading>
    <CmkParagraph v-if="relations.length === 0" class="monitoring-host-relations-section__empty">
      {{ _t('No relations set') }}
    </CmkParagraph>
    <template v-else>
      <div
        id="monitoring-host-relations-section-list"
        class="monitoring-host-relations-section__list"
      >
        <div
          v-for="group in shownGroups"
          :key="group.key"
          class="monitoring-host-relations-section__group"
        >
          <CmkParagraph
            :id="groupLabelId(group)"
            class="monitoring-host-relations-section__group-label"
          >
            {{ group.label }}
          </CmkParagraph>
          <ul
            :aria-labelledby="groupLabelId(group)"
            class="monitoring-host-relations-section__cards"
          >
            <li v-for="relation in group.relations" :key="relationKey(relation)">
              <RelatedHostCard
                :title="untranslated(relation.host_name)"
                :subtitle="_t('Relation type: %{type}', { type: relation.relation_type })"
              >
                <template v-if="relation.health" #title>
                  <a
                    :href="hostDetailsPageUrl(hostRef(relation))"
                    target="_top"
                    class="monitoring-host-relations-section__host"
                    >{{ relation.host_name }}</a
                  >
                </template>
                <template #leading>
                  <HostStateDisplay
                    v-if="relation.health"
                    :state="relation.health.state"
                    class="monitoring-host-relations-section__state"
                  />
                  <StateTag
                    v-else
                    kind="host"
                    tone="unknown"
                    :label="_t('UNKNOWN')"
                    class="monitoring-host-relations-section__state"
                  />
                </template>
                <ServiceSummaryBar
                  v-if="relation.health"
                  :counts="relation.health.service_counts"
                  :host="hostRef(relation)"
                  size="small"
                />
                <CmkParagraph v-else class="monitoring-host-relations-section__unavailable">
                  {{ siteUnavailableNotice(relation) }}
                </CmkParagraph>
              </RelatedHostCard>
            </li>
          </ul>
        </div>
      </div>
      <CmkButton
        v-if="relations.length > RELATION_PREVIEW_LIMIT"
        variant="optional"
        size="small"
        class="monitoring-host-relations-section__more"
        :aria-expanded="shownInFull"
        aria-controls="monitoring-host-relations-section-list"
        @click="shownInFull = !shownInFull"
      >
        {{ showMoreLabel }}
      </CmkButton>
      <CmkAlert v-if="moreRelations" variant="info" size="small" :text="truncationNotice" />
    </template>
  </section>
</template>

<style scoped>
.monitoring-host-relations-section {
  display: flex;
  flex-direction: column;
  gap: var(--dimension-4);
}

.monitoring-host-relations-section__empty,
.monitoring-host-relations-section__unavailable {
  color: var(--font-color-dimmed);
}

.monitoring-host-relations-section__list,
.monitoring-host-relations-section__group,
.monitoring-host-relations-section__cards {
  display: flex;
  flex-direction: column;
}

.monitoring-host-relations-section__list {
  gap: var(--dimension-6);
}

.monitoring-host-relations-section__group {
  gap: var(--dimension-3);
}

.monitoring-host-relations-section__group-label {
  color: var(--font-color-secondary);
  font-weight: var(--font-weight-bold);
}

.monitoring-host-relations-section__cards {
  gap: var(--dimension-4);
  padding: 0;
  margin: 0;
  list-style: none;
}

/* The card centres what it leads with, but the state belongs next to the host name. */
.monitoring-host-relations-section__state {
  flex: 0 0 auto;
  align-self: flex-start;
  margin-right: var(--dimension-6);
}

.monitoring-host-relations-section__host {
  color: inherit;
  text-decoration: none;

  &:hover,
  &:focus-visible {
    text-decoration: underline;
  }
}

.monitoring-host-relations-section__more {
  align-self: flex-start;
}
</style>
