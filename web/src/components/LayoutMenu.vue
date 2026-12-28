<script setup lang="ts">
import { RButton, RPopover, RSegmented } from '@roku-ui/vue'
import { ref } from 'vue'
import { NOTE_SIZES, noteSize, PAPER_WIDTHS, paperRoom, paperWidth } from '../score-look'

/** 版面：谱纸多宽、音符多大。两种谱面共用。host 是放谱纸的容器，纸已经占满时宽度没得选 */
const props = defineProps<{ host?: HTMLElement | null }>()

const roomy = ref(false)
function measure() {
  roomy.value = paperRoom(props.host)
}

function step(d: number) {
  const i = NOTE_SIZES.indexOf(noteSize.value) + d
  if (NOTE_SIZES[i]) noteSize.value = NOTE_SIZES[i]
}
</script>

<template>
  <RPopover label="版面">
    <template #trigger="{ open, toggle, attrs }">
      <button type="button" class="chip" v-bind="attrs" :aria-pressed="open" @click="measure(), toggle()">版面</button>
    </template>
    <div class="layout-menu">
      <template v-if="roomy">
        <span>宽度</span>
        <RSegmented v-model="paperWidth" :options="PAPER_WIDTHS" label="宽度" size="sm" />
      </template>
      <span>音符</span>
      <div class="flex items-center gap-1">
        <RButton size="sm" icon="i-jannchie-minus" label="缩小音符" :disabled="noteSize === NOTE_SIZES[0]" @click="step(-1)" />
        <button type="button" class="chip layout-menu__size" aria-label="音符恢复 100%" @click="noteSize = 100">{{ noteSize }}%</button>
        <RButton size="sm" icon="i-jannchie-plus" label="放大音符" :disabled="noteSize === NOTE_SIZES.at(-1)" @click="step(1)" />
      </div>
    </div>
  </RPopover>
</template>

<style scoped>
.layout-menu {
  display: grid;
  grid-template-columns: auto auto;
  gap: 0.5rem 0.75rem;
  align-items: center;
  justify-items: start;
  padding: 0.5rem 0.75rem;
  font-size: 0.8125rem;
  white-space: nowrap;
}

.layout-menu__size {
  justify-content: center;
  min-width: 3.5rem;
  font-variant-numeric: tabular-nums;
}
</style>
