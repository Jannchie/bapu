<script setup lang="ts">
import type * as alphaTab from '@coderline/alphatab'
import { fretboardOn } from '../fretboard'
import { FORMS, toggle, type Form } from '../score-look'
import type { Shift, Shifts } from '../shift'
import LayoutMenu from './LayoutMenu.vue'
import ShiftMenu from './ShiftMenu.vue'

/** 工具栏里两种谱面共用的一段：形式、指板、移位、版面 */
defineProps<{
  /** 看着的弦乐器轨 */
  stringed: alphaTab.model.Track[]
  shifts: Shifts
  /** 听的是录音 */
  recorded: boolean
  /** 现在不能移位 */
  fixed?: boolean
  /** 谱面的外框 */
  host?: HTMLElement | null
}>()
const forms = defineModel<Form[]>('forms', { required: true })
const emit = defineEmits<{ shift: [track: alphaTab.model.Track, shift: Shift] }>()
</script>

<template>
  <div class="flex flex-wrap gap-1" role="group" aria-label="形式">
    <button
      v-for="f in FORMS" :key="f.value" type="button" class="chip" :aria-pressed="forms.includes(f.value)"
      :disabled="f.value === 'tabs' && !stringed.length" @click="forms = toggle(forms, f.value)"
    >
      {{ f.label }}
    </button>
  </div>
  <button type="button" class="chip" :aria-pressed="fretboardOn && !!stringed.length" :disabled="!stringed.length" @click="fretboardOn = !fretboardOn">指板</button>
  <ShiftMenu :tracks="stringed" :shifts="shifts" :recorded="recorded" :disabled="fixed" @change="(track, shift) => emit('shift', track, shift)" />
  <LayoutMenu :host="host" />
</template>
