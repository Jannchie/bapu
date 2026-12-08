<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { api, type Download } from '../api'

defineProps<{ jobId: string; downloads: Download[] }>()

const open = ref(false)
const root = ref<HTMLElement>()

function outside(e: PointerEvent) {
  if (!root.value?.contains(e.target as Node)) open.value = false
}
function onKey(e: KeyboardEvent) {
  if (e.key === 'Escape') open.value = false
}
watch(open, on => {
  const fn = on ? document.addEventListener : document.removeEventListener
  fn.call(document, 'pointerdown', outside as EventListener, true)
  fn.call(document, 'keydown', onKey as EventListener)
})
onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', outside, true)
  document.removeEventListener('keydown', onKey)
})
</script>

<template>
  <div ref="root" class="relative">
    <button type="button" class="btn btn--sm" aria-haspopup="menu" :aria-expanded="open" @click="open = !open">
      <span class="i-jannchie-download" aria-hidden="true" />下载
    </button>
    <Transition name="menu">
      <ul v-if="open" class="popover menu dl" role="menu">
        <li v-for="d in downloads" :key="d.name" role="none">
          <a class="menu__item" role="menuitem" :href="api.file(jobId, d.name)" download @click="open = false">
            <span class="menu__label">{{ d.label }}</span>
          </a>
        </li>
      </ul>
    </Transition>
  </div>
</template>

<style scoped>
.dl {
  position: absolute;
  top: calc(100% + 0.25rem);
  right: 0;
  z-index: 40;
  min-width: 13rem;
  margin: 0;
}

.dl a {
  text-decoration: none;
}
</style>
