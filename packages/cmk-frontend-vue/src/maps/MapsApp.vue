<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<!--
The Maps app.

It owns the services every surface below it uses, the session it needs before it
can show anything, and which view the page's query string asks for. The page
renders the mount point and hands in only what it decides itself or the SPA
cannot fetch: everything else shown here the SPA fetches, so there is one
data-assembly path instead of a server-rendered second one.
-->
<script setup lang="ts">
import type { MapsApp } from 'cmk-shared-typing/typescript/maps'
import { useCmkErrorBoundary } from 'cmk-ui-library/components/CmkErrorBoundary'
import CmkLoading from 'cmk-ui-library/components/CmkLoading.vue'
import { CmkApiError } from 'cmk-ui-library/lib/error'
import usei18n from 'cmk-ui-library/lib/i18n'
import { type Component, computed, defineAsyncComponent, onUnmounted, watch } from 'vue'

import { provideMapListLayout } from '@/maps/home/composables/useMapListViewMode'
import { provideMapsCommandSettings } from '@/maps/map/commands/commandSettings'
import type { NavState } from '@/maps/services/NavigationService'
import {
  createMapsServices,
  disposeMapsServices,
  provideMapsServices
} from '@/maps/services/context'
import MapsToastContainer from '@/maps/shared/components/MapsToastContainer.vue'
import { provideMapsPageMenuEvent } from '@/maps/shared/pageMenu'
import type { MapRead } from '@/maps/types/api'
import { rotationTurns } from '@/maps/utils/mapRotation'

// Lazy, so the heavy views (leaflet, d3) stay in their own chunks and load only
// when one is actually opened.
const homeView = defineAsyncComponent(() => import('@/maps/home/HomeView.vue'))
const loadMapView = () => import('@/maps/map/MapView.vue')
const mapView = defineAsyncComponent(loadMapView)
const imagesView = defineAsyncComponent(() => import('@/maps/image-library/ImagesView.vue'))

const props = defineProps<MapsApp>()

const { _t } = usei18n()

// Registered before anything can fail, because the boundary only catches what
// is thrown after ``onErrorCaptured`` ran -- including this component's own boot.
// eslint-disable-next-line @typescript-eslint/naming-convention
const { CmkErrorBoundary } = useCmkErrorBoundary()

const services = createMapsServices()
provideMapsServices(services)
provideMapsCommandSettings(props.commands)
provideMapsPageMenuEvent(props.page_menu_event)
provideMapListLayout(props.list_layout)
let unmounted = false
onUnmounted(() => {
  unmounted = true
  disposeMapsServices(services)
})

const { auth, settings, nav, maps } = services

const openedMap = nav.state.view === 'map' ? nav.state.name : null
// A lost session bounces to the Checkmk login from inside the service.
const session = auth.init()
const startedPool = nav.state.view === 'home' ? nav.state.rotation : null
// The pool's address shows nothing that needs them.
if (startedPool === null) {
  void settings.load()
}
// The view waits for the session, but neither its code nor the map does.
if (openedMap !== null) {
  void loadMapView()
  maps.prefetch(openedMap)
}

const VIEWS: Record<NavState['view'], Component> = {
  home: homeView,
  map: mapView,
  admin: imagesView
}

const currentView = computed(() => VIEWS[nav.state.view])

/** The image library is for map editors who may configure Maps. */
const mayOpenView = computed(
  () => nav.state.view !== 'admin' || (auth.canConfigure.value && auth.canCreateMaps.value)
)

/**
 * Nothing can be shown before the session is there, nor on a pool's address,
 * which loads the pool's first map as a page of its own: until that is there,
 * the map list would show. A view the user may not open is bounced from
 * instead of being shown first.
 */
const ready = computed(() => auth.user.value !== null && startedPool === null && mayOpenView.value)

/**
 * Opens the first map of the pool this user sees, or the list without one.
 * Decided here rather than redirected by the server, so the order of the map
 * list has one implementation.
 */
async function startRotation(rotation: string, kiosk: boolean): Promise<void> {
  await session
  // A session that did not come up is shown by the boot error.
  if (auth.user.value === null) {
    return
  }
  const listed = await poolMaps()
  if (listed === null) {
    return
  }
  const [first] = rotationTurns(listed, auth.user.value.user_id, rotation)
  nav.replace(first ? { view: 'map', name: first.name, kiosk, rotation } : { view: 'home' })
}

const LIST_RETRY_MS = 10_000

/**
 * The map list, asked for again until it comes: a wall's pool must not stop.
 * ``null`` once the app is gone.
 */
async function poolMaps(): Promise<MapRead[] | null> {
  while (!unmounted) {
    try {
      return await maps.ensureMaps()
    } catch (e: unknown) {
      if (e instanceof CmkApiError && e.statusCode === 401) {
        // The session ended elsewhere: the auth service sends the SPA to the login.
        await auth.refresh()
      }
      await new Promise((resolve) => setTimeout(resolve, LIST_RETRY_MS))
    }
  }
  return null
}

if (startedPool !== null) {
  void startRotation(startedPool, nav.state.kiosk)
}

// A boot that will not complete is not a loading state: once the session has
// stayed out, the reason goes through the root error boundary, which is the only
// thing on screen that can carry it -- and offers the reload.
watch(
  () => auth.bootError.value,
  (error) => {
    if (error) {
      throw error
    }
  }
)

// Bounce home once the session says this user may not open the view.
watch(
  () => [auth.user.value, mayOpenView.value] as const,
  ([user, mayOpen]) => {
    if (user !== null && !mayOpen) {
      nav.replace({ view: 'home' })
    }
  },
  { immediate: true }
)

/** Kiosk and preview show the map alone, without the app's own frame. */
const framed = computed(() => !nav.state.kiosk && !nav.state.preview)
</script>

<template>
  <CmkErrorBoundary>
    <div v-if="!ready" class="maps-app maps-app--booting">
      <CmkLoading />
      {{ _t('Loading…') }}
    </div>
    <div v-else-if="framed" class="maps-app">
      <div class="maps-app__content">
        <component :is="currentView" />
      </div>
    </div>
    <div v-else class="maps-app maps-app--bare">
      <component :is="currentView" />
    </div>
    <MapsToastContainer />
  </CmkErrorBoundary>
</template>

<style scoped>
.maps-app {
  display: flex;
  height: 100vh;
  overflow: hidden;
  font-size: var(--font-size-normal);
  color: var(--font-color);
  background: var(--ux-theme-1);
}

.maps-app--booting {
  align-items: center;
  justify-content: center;
  gap: var(--dimension-4);
  color: var(--font-color-dimmed);
}

.maps-app__content {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
}

.maps-app--bare {
  flex-direction: column;
  width: 100vw;
}
</style>

<!--
Host escapes. These selectors live OUTSIDE the app (the mount wrapper and the
custom element), so they cannot be scoped; both are gated on markup only
maps.py emits, so they match nothing on the other pages sharing this bundle.
-->
<style>
/* Mounted inside the Checkmk page, the SPA fills the content area the GUI gave
   it instead of the viewport, so the surrounding chrome stays visible. It also
   becomes the containing block for the app's fixed overlays (action bars, zoom
   pill), which would otherwise anchor to the viewport — and to the corner
   behind the Checkmk sidebar. */
.maps-app--embed {
  /* Shadows only for UI over map content, where the surface below is an
     arbitrary image or tile that a tone step or border does not separate;
     elsewhere Maps stays flat like the rest of the GUI. Declared on the
     wrapper rather than the app, so the overlays teleported to ``#app``
     inherit them too. */
  --maps-shadow-canvas-overlay-low: 0 1px 3px rgb(0 0 0 / 50%);
  --maps-shadow-canvas-overlay-high:
    0 10px 15px -3px rgb(0 0 0 / 30%), 0 4px 6px -4px rgb(0 0 0 / 30%);

  /* Shared with the edit tools, which step left of the slide inspector. */
  --maps-presentation-inspector-width: 280px;

  height: 100%;
  contain: layout;
}

/* An unstyled custom element is inline and content-sized, which cuts the height
   chain right above the app: the map canvas then resolves to 0px, renders
   nothing and stops hit-testing its nodes. ``CmkApp``'s ``fullPage`` (main.ts)
   carries the height across the wrapper div the element renders inside. */
.maps-app--embed cmk-maps {
  display: block;
}

.maps-app--embed > #app,
.maps-app--embed cmk-maps,
.maps-app--embed .maps-app {
  height: 100%;
}
</style>
