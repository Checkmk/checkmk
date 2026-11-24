/**
 * Copyright (C) 2024 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import 'cmk-ui-library/styles/variables.css'
import { createApp } from 'vue'
import 'vue-router'

import { initializeComponentRegistry } from '@/form/private/FormEditDispatcher/dispatch'

import UclApp from './_ucl/UclApp.vue'
import './_ucl/assets/main.css'
import './_ucl/assets/variables.css'
import router from './_ucl/router/router'

initializeComponentRegistry()

const app = createApp(UclApp)
app.use(router)
app.mount('#app')

export {}

declare module 'vue-router' {
  interface RouteMeta {
    name: string
  }
}
