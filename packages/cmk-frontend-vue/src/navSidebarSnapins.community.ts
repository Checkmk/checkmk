/**
 * Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
 * This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
 * conditions defined in the file COPYING, which is part of this source code package.
 */
import type { SnapinComponents } from '@/sidebar/lib/snapin-components'
import WelcomeSnapin from '@/welcome/components/snapin/WelcomeSnapin.vue'

const snapins: SnapinComponents = {
  welcome: WelcomeSnapin
}

export default snapins
