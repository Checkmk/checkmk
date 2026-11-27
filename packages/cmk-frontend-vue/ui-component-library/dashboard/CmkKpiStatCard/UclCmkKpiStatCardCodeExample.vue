<!--
Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
conditions defined in the file COPYING, which is part of this source code package.
-->
<script setup lang="ts">
import CmkKpiStatCard from '@/dashboard/components/CmkKpiStatCard'
import { plainLinkEntry } from '@/dashboard/lib/contextualLinkUrl'

const series = [62, 68, 75, 71, 66, 73, 82, 78, 74, 80].map((value, index) => ({
  timestamp: index * 60,
  value
}))

const link = plainLinkEntry('Service', 'view.py?view_name=service')

function formatValue(value: number): string {
  return `${value.toFixed(1)} GB`
}
</script>

<template>
  <CmkKpiStatCard
    value="801.84"
    unit="GB"
    comparison-basis="average"
    :format-value="formatValue"
    :series="series"
    color="var(--color-corporate-green-50)"
    :state="{ severity: 'warn' }"
    :range-limits="{ minimum: '0 B', maximum: '1.00 TB' }"
    :link="link"
  />
</template>
