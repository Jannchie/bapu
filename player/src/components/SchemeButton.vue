<script setup lang="ts">
import { RButton } from '@roku-ui/vue'
import { computed } from 'vue'
import { cycleScheme, schemeMode } from '../scheme'

const look = computed(() => ({
  system: { icon: 'i-jannchie-monitor', label: '配色：跟随系统' },
  light: { icon: 'i-jannchie-sun', label: '配色：浅色' },
  dark: { icon: 'i-jannchie-moon', label: '配色：深色' },
})[schemeMode.value])
</script>

<template>
  <RButton :icon="look.icon" :label="look.label" size="sm" @click="cycleScheme()" />
</template>
