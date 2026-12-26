<script setup lang="ts">
import { RButton, RNumberField, RSelect, RSwitch, vTooltip } from '@roku-ui/vue'
import { computed, nextTick, ref, watch } from 'vue'
import { prettyKey, type JobOptions } from '../api'

// 编排修正（编排面板里的一组设置）：速度、拍号、小节线、调、经过音。改了就让后端重新编排（只重跑编排，一秒内）
// detailAvailable：有没有经过音的版本可选（旧任务没有，旋律手改过也不再用）
// tempo：谱上现在写的速度；detected：实测速度（没按指定 BPM 改过的）
const props = defineProps<{ opts: Required<JobOptions>; busy: boolean; detailAvailable: boolean; tempo: number; detected: number }>()
const emit = defineEmits<{ change: [patch: Partial<JobOptions>] }>()

const KEYS = [
  ...['C', 'Db', 'D', 'Eb', 'E', 'F', 'F#', 'G', 'Ab', 'A', 'Bb', 'B'],
  ...['Cm', 'C#m', 'Dm', 'Ebm', 'Em', 'Fm', 'F#m', 'Gm', 'G#m', 'Am', 'Bbm', 'Bm'],
]

const METER = [{ value: 'auto', label: '自动' }, ...[2, 3, 4, 5, 6].map(n => ({ value: String(n), label: `${n}/4` }))]
const KEY_OPTIONS = [
  { value: 'auto', label: '自动' },
  ...KEYS.map(k => ({ value: k, label: prettyKey(k), group: k.endsWith('m') ? '小调' : '大调' })),
]

/** 和后端 pipeline.BPM_RANGE 一致 */
const BPM_MIN = 20
const BPM_MAX = 400
const round = (n: number) => Math.round(n * 10) / 10

/** 输入框里的草稿，回车或离开输入框时才提交 */
const draft = ref<number | null>(null)
function resetDraft() {
  draft.value = round(props.tempo)
}
watch(() => props.tempo, resetDraft, { immediate: true })

/** 指定速度：和实测一样（四舍五入后）就当没指定；倍数修正一并清掉，以 BPM 为准 */
function setBpm(bpm: number) {
  const v = round(bpm)
  if (v === round(props.tempo)) return
  emit('change', { bpm: v === round(props.detected) ? null : v, tempo_factor: 1 })
}
/** 清空就用实测速度。范围由 RNumberField 在离开时收好 */
function commit() {
  const v = draft.value ?? props.detected
  draft.value = round(v)
  setBpm(v)
}
/** 等草稿写回输入框再离开，否则离开时提交的还是刚打的数 */
async function cancel(e: KeyboardEvent) {
  const el = e.target as HTMLInputElement
  resetDraft()
  await nextTick()
  el.blur()
}
const tempoSet = computed(() => props.opts.bpm != null || props.opts.tempo_factor !== 1)
const meter = computed<string | null>({
  get: () => (props.opts.beats_per_bar ? String(props.opts.beats_per_bar) : 'auto'),
  set: v => emit('change', { beats_per_bar: v === 'auto' ? null : Number(v) }),
})
const key = computed<string | null>({
  get: () => props.opts.key_override ?? 'auto',
  set: v => emit('change', { key_override: v === 'auto' ? null : v }),
})
const shift = computed(() => (props.opts.bar_shift > 0 ? `+${props.opts.bar_shift}` : String(props.opts.bar_shift)))
const detail = computed({
  get: () => props.opts.detail && props.detailAvailable,
  set: v => emit('change', { detail: v }),
})

/** 有没有改过：改过的才显示「还原」 */
const changed = computed(() => tempoSet.value || meter.value !== 'auto' || key.value !== 'auto' || props.opts.bar_shift !== 0 || props.opts.detail)
function restore() {
  emit('change', { tempo_factor: 1, bpm: null, beats_per_bar: null, key_override: null, bar_shift: 0, detail: false })
}
</script>

<template>
  <section class="section fix" :class="{ 'is-busy': busy }" :aria-busy="busy">
    <div class="section-head">
      <h3 class="section-title">编排修正</h3>
      <span v-if="busy" class="spinner text-text-3" role="status" aria-label="重新编排" />
      <RButton v-else-if="changed" size="sm" variant="ghost" @click="restore">还原</RButton>
    </div>

    <div class="form-row">
      <div class="form-row__text">
        <p class="form-row__label">速度</p>
        <p v-if="tempoSet" class="form-row__hint num">实测 {{ round(detected) }}</p>
      </div>
      <div class="form-row__control gap-1">
        <RButton v-tooltip="'减半：两拍并成一拍'" size="sm" variant="ghost" class="px-1.5" aria-label="速度减半" :disabled="tempo / 2 < BPM_MIN" @click="setBpm(tempo / 2)">÷2</RButton>
        <RNumberField
          v-model="draft"
          v-tooltip="`${BPM_MIN}–${BPM_MAX}，清空则用实测速度`"
          class="num w-26"
          label="速度"
          unit="BPM"
          size="sm"
          :min="BPM_MIN"
          :max="BPM_MAX"
          @keydown.enter="($event.target as HTMLInputElement).blur()"
          @keydown.esc="cancel"
          @blur="commit"
        />
        <RButton v-tooltip="'加倍：每拍一分为二'" size="sm" variant="ghost" class="px-1.5" aria-label="速度加倍" :disabled="tempo * 2 > BPM_MAX" @click="setBpm(tempo * 2)">×2</RButton>
      </div>
    </div>

    <div class="form-row">
      <p class="form-row__label">拍号</p>
      <RSelect v-model="meter" :options="METER" label="拍号" :set="meter !== 'auto'" size="sm" align="end" />
    </div>

    <div class="form-row">
      <p class="form-row__label">调</p>
      <RSelect v-model="key" :options="KEY_OPTIONS" label="调" :set="key !== 'auto'" size="sm" align="end" />
    </div>

    <div class="form-row">
      <p class="form-row__label">小节线</p>
      <div class="form-row__control gap-1" role="group" aria-label="小节线偏移（拍）">
        <RButton icon="i-jannchie-chevron-left" label="前移一拍" size="sm" @click="emit('change', { bar_shift: opts.bar_shift - 1 })" />
        <span class="num min-w-12 text-center">{{ shift }} 拍</span>
        <RButton icon="i-jannchie-chevron-right" label="后移一拍" size="sm" @click="emit('change', { bar_shift: opts.bar_shift + 1 })" />
      </div>
    </div>

    <div v-tooltip="detailAvailable ? '' : '没有经过音的版本：旋律手改过，或者是旧任务'" class="form-row">
      <div class="form-row__text">
        <p class="form-row__label">保留经过音</p>
        <p class="form-row__hint">快速经过音单独记成音符</p>
      </div>
      <RSwitch v-model="detail" label="保留经过音" :disabled="!detailAvailable" />
    </div>
  </section>
</template>

<style scoped>
.fix {
  transition: opacity var(--duration-base) var(--ease);
}

.fix.is-busy {
  opacity: 0.6;
  pointer-events: none;
}
</style>
