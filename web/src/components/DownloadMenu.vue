<script setup lang="ts">
import { RButton, useMenu } from '@roku-ui/vue'
import { api, type Download } from '../api'

const props = defineProps<{ jobId: string; downloads: Download[] }>()
const menu = useMenu()

function save(name: string) {
  const a = document.createElement('a')
  a.href = api.file(props.jobId, name)
  a.download = ''
  a.click()
}

function open(e: MouseEvent) {
  menu.openFromAnchor(
    e.currentTarget as HTMLElement,
    props.downloads.map(d => ({ id: d.name, label: d.label, onSelect: () => save(d.name) })),
  )
}
</script>

<template>
  <RButton size="sm" icon="i-jannchie-download" aria-haspopup="menu" :disabled="!downloads.length" @click="open">下载</RButton>
</template>
