<script setup lang="ts">
import { RButton, RSelect, RSwitch } from '@roku-ui/vue'
import { computed, ref, watch } from 'vue'
import type { Analysis, JobOptions, Part } from '../api'

// 主旋律与吉他谱（编排面板里的一组设置）：从一个声部提取单音旋律，排成主音吉他谱。改好了点按钮才重新编排
const props = defineProps<{
  opts: Required<JobOptions>
  parts: Part[]
  analysis: Analysis
  busy: boolean
}>()
const emit = defineEmits<{ apply: [patch: Partial<JobOptions>] }>()
const sources = computed(() => props.parts.filter(p => !p.drums && p.notes.length))
/** 现在生效的设置 */
const applied = computed(() => ({ ...props.opts, melody_source: props.analysis.solo_source || '' }))
const draft = ref({ ...applied.value })
watch(() => props.analysis, () => (draft.value = { ...applied.value }))

const SOURCE = computed(() => [
  ...(props.analysis.midi_input ? [] : [{ value: '', label: '原有人声谱' }]),
  ...sources.value.map(p => ({ value: p.id, label: p.label, note: `${p.notes.length} 音` })),
])
const MODE = [
  { value: 'smooth', label: '连贯优先' },
  { value: 'highest', label: '最高音优先' },
]
const OCTAVE = [-2, -1, 0, 1, 2].map(n => ({ value: String(n), label: n > 0 ? `+${n}` : String(n) }))
const FRET = Array.from({ length: 18 }, (_, i) => ({ value: String(i + 5), label: `${i + 5} 品` }))

const source = computed<string | null>({
  get: () => draft.value.melody_source ?? '',
  set: v => (draft.value.melody_source = v ?? ''),
})
const mode = computed<string | null>({
  get: () => draft.value.melody_mode,
  set: v => (draft.value.melody_mode = v as typeof draft.value.melody_mode),
})
const octave = computed<string | null>({
  get: () => String(draft.value.octave),
  set: v => (draft.value.octave = Number(v)),
})
const fret = computed<string | null>({
  get: () => String(draft.value.max_fret),
  set: v => (draft.value.max_fret = Number(v)),
})

const current = computed(() => sources.value.find(p => p.id === props.analysis.solo_source))
/** 草稿和现在生效的一样：按钮没有可做的 */
const same = computed(() => JSON.stringify(applied.value) === JSON.stringify(draft.value))
</script>

<template>
  <section v-if="sources.length" class="section">
    <div class="section-head">
      <h3 class="section-title">主旋律与吉他谱</h3>
    </div>
    <p class="note">
      {{ current ? `${current.label} → 主音吉他 · ${analysis.solo_count} 音` : '从一个声部提取单音旋律，排成吉他谱' }}
    </p>
    <fieldset :disabled="busy" class="contents">
      <div class="form-row">
        <p class="form-row__label">旋律来源</p>
        <RSelect v-model="source" :options="SOURCE" label="旋律来源" placeholder="选择声部" size="sm" align="end" />
      </div>
      <template v-if="draft.melody_source">
        <div class="form-row">
          <p class="form-row__label">提取方式</p>
          <RSelect v-model="mode" :options="MODE" label="提取方式" size="sm" align="end" />
        </div>
        <div class="form-row">
          <p class="form-row__label">八度</p>
          <RSelect v-model="octave" :options="OCTAVE" label="八度" size="sm" align="end" />
        </div>
        <div class="form-row">
          <p class="form-row__label">最高品</p>
          <RSelect v-model="fret" :options="FRET" label="最高品" size="sm" align="end" />
        </div>
        <div class="form-row">
          <p class="form-row__label">少换把</p>
          <RSwitch v-model="draft.fewer_shifts" label="少换把" />
        </div>
        <div class="form-row">
          <p class="form-row__label">少跳弦</p>
          <RSwitch v-model="draft.fewer_skips" label="少跳弦" />
        </div>
      </template>
      <RButton class="mt-2" variant="primary" wide :loading="busy" :disabled="same" @click="emit('apply', { ...draft })">
        {{ busy ? '编排中…' : draft.melody_source ? '生成吉他谱' : '恢复人声谱' }}
      </RButton>
    </fieldset>
    <p v-if="draft.melody_source" class="note mt-3">
      标准调弦 E A D G B E，超出品位的音自动移八度。下载「旋律 MIDI」是改编版，「全部声部 MIDI」保留原声部。
    </p>
  </section>
</template>

<style scoped>
.note {
  margin-bottom: 0;
  font-size: 0.8125rem;
  color: var(--text-3);
}
</style>
