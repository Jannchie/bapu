<script setup lang="ts">
import SelectMenu from 'harl-ui/SelectMenu.vue'
import { computed } from 'vue'
import { prettyKey, type JobOptions } from '../api'

// 速度倍数、拍号、小节线、调、经过音：改了就让后端重新编排（只重跑编排，一秒内）
// detailAvailable：有没有经过音的版本可选（旧任务没有，旋律手改过也不再用）
const props = defineProps<{ opts: Required<JobOptions>; busy: boolean; detailAvailable: boolean }>()
const emit = defineEmits<{ change: [patch: Partial<JobOptions>] }>()

const KEYS = [
  ...['C', 'Db', 'D', 'Eb', 'E', 'F', 'F#', 'G', 'Ab', 'A', 'Bb', 'B'],
  ...['Cm', 'C#m', 'Dm', 'Ebm', 'Em', 'Fm', 'F#m', 'Gm', 'G#m', 'Am', 'Bbm', 'Bm'],
]

const TEMPO = [
  { value: '0.5', label: '÷2' },
  { value: '1', label: '原速' },
  { value: '2', label: '×2' },
]
const METER = [{ value: 'auto', label: '拍号自动' }, ...[2, 3, 4, 5, 6].map(n => ({ value: String(n), label: `${n}/4` }))]
const KEY_OPTIONS = [{ value: 'auto', label: '调自动' }, ...KEYS.map(k => ({ value: k, label: prettyKey(k) }))]

const tempo = computed({
  get: () => String(props.opts.tempo_factor),
  set: v => emit('change', { tempo_factor: Number(v) }),
})
const meter = computed({
  get: () => (props.opts.beats_per_bar ? String(props.opts.beats_per_bar) : 'auto'),
  set: v => emit('change', { beats_per_bar: v === 'auto' ? null : Number(v) }),
})
const key = computed({
  get: () => props.opts.key_override ?? 'auto',
  set: v => emit('change', { key_override: v === 'auto' ? null : v }),
})
const shift = computed(() => (props.opts.bar_shift > 0 ? `+${props.opts.bar_shift}` : String(props.opts.bar_shift)))
</script>

<template>
  <div class="fix" :class="{ 'is-busy': busy }" :aria-busy="busy">
    <span v-if="busy" class="i-jannchie-loading-spinner ink-soft animate-spin" aria-label="重新编排" />
    <SelectMenu v-model="tempo" :options="TEMPO" label="速度倍数" :set="tempo !== '1'" small align="end" />
    <SelectMenu v-model="meter" :options="METER" label="拍号" :set="meter !== 'auto'" small align="end" />
    <div class="fix__shift" role="group" aria-label="小节线">
      <span class="fix__shift-label">小节线</span>
      <button type="button" class="icon-btn icon-btn--sm" aria-label="小节线前移一拍" title="小节线前移一拍" @click="emit('change', { bar_shift: opts.bar_shift - 1 })">
        <span class="i-jannchie-chevron-left" aria-hidden="true" />
      </button>
      <span class="fix__shift-value num" title="小节线偏移（拍）">{{ shift }}</span>
      <button type="button" class="icon-btn icon-btn--sm" aria-label="小节线后移一拍" title="小节线后移一拍" @click="emit('change', { bar_shift: opts.bar_shift + 1 })">
        <span class="i-jannchie-chevron-right" aria-hidden="true" />
      </button>
    </div>
    <SelectMenu v-model="key" :options="KEY_OPTIONS" label="调" :set="key !== 'auto'" small align="end" />
    <button
      type="button"
      class="chip chip--sm"
      :aria-pressed="opts.detail && detailAvailable"
      :disabled="!detailAvailable"
      :title="detailAvailable ? '人声的快速经过音单独记成音符，不并进前后的长音' : '没有经过音的版本：旋律手改过，或者是旧任务'"
      @click="emit('change', { detail: !opts.detail })"
    >
      保留经过音
    </button>
  </div>
</template>

<style scoped>
.fix {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.375rem;
  transition: opacity var(--duration-base) var(--ease);
}

.fix.is-busy {
  opacity: 0.6;
  pointer-events: none;
}

.fix__shift {
  display: inline-flex;
  align-items: center;
  border-radius: var(--radius-md);
  background: var(--fill);
}

.fix__shift-label {
  padding-left: 0.5rem;
  font-size: 0.75rem;
  color: var(--text-2);
}

.fix__shift-value {
  min-width: 1.75rem;
  font-size: 0.75rem;
  text-align: center;
  color: var(--text);
}

.fix__shift .icon-btn {
  width: 1.625rem;
  height: 1.625rem;
}
</style>
