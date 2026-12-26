<script setup lang="ts">
import type { Analysis, JobOptions, Part } from '../api'
import FixBar from './FixBar.vue'
import LeadPanel from './LeadPanel.vue'

// 编排面板的内容：宽屏上放在右侧的面板里，窄屏上放在抽屉里
defineProps<{ analysis: Analysis; parts: Part[]; opts: Required<JobOptions>; busy: boolean }>()
const emit = defineEmits<{ change: [patch: Partial<JobOptions>]; lead: [patch: Partial<JobOptions>] }>()
</script>

<template>
  <FixBar
    :opts="opts"
    :busy="busy"
    :detail-available="analysis.detail_available !== false"
    :tempo="analysis.tempo"
    :detected="analysis.detected_tempo ?? analysis.tempo"
    @change="emit('change', $event)"
  />
  <LeadPanel :analysis="analysis" :parts="parts" :opts="opts" :busy="busy" @apply="emit('lead', $event)" />
</template>
